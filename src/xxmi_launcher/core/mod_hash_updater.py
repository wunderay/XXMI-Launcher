"""Update the hashes in installed mods after a game patch, in the background.

A game patch can change the hashes of game assets, which breaks every mod section that
matches the old value with `hash = xxxxxxxx`. This module brings installed mods up to date
from one reviewed, data-only hash catalog:

* The catalog lists, per game patch, the hash values that changed (`old` -> `new`) and the
  hashes whose change needs more than a hash edit (`manual`, reported and never edited).
* Only the value of `hash = ` lines is rewritten. Every other byte of a mod file stays the same,
  so outfit keys, namespaces and saved settings are untouched. Nothing from a mod is executed
  and no mod files are downloaded.
* The remote catalog is requested at most once per rolling 24 hours (failures included).
  Once mods are up to date for the installed game version, neither the catalog nor the mods
  are checked again until the game version changes.
* All of it runs on a background thread. Launching never waits on it, and its errors are
  logged instead of raised. Files are replaced atomically; a file the game or another program
  holds open is staged and written on a later run.

Mods are brought forward from the patch they were last updated for. On the first run (no
record yet), only the rules of the installed patch are applied: those are the hashes that
broke mods which worked before it.
"""
import os
import re
import json
import time
import logging
import hashlib
import tempfile
import threading

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from core.locale_manager import L

log = logging.getLogger(__name__)

CATALOG_FORMAT = 1
MAX_CATALOG_BYTES = 1024 * 1024
MAX_INI_BYTES = 16 * 1024 * 1024
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
WRITE_RETRIES = 3
WRITE_RETRY_DELAY = 0.5
STATE_FILE = 'state.json'
REPORT_FILE = 'last-run.json'
LOCK_FILE = 'updater.lock'
STAGED_FOLDER = 'Staged'
# Per-importer state lives in `<launcher folder>/Mod Hash Updates/<importer>`
STATE_FOLDER = 'Mod Hash Updates'
# A report worth telling the user about, kept until it is shown, and the key of the last one shown
NOTICE_FILE = 'notice.json'
NOTIFIED_FILE = 'notified.json'
# Files the updater never edits: generated LOD sidecars carry their own receipts
SKIPPED_FILE_NAMES = frozenset({'xxmi-generated-lods.ini'})

_HASH_VALUE = re.compile(r'^[0-9a-f]{8}$')
_VERSION = re.compile(r'^[0-9]{1,6}(?:\.[0-9]{1,6}){0,3}$')
# `hash = 0123abcd` with optional trailing comment; group 1 is the value
# Lines may end in LF, CRLF or a lone CR, so a line starts at the file start or after either
_HASH_LINE = re.compile(rb'(?:\A|(?<=\n)|(?<=\r))[ \t]*hash[ \t]*=[ \t]*([0-9a-fA-F]{8})[ \t]*(?:;[^\r\n]*)?(?=\r?\n|\r|\Z)',
                        re.IGNORECASE)


class CatalogError(ValueError):
    pass


def state_path_for(launcher_root: Path, importer: str) -> Path:
    """Folder of an importer's update state, report and notice."""
    return Path(launcher_root) / STATE_FOLDER / importer


def version_key(version: str) -> tuple[int, ...]:
    """Numeric version parts without trailing zeros: `3.4` and `3.4.0` are the same patch."""
    key = tuple(int(part) for part in version.split('.'))
    while len(key) > 1 and key[-1] == 0:
        key = key[:-1]
    return key


def version_covers(patch_version: str, game_version: str) -> bool:
    """`3.4` covers game file version `3.4.0.12345`: its parts are a prefix of the game's."""
    patch = tuple(int(part) for part in patch_version.split('.'))
    game = tuple(int(part) for part in game_version.split('.'))
    return game[:len(patch)] == patch


@dataclass(frozen=True)
class HashRule:
    old: str
    new: str
    # Apply only to mods that also hold one of these hashes (for values shared between assets)
    requires_any: frozenset[str] = frozenset()
    note: str = ''


@dataclass(frozen=True)
class ManualFix:
    hash: str
    reason: str


@dataclass(frozen=True)
class CatalogPatch:
    game_version: str
    rules: tuple[HashRule, ...]
    manual: tuple[ManualFix, ...]

    @property
    def key(self) -> tuple[int, ...]:
        return version_key(self.game_version)

    def mapping_for(self, mod_hashes: set[str]) -> dict[str, str]:
        return {rule.old: rule.new for rule in self.rules
                if not rule.requires_any or rule.requires_any & mod_hashes}

    def hashes(self) -> set[str]:
        values = {rule.old for rule in self.rules} | {fix.hash for fix in self.manual}
        return values | {required for rule in self.rules for required in rule.requires_any}


@dataclass(frozen=True)
class Catalog:
    importer: str
    patches: tuple[CatalogPatch, ...]
    sha256: str

    def covering_patch(self, game_version: str) -> CatalogPatch | None:
        matches = [patch for patch in self.patches if version_covers(patch.game_version, game_version)]
        return max(matches, key=lambda patch: len(patch.game_version.split('.')), default=None)

    def steps(self, target: CatalogPatch, position: str | None) -> list[CatalogPatch]:
        """Patches to apply, oldest first, to bring a file from `position` up to `target`.

        A file with no known position gets only the target patch: those are the hashes that broke
        mods which worked before it.
        """
        if position is None:
            return [target]
        start = version_key(position)
        return [patch for patch in self.patches if start < patch.key <= target.key]


_CATALOG_KEYS = {'format', 'importer', 'patches', 'description', 'updated'}
_PATCH_KEYS = {'game_version', 'rules', 'manual', 'note'}
_RULE_KEYS = {'old', 'new', 'requires_any', 'note'}
_MANUAL_KEYS = {'hash', 'reason'}


def _hash(value, where: str) -> str:
    if not isinstance(value, str) or not _HASH_VALUE.match(value.lower()):
        raise CatalogError(f'{where}: expected an 8-digit hex hash, got {value!r}')
    return value.lower()


def _text(value, where: str) -> str:
    if value is None:
        return ''
    if not isinstance(value, str) or len(value) > 500:
        raise CatalogError(f'{where}: expected a short text')
    return value


def _object(value, keys: set[str], where: str) -> dict:
    if not isinstance(value, dict):
        raise CatalogError(f'{where}: expected an object')
    unknown = set(value) - keys
    if unknown:
        # A misspelled key (e.g. `requires-any`) must not silently widen a rule
        raise CatalogError(f'{where}: unknown keys {sorted(unknown)}')
    return value


def _list(value, where: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise CatalogError(f'{where}: expected a list')
    return value


def parse_catalog(data: bytes, importer: str) -> Catalog:
    """Validate a catalog strictly. Any problem rejects the whole catalog."""
    if len(data) > MAX_CATALOG_BYTES:
        raise CatalogError('catalog is too large')
    try:
        document = json.loads(data.decode('utf-8-sig'))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CatalogError(f'catalog is not valid JSON: {error}') from None
    document = _object(document, _CATALOG_KEYS, 'catalog')
    if document.get('format') != CATALOG_FORMAT:
        raise CatalogError(f'unsupported catalog format {document.get("format")!r}')
    if document.get('importer') != importer:
        raise CatalogError(f'catalog is for {document.get("importer")!r}, not {importer!r}')
    if not isinstance(document.get('patches'), list):
        raise CatalogError('catalog needs a "patches" list')

    patches = []
    seen_versions = set()
    for index, raw_patch in enumerate(document['patches']):
        where = f'patches[{index}]'
        raw_patch = _object(raw_patch, _PATCH_KEYS, where)
        game_version = raw_patch.get('game_version')
        if not isinstance(game_version, str) or not _VERSION.match(game_version):
            raise CatalogError(f'{where}: invalid game_version {game_version!r}')
        if version_key(game_version) in seen_versions:
            raise CatalogError(f'{where}: game_version {game_version} is listed twice')
        seen_versions.add(version_key(game_version))

        rules, olds = [], set()
        for rule_index, raw_rule in enumerate(_list(raw_patch.get('rules'), f'{where}.rules')):
            rule_where = f'{where}.rules[{rule_index}]'
            raw_rule = _object(raw_rule, _RULE_KEYS, rule_where)
            old, new = _hash(raw_rule.get('old'), rule_where), _hash(raw_rule.get('new'), rule_where)
            if old == new:
                raise CatalogError(f'{rule_where}: old and new are the same hash')
            if old in olds:
                raise CatalogError(f'{rule_where}: {old} has two replacements in one patch')
            olds.add(old)
            rules.append(HashRule(
                old=old, new=new,
                requires_any=frozenset(_hash(value, rule_where)
                                       for value in _list(raw_rule.get('requires_any'), rule_where)),
                note=_text(raw_rule.get('note'), rule_where),
            ))
        # A chain or swap inside one patch (A->B with C->A) would break mods that are already
        # updated. Without it, applying a patch to an updated mod changes nothing.
        for rule in rules:
            if rule.new in olds:
                raise CatalogError(f'{where}: {rule.new} is both a new and an old hash; list it under manual')

        manual = []
        for fix_index, raw_fix in enumerate(_list(raw_patch.get('manual'), f'{where}.manual')):
            fix_where = f'{where}.manual[{fix_index}]'
            raw_fix = _object(raw_fix, _MANUAL_KEYS, fix_where)
            fix_hash = _hash(raw_fix.get('hash'), fix_where)
            if fix_hash in olds:
                raise CatalogError(f'{fix_where}: {fix_hash} is also an automatic rule')
            manual.append(ManualFix(fix_hash, _text(raw_fix.get('reason'), fix_where)))

        _text(raw_patch.get('note'), where)
        patches.append(CatalogPatch(game_version, tuple(rules), tuple(manual)))

    patches.sort(key=lambda patch: patch.key)
    return Catalog(importer, tuple(patches), hashlib.sha256(data).hexdigest())


# region Mod files

def _is_utf16(data: bytes) -> bool:
    return data.startswith((b'\xff\xfe', b'\xfe\xff')) or b'\x00' in data


def find_hashes(data: bytes) -> list[tuple[int, int, str]]:
    """(start, end, lowercase value) of each `hash = ` value in an INI's bytes."""
    return [(match.start(1), match.end(1), match.group(1).decode('ascii').lower())
            for match in _HASH_LINE.finditer(data)]


def rewrite_hashes(data: bytes, mapping: dict[str, str]) -> tuple[bytes, int]:
    """Replace mapped `hash = ` values in place, keeping each value's letter case style."""
    pieces, position, changes = [], 0, 0
    for start, end, value in find_hashes(data):
        new = mapping.get(value)
        if new is None:
            continue
        original = data[start:end]
        replacement = new.upper() if original.upper() == original and original.lower() != original else new
        pieces += [data[position:start], replacement.encode('ascii')]
        position = end
        changes += 1
    if not changes:
        return data, 0
    pieces.append(data[position:])
    return b''.join(pieces), changes


def _is_link(path: str) -> bool:
    isjunction = getattr(os.path, 'isjunction', None)
    return os.path.islink(path) or bool(isjunction and isjunction(path))


@dataclass
class ModFolder:
    path: Path
    ini_files: list[Path]


def find_mods(mods_path: Path, errors: list[str]) -> list[ModFolder]:
    """Mods under the Mods folder (disabled ones included).

    A mod is the shallowest folder that directly holds an .ini file, with everything under it, so
    folders that only group mods (`Mods/Agents/Anby`, `Mods/Agents/Ellen`) are not one mod.
    Linked folders are left out: they belong to another library.
    """
    mods = []

    def on_error(error: OSError):
        errors.append(f'could not list {error.filename}: {error.strerror or error}')

    pending = [str(mods_path)]
    try:
        if not mods_path.is_dir():
            errors.append(f'Mods folder not found: {mods_path}')
            return mods
    except OSError as error:
        on_error(error)
        return mods
    while pending:
        directory = pending.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name.lower())
        except OSError as error:
            on_error(error)
            continue
        folders = []
        holds_ini = False
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if not _is_link(entry.path):
                        folders.append(entry.path)
                elif entry.name.lower().endswith('.ini'):
                    holds_ini = True
            except OSError as error:
                on_error(error)
        if holds_ini and directory != str(mods_path):
            mods.append(ModFolder(Path(directory), list(_iter_ini_files(Path(directory), on_error))))
        else:
            if holds_ini:
                # Loose INIs directly in Mods: each one is its own mod
                for entry in entries:
                    if entry.name.lower().endswith('.ini') and entry.is_file(follow_symlinks=False):
                        mods.append(ModFolder(Path(entry.path), [Path(entry.path)]))
            pending.extend(reversed(folders))
    return mods


def _iter_ini_files(mod_path: Path, on_error):
    for directory, folders, files in os.walk(mod_path, onerror=on_error):
        folders[:] = sorted((name for name in folders if not _is_link(os.path.join(directory, name))), key=str.lower)
        for name in sorted(files, key=str.lower):
            if name.lower().endswith('.ini') and name.lower() not in SKIPPED_FILE_NAMES:
                yield Path(directory) / name

# endregion


# region Durable state

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_atomic(path: Path, data: bytes):
    """Write a whole file or nothing: a reader sees either the old or the new bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_json(path: Path, value: dict):
    write_atomic(path, json.dumps(value, indent=2, sort_keys=True).encode('utf-8'))


def _clean_state(state: dict) -> dict:
    """Drop damaged values so one bad edit of state.json can't break every later run."""
    clean = {}
    for key in ('updated_for_game_version', 'updated_for_patch', 'catalog_sha256'):
        if isinstance(state.get(key), str):
            clean[key] = state[key]
    if isinstance(state.get('updated_for_patch'), str) and not _VERSION.match(state['updated_for_patch']):
        clean.pop('updated_for_patch')
    if isinstance(state.get('last_catalog_attempt'), (int, float)) and not isinstance(state['last_catalog_attempt'], bool):
        clean['last_catalog_attempt'] = state['last_catalog_attempt']
    for key in ('files', 'staged'):
        value = state.get(key)
        if isinstance(value, dict):
            clean[key] = {name: entry for name, entry in value.items()
                          if isinstance(name, str) and isinstance(entry, dict)}
    return clean


class UpdaterLock:
    """Non-blocking single-run lock. A lock left by a dead process is taken over."""

    def __init__(self, path: Path, stale_seconds: float = 6 * 60 * 60):
        self.path = path
        self.stale_seconds = stale_seconds
        self.acquired = False

    def acquire(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            for _ in range(2):
                try:
                    fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    if not self._take_over_stale():
                        return False
                    continue
                with os.fdopen(fd, 'w') as file:
                    file.write(str(os.getpid()))
                self.acquired = True
                return True
        except OSError:
            # e.g. Windows reports a lock file pending deletion as access denied
            return False
        return False

    def _take_over_stale(self) -> bool:
        try:
            age = time.time() - self.path.stat().st_mtime
        except OSError:
            return True
        owner = self._owner()
        if age < self.stale_seconds:
            # A fresh lock whose owner hasn't written its PID yet counts as held
            if owner is None or _pid_alive(owner):
                return False
        # Remove it only if it is still the same lock we judged stale
        if self._owner() != owner:
            return False
        os.unlink(self.path)
        return True

    def _owner(self) -> int | None:
        try:
            return int(self.path.read_text().strip())
        except (OSError, ValueError):
            return None

    def release(self):
        if self.acquired:
            self.acquired = False
            try:
                os.unlink(self.path)
            except OSError:
                pass


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if pid == os.getpid():
        return True
    try:
        import psutil
        return psutil.pid_exists(pid)
    except ImportError:
        pass
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True

# endregion


class StateSaveError(OSError):
    pass


@dataclass
class RunReport:
    status: str = 'not-run'
    reason: str = ''
    game_version: str | None = None
    catalog_patch: str | None = None
    updated_files: list[str] = field(default_factory=list)
    hash_changes: int = 0
    staged_files: list[str] = field(default_factory=list)
    applied_staged_files: list[str] = field(default_factory=list)
    manual_mods: dict[str, list[str]] = field(default_factory=dict)
    skipped_files: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class _ModFile:
    path: Path
    relative: str
    data: bytes
    position: str | None


class ModHashUpdater:
    """One update run. `fetch_catalog` returns the catalog bytes (it may raise).

    Progress is kept per file in the state: `files[relative] = {sha256, patch, prev_sha256, prev_patch}`
    says the file holding bytes `sha256` is up to date through catalog patch `patch`. It is saved
    before each write, so a run killed at any point leaves every file at a known patch, and no
    patch is ever applied to the same file twice. Files without a record are at the patch of the
    last complete update (`updated_for_patch`), or at no known patch on the first run.
    """

    def __init__(
        self,
        importer: str,
        mods_path: Path,
        state_path: Path,
        game_version: Callable[[], str | None],
        fetch_catalog: Callable[[], bytes],
        *,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        stop: threading.Event | None = None,
    ):
        self.importer = importer
        self.mods_path = Path(mods_path)
        self.state_path = Path(state_path)
        self.game_version = game_version
        self.fetch_catalog = fetch_catalog
        self.now = now
        self.sleep = sleep
        self.stop = stop or threading.Event()
        self.state_file = self.state_path / STATE_FILE
        self.state: dict = {}

    # region Run

    def run(self) -> RunReport:
        started = time.perf_counter()
        report = RunReport()
        lock = UpdaterLock(self.state_path / LOCK_FILE)
        if not lock.acquire():
            report.status, report.reason = 'skipped', 'another update is running'
            return report
        try:
            self.state = _clean_state(_load_json(self.state_file))
            self._run_locked(report)
        except StateSaveError as error:
            report.status, report.reason = 'stopped', f'could not save progress: {error}'
        finally:
            lock.release()
            report.seconds = round(time.perf_counter() - started, 3)
            try:
                _save_json(self.state_path / REPORT_FILE, report.as_dict())
            except OSError:
                log.debug('Could not write the mod hash update report', exc_info=True)
            save_notice(self.state_path, report.as_dict())
        return report

    def _run_locked(self, report: RunReport):
        self._apply_staged(report)

        game_version = self.game_version()
        report.game_version = game_version
        if not game_version or not _VERSION.match(game_version):
            report.status, report.reason = 'skipped', 'game version unknown'
            return

        if self.state.get('updated_for_game_version') == game_version:
            report.status, report.reason = 'up-to-date', 'mods already updated for this game version'
            return

        last_attempt = self.state.get('last_catalog_attempt')
        if last_attempt is not None and 0 <= self.now() - last_attempt < CHECK_INTERVAL_SECONDS:
            report.status, report.reason = 'skipped', 'catalog was checked less than 24 hours ago'
            return

        # Record the attempt before the request, so a crash or failure still counts against the daily limit
        self.state['last_catalog_attempt'] = self.now()
        # If the attempt can't be recorded, don't request: the daily limit must hold
        self._save_state(required=True)

        try:
            catalog = parse_catalog(self.fetch_catalog(), self.importer)
        except CatalogError as error:
            report.status, report.reason = 'failed', f'catalog rejected: {error}'
            return
        except Exception as error:
            report.status, report.reason = 'failed', f'catalog unavailable: {error}'
            return
        if self.stop.is_set():
            report.status, report.reason = 'stopped', 'stopped before mods were checked'
            return

        target = catalog.covering_patch(game_version)
        if target is None:
            report.status, report.reason = 'waiting', f'catalog has no entry for game version {game_version} yet'
            return
        report.catalog_patch = target.game_version

        complete = self._update_mods(catalog, target, report)
        if self.stop.is_set():
            report.status, report.reason = 'stopped', 'stopped before all mods were checked'
            return
        if not complete:
            report.status = 'partial'
            report.reason = 'some files could not be read or written yet; they are tried again on a later run'
            return

        self.state['updated_for_game_version'] = game_version
        self.state['updated_for_patch'] = target.game_version
        self.state['catalog_sha256'] = catalog.sha256
        # Every file is now at the target patch: per-file records are no longer needed
        self.state.pop('files', None)
        self._save_state()
        report.status = 'updated' if report.updated_files else 'up-to-date'

    # endregion

    # region Mods

    def _position(self, relative: str, data: bytes) -> str | None:
        record = self.state.get('files', {}).get(relative)
        baseline = self.state.get('updated_for_patch')
        if record:
            digest = _sha256(data)
            if digest == record.get('sha256') and isinstance(record.get('patch'), str):
                return record['patch']
            if digest == record.get('prev_sha256'):
                previous = record.get('prev_patch')
                return previous if isinstance(previous, str) else baseline
        return baseline

    def _update_mods(self, catalog: Catalog, target: CatalogPatch, report: RunReport) -> bool:
        """Bring every mod file to the target patch. False if anything has to be tried again later."""
        complete = True
        relevant = set()
        for patch in catalog.patches:
            if patch.key <= target.key:
                relevant |= patch.hashes()

        errors = []
        mods = find_mods(self.mods_path, errors)
        report.errors += errors
        if errors:
            complete = False
        if not relevant:
            return complete

        for mod in mods:
            if self.stop.is_set():
                return False
            mod_name = mod.path.relative_to(self.mods_path).as_posix()
            files = []
            for ini_path in mod.ini_files:
                relative = ini_path.relative_to(self.mods_path).as_posix()
                try:
                    stat = ini_path.lstat()
                    if ini_path.is_symlink() or stat.st_nlink > 1:
                        # Writing would break the link to another library's copy
                        report.skipped_files[relative] = 'linked file is not edited'
                        continue
                    if stat.st_size > MAX_INI_BYTES:
                        report.skipped_files[relative] = 'file is too large'
                        continue
                    data = ini_path.read_bytes()
                except OSError as error:
                    report.skipped_files[relative] = f'could not read: {error.strerror or error}'
                    complete = False
                    continue
                if _is_utf16(data):
                    if any(value.encode('utf-16-le') in data for value in relevant):
                        report.skipped_files[relative] = 'UTF-16 files are not edited'
                    continue
                files.append(_ModFile(ini_path, relative, data, self._position(relative, data)))

            if not files:
                continue
            manual, planned = self._plan_mod(files, catalog, target)
            if manual:
                report.manual_mods[mod_name] = sorted(manual)
                continue
            for mod_file, new_data, changes in planned:
                if self.stop.is_set():
                    return False
                if self._write_mod_file(mod_file, new_data, target.game_version, report):
                    report.updated_files.append(mod_file.relative)
                    report.hash_changes += changes
                else:
                    complete = False
        return complete

    @staticmethod
    def _plan_mod(files: list[_ModFile], catalog: Catalog, target: CatalogPatch):
        """Simulate the patches on one mod: (manual reasons, [(file, new bytes, changes)])."""
        steps = {id(mod_file): catalog.steps(target, mod_file.position) for mod_file in files}
        all_steps = sorted({patch.key: patch for patches in steps.values() for patch in patches}.values(),
                           key=lambda patch: patch.key)
        current = {id(mod_file): mod_file.data for mod_file in files}
        changes = {id(mod_file): 0 for mod_file in files}
        manual = set()
        for patch in all_steps:
            # Guards look at the whole mod; only files that are behind this patch are changed
            mod_hashes = {value for data in current.values() for _, _, value in find_hashes(data)}
            stepping = [mod_file for mod_file in files if patch in steps[id(mod_file)]]
            stepping_hashes = {value for mod_file in stepping for _, _, value in find_hashes(current[id(mod_file)])}
            for fix in patch.manual:
                if fix.hash in stepping_hashes:
                    manual.add(f'{fix.hash}: {fix.reason}' if fix.reason else fix.hash)
            mapping = patch.mapping_for(mod_hashes)
            if not mapping or not (mapping.keys() & stepping_hashes):
                continue
            for mod_file in stepping:
                new_data, count = rewrite_hashes(current[id(mod_file)], mapping)
                if count:
                    current[id(mod_file)] = new_data
                    changes[id(mod_file)] += count
        if manual:
            return manual, []
        planned = [(mod_file, current[id(mod_file)], changes[id(mod_file)])
                   for mod_file in files if current[id(mod_file)] != mod_file.data]
        return set(), planned

    def _record(self, relative: str, old_data: bytes, old_position: str | None, new_data: bytes, patch: str):
        """Save the file's new patch before writing it (see the class docstring)."""
        self.state.setdefault('files', {})[relative] = {
            'sha256': _sha256(new_data), 'patch': patch,
            'prev_sha256': _sha256(old_data), 'prev_patch': old_position,
        }
        self._save_state(required=True)

    def _write_mod_file(self, mod_file: _ModFile, new_data: bytes, patch: str, report: RunReport) -> bool:
        self._record(mod_file.relative, mod_file.data, mod_file.position, new_data, patch)
        for attempt in range(WRITE_RETRIES):
            try:
                # The file must still hold the bytes the plan was made from
                if mod_file.path.read_bytes() != mod_file.data:
                    report.skipped_files[mod_file.relative] = 'changed while updating; checked again next run'
                    return False
                write_atomic(mod_file.path, new_data)
                return True
            except PermissionError:
                if attempt + 1 < WRITE_RETRIES:
                    self.sleep(WRITE_RETRY_DELAY * (attempt + 1))
            except OSError as error:
                report.skipped_files[mod_file.relative] = f'could not write: {error.strerror or error}'
                return False
        self._stage(mod_file.relative, mod_file.data, new_data)
        report.staged_files.append(mod_file.relative)
        return False

    # endregion

    # region Staging

    def _staged_dir(self) -> Path:
        return self.state_path / STAGED_FOLDER

    def _stage(self, relative: str, old_data: bytes, new_data: bytes):
        name = hashlib.sha256(relative.encode('utf-8')).hexdigest()[:32]
        write_atomic(self._staged_dir() / f'{name}.ini', new_data)
        self.state.setdefault('staged', {})[relative] = {
            'file': f'{name}.ini', 'expected_sha256': _sha256(old_data), 'staged_sha256': _sha256(new_data),
        }
        self._save_state(required=True)

    def _apply_staged(self, report: RunReport):
        """Write files staged by an earlier run, if they still hold the bytes the update was planned from.

        The file's record (saved when it was staged) already names the staged bytes' patch.
        """
        staged = self.state.get('staged')
        if not staged:
            return
        for relative, entry in list(staged.items()):
            if self.stop.is_set():
                return
            try:
                target = self.mods_path / Path(relative)
                if not os.path.abspath(target).startswith(os.path.abspath(self.mods_path) + os.sep):
                    raise ValueError('outside the Mods folder')
                new_data = (self._staged_dir() / entry['file']).read_bytes()
                if _sha256(new_data) != entry['staged_sha256']:
                    raise ValueError('staged copy is damaged')
                current = _sha256(target.read_bytes())
                if current == entry['expected_sha256']:
                    write_atomic(target, new_data)
                    report.applied_staged_files.append(relative)
                elif current != entry['staged_sha256']:
                    report.skipped_files[relative] = 'changed since it was staged; checked again'
            except PermissionError:
                continue
            except (OSError, KeyError, TypeError, ValueError) as error:
                report.skipped_files[relative] = f'staged update dropped: {error}'
            staged.pop(relative, None)
            try:
                (self._staged_dir() / str(entry.get('file', ''))).unlink(missing_ok=True)
            except (OSError, AttributeError):
                pass
            self._save_state(required=True)

    # endregion

    def _save_state(self, required: bool = False):
        for attempt in range(WRITE_RETRIES):
            try:
                _save_json(self.state_file, self.state)
                return
            except OSError as error:
                last_error = error
                if attempt + 1 < WRITE_RETRIES:
                    self.sleep(WRITE_RETRY_DELAY * (attempt + 1))
        if required:
            # Without a saved record, a later run could apply a patch to the same file twice
            raise StateSaveError(str(last_error))
        log.warning('Could not save the mod hash update state: %s', last_error)


# region Notices

NOTICE_LIST_LIMIT = 3
MAX_NOTICE_BYTES = 4 * 1024 * 1024
# Runs that never reached the mods have nothing to tell
_QUIET_STATUSES = frozenset({'not-run', 'skipped', 'waiting'})
# Skip reasons (see `_update_mods`, `_write_mod_file`, `_apply_staged`) of files that were in use or
# changed meanwhile and are tried again on a later run
RETRIED_SKIP_REASONS = ('could not read', 'could not write', 'changed while updating', 'changed since it was staged')


def _text_list(value) -> list[str]:
    return sorted({item for item in value if isinstance(item, str)}) if isinstance(value, list) else []


def notice_details(report) -> dict | None:
    """What a run report (`RunReport.as_dict()`) has worth telling the user, or None if nothing.

    That is: files that were updated, mods that need a manual fix, and files that were in use or
    changed meanwhile (staged or skipped, written on a later run). Damaged values are ignored.
    """
    if not isinstance(report, dict) or report.get('status') in _QUIET_STATUSES:
        return None
    hash_changes = report.get('hash_changes')
    if not isinstance(hash_changes, int) or isinstance(hash_changes, bool) or hash_changes < 0:
        hash_changes = 0
    manual = report.get('manual_mods')
    manual_mods = {name: _text_list(reasons) for name, reasons in manual.items()
                   if isinstance(name, str)} if isinstance(manual, dict) else {}
    skipped = report.get('skipped_files')
    retried = [name for name, reason in skipped.items()
               if isinstance(name, str) and isinstance(reason, str) and reason.startswith(RETRIED_SKIP_REASONS)
               ] if isinstance(skipped, dict) else []
    details = {
        'status': report.get('status') if isinstance(report.get('status'), str) else '',
        'game_version': report.get('game_version') if isinstance(report.get('game_version'), str) else None,
        'catalog_patch': report.get('catalog_patch') if isinstance(report.get('catalog_patch'), str) else None,
        'updated_files': _text_list(report.get('updated_files')),
        'hash_changes': hash_changes,
        'manual_mods': manual_mods,
        'waiting_files': sorted(set(_text_list(report.get('staged_files'))) | set(retried)),
    }
    if not (details['updated_files'] or details['manual_mods'] or details['waiting_files']):
        return None
    return details


def notice_key(details: dict) -> str:
    """Identifies a notice by its content, so the same outcome is never shown twice."""
    return hashlib.sha256(json.dumps(details, sort_keys=True).encode('utf-8')).hexdigest()


def _md_text(value) -> str:
    """Plain text for the Markdown message box: one short line, no markup or HTML."""
    text = ' '.join(str(value).split())
    if len(text) > 200:
        text = text[:199] + '\u2026'
    text = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    # Characters Python-Markdown can escape; braces too, so a name is never read as a locale placeholder
    return re.sub(r'([\\`*_\[\]{}()#+!-])', r'\\\1', text)


def _capped(items: list[str], limit: int) -> list[str]:
    shown = items[:max(1, limit)]
    if len(items) > len(shown):
        shown.append(L('mod_hash_notice_more', 'and {count} more').format(count=len(items) - len(shown)))
    return shown


def format_notice(details: dict, report_path: Path | str | None = None, limit: int = NOTICE_LIST_LIMIT) -> str:
    """The message for `notice_details(...)`, with lists capped to `limit` entries and "and N more"."""
    parts = []
    if details['updated_files']:
        parts.append(L('mod_hash_notice_updated',
                       'Mod files updated for game patch {patch}: **{files}** ({changes} hash changes).').format(
            patch=_md_text(details.get('catalog_patch') or details.get('game_version') or '?'),
            files=len(details['updated_files']),
            changes=details['hash_changes'],
        ))
    if details['manual_mods']:
        mods = []
        for name in sorted(details['manual_mods'], key=str.lower):
            reasons = details['manual_mods'][name]
            reason = '; '.join(_md_text(text) for text in _capped(reasons, limit)) if reasons else ''
            mods.append(f'**{_md_text(name)}**: {reason}' if reason else f'**{_md_text(name)}**')
        parts.append(L('mod_hash_notice_manual',
                       'Mods that need a manual fix and were left unchanged: **{count}**').format(count=len(mods)))
        parts.append('\n'.join(f'- {line}' for line in _capped(mods, limit)))
    if details['waiting_files']:
        parts.append(L('mod_hash_notice_waiting',
                       'Files that were in use or changed during the update: **{count}**. '
                       'They are updated on a later launch.').format(count=len(details['waiting_files'])))
    if report_path is not None:
        parts.append(L('mod_hash_notice_report', 'Full report: {path}').format(path=_md_text(report_path)))
    return '\n\n'.join(str(part) for part in parts)


def save_notice(state_path: Path, report: dict):
    """Keep a report worth telling the user about until it is shown. Never raises."""
    try:
        if notice_details(report) is not None:
            _save_json(Path(state_path) / NOTICE_FILE, report)
    except Exception:
        log.debug('Could not write the mod hash update notice', exc_info=True)


def _read_report(path: Path) -> dict | None:
    with open(path, 'rb') as file:
        data = file.read(MAX_NOTICE_BYTES + 1)
    if len(data) > MAX_NOTICE_BYTES:
        return None
    value = json.loads(data.decode('utf-8'))
    return value if isinstance(value, dict) else None


@dataclass(frozen=True)
class PendingNotice:
    key: str
    details: dict
    report_path: Path

    def message(self, limit: int = NOTICE_LIST_LIMIT) -> str:
        return format_notice(self.details, self.report_path, limit)


def pending_notice(state_path: Path) -> PendingNotice | None:
    """The notice not shown yet, if any. Reads `notice.json`, or a `last-run.json` written before
    notices existed. Never raises: a damaged or missing file means there is nothing to show."""
    try:
        state_path = Path(state_path)
        notice_path = state_path / NOTICE_FILE
        source = notice_path if notice_path.is_file() else state_path / REPORT_FILE
        if not source.is_file():
            return None
        details = notice_details(_read_report(source))
        if details is None:
            return None
        key = notice_key(details)
        if _load_json(state_path / NOTIFIED_FILE).get('key') == key:
            return None
        return PendingNotice(key, details, state_path / REPORT_FILE)
    except Exception:
        log.debug('Could not read the mod hash update notice', exc_info=True)
        return None


def mark_notice_shown(state_path: Path, key: str) -> bool:
    """Record that the notice with `key` was shown, so it never shows again. Never raises."""
    try:
        _save_json(Path(state_path) / NOTIFIED_FILE, {'key': key, 'shown_at': time.time()})
        return True
    except Exception:
        log.warning('Could not record that the mod hash update notice was shown', exc_info=True)
        return False

# endregion


def fetch_url(url: str, proxies: dict | None = None, verify_ssl: bool = True, timeout: float = 15.0) -> bytes:
    """Download a catalog over HTTPS (or read a local file path), at most MAX_CATALOG_BYTES."""
    if url.lower().startswith('http://'):
        raise ValueError('the catalog must be fetched over HTTPS')
    if not url.lower().startswith('https://'):
        with open(url, 'rb') as file:
            return file.read(MAX_CATALOG_BYTES + 1)
    import requests
    with requests.get(url, timeout=timeout, proxies=proxies or None, verify=verify_ssl, stream=True,
                      headers={'Accept': 'application/json'}) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(64 * 1024):
            data += chunk
            if len(data) > MAX_CATALOG_BYTES:
                break
        return bytes(data)


class BackgroundModHashUpdate:
    """Runs one ModHashUpdater on a background thread. Never raises into the caller."""

    running: set['BackgroundModHashUpdate'] = set()
    _running_lock = threading.Lock()

    def __init__(self, updater: ModHashUpdater, on_finish: Callable[[RunReport], None] | None = None):
        self.updater = updater
        self.on_finish = on_finish
        self.report: RunReport | None = None
        self.thread = threading.Thread(target=self._run, name='ModHashUpdate', daemon=True)

    @classmethod
    def start(cls, updater: ModHashUpdater, on_finish=None) -> 'BackgroundModHashUpdate | None':
        try:
            job = cls(updater, on_finish)
            with cls._running_lock:
                cls.running.add(job)
            job.thread.start()
            return job
        except Exception:
            log.exception('Could not start the mod hash update')
            return None

    def _run(self):
        try:
            self.report = self.updater.run()
            log.info('Mod hash update: %s (%s); %d files updated, %d staged, %d mods need a manual fix',
                     self.report.status, self.report.reason, len(self.report.updated_files),
                     len(self.report.staged_files), len(self.report.manual_mods))
            if self.on_finish is not None:
                self.on_finish(self.report)
        except Exception:
            log.exception('Mod hash update failed')
        finally:
            with self._running_lock:
                self.running.discard(self)

    @classmethod
    def finish_running(cls, timeout: float) -> bool:
        """At exit: give running updates up to `timeout` seconds, then stop them between files.

        Every file write is atomic and progress is recorded per file, so a stopped run resumes cleanly.
        Returns True if nothing was left running.
        """
        with cls._running_lock:
            jobs = list(cls.running)
        deadline = time.monotonic() + timeout
        for job in jobs:
            job.join(max(0.0, deadline - time.monotonic()))
        for job in jobs:
            if job.thread.is_alive():
                job.updater.stop.set()
                job.join(1.0)
        return not any(job.thread.is_alive() for job in jobs)

    def join(self, timeout: float | None = None):
        self.thread.join(timeout)
