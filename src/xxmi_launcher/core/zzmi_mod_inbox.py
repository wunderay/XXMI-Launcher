"""Install complete mod ZIPs from a user-selected ZZMI download folder."""

from dataclasses import replace
import hashlib
import json
from itertools import islice
import logging
import os
import re
import stat
import tempfile
import zlib
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from core.mod_state_snapshot import SnapshotError, checked_path, safe_relative

log = logging.getLogger(__name__)
RECEIPT = '.xxmi-import.json'
MAX_FILES = 20_000
MAX_BYTES = 8 * 1024**3
MAX_INI = 2 * 1024**2
OVERRIDE = re.compile(r'^\[(textureoverride|shaderoverride)[^]\r\n]*\]', re.IGNORECASE)
HASH = re.compile(r'^hash\s*=\s*(?:0x)?([0-9a-f]{1,16})', re.IGNORECASE)
DATA_EXTENSIONS = {
    '.ini', '.buf', '.ib', '.vb', '.dds', '.png', '.jpg', '.jpeg', '.tga', '.bmp', '.webp',
    '.hlsl', '.hlsli', '.txt', '.md', '.json', '.csv', '.fmt', '.obj', '.mtl', '.bin',
}


def fingerprint(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def zip_members(archive):
    members = archive.infolist()
    if len(members) > MAX_FILES or sum(item.file_size for item in members) > MAX_BYTES:
        raise ValueError('Archive exceeds the ZZMI import size limit')
    files = {}
    directories = {}
    has_ini = False
    for item in members:
        name = item.orig_filename.replace('\\', '/')
        path = PurePosixPath(safe_relative(name[:-1] if item.is_dir() else name))
        kind = stat.S_IFMT(item.external_attr >> 16)
        if kind not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG) or item.external_attr & 0x400:
            raise ValueError(f'Unsupported ZIP member type: {name}')
        if item.flag_bits & 1:
            raise ValueError('Encrypted ZIP archives are unsupported')
        key = path.as_posix().casefold()
        parents = (path, *path.parents) if item.is_dir() else path.parents
        for parent in parents:
            parent_key = parent.as_posix().casefold()
            if parent_key in files or directories.setdefault(parent_key, parent) != parent:
                raise ValueError(f'Conflicting ZIP paths: {name}')
        if item.is_dir():
            continue
        if key in files or key in directories:
            raise ValueError(f'Conflicting ZIP paths: {name}')
        if path.suffix.casefold() not in DATA_EXTENSIONS or path.name.casefold() in ('d3dx.ini', RECEIPT):
            raise ValueError(f'Unsupported ZZMI mod file: {name}')
        has_ini |= path.suffix.casefold() == '.ini'
        files[key] = item, path
    if not has_ini:
        raise ValueError('Archive contains no ZZMI mod INI')
    return files.values()


def _selectors(data):
    encoding = 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    section = None
    for line in data.decode(encoding, errors='replace').splitlines():
        line = line.strip()
        if line.startswith('['):
            section = OVERRIDE.match(line)
        elif section and (selector := HASH.match(line)):
            yield section[1].casefold(), int(selector[1], 16)


def override_hashes(root, current, *, exclude=None):
    for folder, directories, names in root.walk():
        if not current():
            return
        directories[:] = [name for name in directories if not name.casefold().startswith('disabled')
                          and not (folder / name).is_junction() and folder / name != exclude]
        for name in names:
            path = folder / name
            if (path.suffix.casefold() != '.ini' or name.casefold().startswith('disabled')
                    or path.is_symlink() or not path.is_file()):
                continue
            with path.open('rb') as ini:
                data = ini.read(MAX_INI + 1)
            if len(data) <= MAX_INI:
                yield from _selectors(data)


def read_receipt(folder):
    marker = checked_path(folder / RECEIPT)
    if not marker.is_file() or marker.stat().st_size > 4096:
        return {}
    try:
        contents = json.loads(marker.read_text(encoding='utf-8'))
        return contents if isinstance(contents, dict) else {}
    except (ValueError, RecursionError):
        return {}


def already_imported(target, receipt):
    saved = read_receipt(target)
    return all(saved.get(key) == value for key, value in receipt.items())


def _sidecar_receipt(mod, sidecar, data):
    return {'path': sidecar.relative_to(mod).as_posix(), 'sha256': hashlib.sha256(data).hexdigest()}


def _write_atomic(path, data):
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(data)
        pending.replace(checked_path(path))
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _write_receipt(mod, receipt):
    _write_atomic(mod / RECEIPT, json.dumps(receipt).encode('utf-8'))


def sync_installed_lods(importer, game_version, request_dir=None):
    """Check managed LODs before launch, leaving working overrides in place."""
    importer = checked_path(importer)
    mods = checked_path(importer / 'Mods')
    if not mods.is_dir():
        return
    directory = checked_path(request_dir or importer / '.xxmi-lod-repairs')
    version = None
    resolved = False
    for mod in sorted(mods.iterdir()):
        try:
            if mod.name.casefold().startswith('disabled') or mod.is_symlink() or mod.is_junction() or not mod.is_dir():
                continue
            receipt = read_receipt(mod)
            if receipt.get('lod_mapping') is None:
                continue
            if not resolved:
                version = game_version()
                resolved = True
            _sync_mod_lods(mods, mod, receipt, version, directory)
        except (OSError, ValueError, SnapshotError) as error:
            log.warning('Could not check ZZMI LODs for %s: %s', mod.name, error)


def _sync_mod_lods(mods, mod, receipt, version, directory):
    from core.zzmi_lod import LODHealth, LOD_MAP_NAME, LOD_SIDECAR_NAME, render_archive_lods, write_lod_repair_request

    mapping = checked_path(mod / safe_relative(receipt['lod_mapping']))
    if mapping.name != LOD_MAP_NAME:
        raise ValueError('Invalid managed LOD mapping path')
    previous = receipt.get('lod_sidecar')
    if isinstance(previous, dict):
        sidecar = checked_path(mod / safe_relative(previous.get('path')))
        if sidecar.name != LOD_SIDECAR_NAME:
            raise ValueError('Invalid managed LOD sidecar path')
        if sidecar.is_file():
            _sync_existing_lod(mods, mod, receipt, version, directory, mapping, sidecar)
            return
    reason = 'The LOD mapping is missing.'
    try:
        updated = render_archive_lods(mapping.parent, version)
    except ValueError as error:
        reason = str(error)
        updated = None
    if updated is None:
        if previous:
            health = LODHealth('repair-required', f'Managed LOD sidecar is missing. {reason}', None,
                               previous.get('sha256', ''), None)
            write_lod_repair_request(directory, mod_name=mod.name, game_version=version, health=health)
        else:
            log.debug('ZZMI mod %s has no usable LOD mapping for this launch: %s', mod.name, reason)
        return

    sidecar, data = updated
    if _conflicting_lods(mods, mod, data):
        log.warning('Skipped generated LODs for %s because another active mod uses a target hash', mod.name)
        return
    if sidecar.exists():
        raise ValueError('LOD sidecar path already contains an unmanaged file')
    receipt['lod_sidecar'] = _sidecar_receipt(mod, sidecar, data)
    _write_receipt(mod, receipt)
    _write_atomic(sidecar, data)
    log.info('Created missing ZZMI LODs for %s', mod.name)


def _sync_existing_lod(mods, mod, receipt, version, directory, mapping, sidecar):
    from core.zzmi_lod import inspect_archive_lods, read_lod_breakage_proof, write_lod_repair_request

    health = inspect_archive_lods(mapping.parent, version, sidecar)
    actual = {'path': sidecar.relative_to(mod).as_posix(), 'sha256': health.sidecar_sha256}
    pending = receipt.get('lod_pending')
    if isinstance(pending, dict) and actual == pending.get('sidecar'):
        _finish_lod_repair(mod, receipt, directory)
    if receipt['lod_sidecar'] != actual:
        health = replace(health, status='repair-required', reason='Managed sidecar differs from its import receipt.')
        write_lod_repair_request(directory, mod_name=mod.name, game_version=version, health=health)
        return
    if health.status == 'healthy':
        write_lod_repair_request(directory, mod_name=mod.name, game_version=version,
                                 health=replace(health, status='resolved'), existing_only=True)
        return
    request = write_lod_repair_request(directory, mod_name=mod.name, game_version=version, health=health)
    proof = read_lod_breakage_proof(request.with_suffix('.proof.json'))
    if proof is None:
        return
    health = inspect_archive_lods(mapping.parent, version, sidecar, proof=proof)
    if health.replacement is None:
        if health.status != 'healthy':
            write_lod_repair_request(directory, mod_name=mod.name, game_version=version, health=health)
        return
    destination, data = health.replacement
    if destination != sidecar or _conflicting_lods(mods, mod, data):
        health = replace(health, reason='The confirmed repair would conflict with another active override.')
        write_lod_repair_request(directory, mod_name=mod.name, game_version=version, health=health)
        return
    _replace_known_lod(mod, receipt, sidecar, data, directory, version, health)
    log.info('Rebuilt ZZMI LODs for %s using confirmed breakage evidence', mod.name)


def _finish_lod_repair(mod, receipt, directory):
    from core.zzmi_lod import LODHealth, write_lod_repair_request

    pending = receipt['lod_pending']
    previous = receipt['lod_sidecar']
    try:
        generated_version, mapping_sha256 = pending['generated_version'], pending['mapping_sha256']
        game_version, sidecar, previous_sha256 = pending['version'], pending['sidecar'], previous['sha256']
    except (KeyError, TypeError) as error:
        raise ValueError(f'Incomplete LOD repair journal in import receipt: {error!r}') from error
    health = LODHealth('repaired', 'Rebuilt using the reviewed replacement mapping.',
                       generated_version, previous_sha256, mapping_sha256)
    write_lod_repair_request(directory, mod_name=mod.name, game_version=game_version, health=health)
    receipt['lod_sidecar'] = sidecar
    receipt.pop('lod_pending')
    _write_receipt(mod, receipt)


def _replace_known_lod(mod, receipt, sidecar, data, directory, version, health):
    previous = receipt['lod_sidecar']
    with sidecar.open('rb') as stream:
        original = stream.read(4 * 1024**2 + 1)
    if previous != _sidecar_receipt(mod, sidecar, original):
        raise ValueError('The existing LOD sidecar changed during repair')
    backup = checked_path(sidecar.with_name(f"DISABLED_{previous['sha256'][:16]}_{sidecar.name}"))
    if backup.exists():
        with backup.open('rb') as stream:
            if stream.read(len(original) + 1) != original:
                raise ValueError('The LOD rollback path is occupied by different bytes')
    else:
        _write_atomic(backup, original)
    # Journal the new digest and original request before replacing the active file.
    receipt['lod_pending'] = {
        'sidecar': _sidecar_receipt(mod, sidecar, data), 'version': version,
        'generated_version': health.generated_version, 'mapping_sha256': health.mapping_sha256,
    }
    _write_receipt(mod, receipt)
    _write_atomic(sidecar, data)
    _finish_lod_repair(mod, receipt, directory)


def _conflicting_lods(mods, mod, data):
    keys = set(_selectors(data))
    return any(key in keys for key in override_hashes(mods, lambda: True, exclude=mod))


class ZZMIInbox:
    def __init__(self, inbox: Path, importer: Path):
        self.inbox = inbox
        self.importer = importer
        self._observed = {}
        self._processed = {}
        self._scan_error = None

    def poll(self, current, game_version=lambda: None):
        """Process ZIPs unchanged across two scans. The launcher owns scheduling."""
        try:
            if not self.inbox.is_absolute():
                raise ValueError('Use an absolute ZZMI download folder path')
            inbox = checked_path(self.inbox)
            mods = checked_path(self.importer / 'Mods')
            if inbox == mods or inbox in mods.parents or mods in inbox.parents:
                raise ValueError('The download folder must be separate from the ZZMI Mods directory')
            if not mods.is_dir():
                return
            entries = []
            for path in inbox.iterdir():
                if path.suffix.casefold() != '.zip':
                    continue
                try:
                    info = checked_path(path).lstat()
                except (SnapshotError, FileNotFoundError):
                    continue
                if stat.S_ISREG(info.st_mode):
                    entries.append((path, fingerprint(info)))
            self._scan_error = None
        except (OSError, SnapshotError, ValueError) as error:
            if str(error) != self._scan_error:
                log.warning('ZZMI download folder: %s', error)
                self._scan_error = str(error)
            return

        observed, self._observed = self._observed, dict(entries)
        self._processed = {path: stamp for path, stamp in entries if self._processed.get(path) == stamp}
        for path, stamp in sorted(entries):
            if not current():
                return
            if observed.get(path) != stamp or self._processed.get(path) == stamp:
                continue
            try:
                if not self._install(path, stamp, mods, current, game_version):
                    continue
            except (SnapshotError, BadZipFile, ValueError, NotImplementedError, RuntimeError, EOFError, zlib.error) as error:
                log.warning('ZZMI mod import rejected %s: %s', path.name, error)
            except OSError as error:
                log.warning('ZZMI mod import could not read or install %s: %s', path.name, error)
                continue
            self._processed[path] = stamp

    def _install(self, path, stamp, mods, current, game_version):
        name = safe_relative(path.stem)
        target = checked_path(mods / name)
        inactive = checked_path(mods / f'DISABLED_{name}')
        receipt = {'archive': path.name, 'size': stamp[2], 'modified_ns': stamp[3]}
        existing = [folder for folder in (target, inactive) if folder.exists()]
        if any(already_imported(folder, receipt) for folder in existing):
            return True
        if existing:
            raise ValueError(f'Mod folder already exists: {existing[0]}')

        # Use the same volume as Mods so the renderer can only see the complete directory.
        with tempfile.TemporaryDirectory(prefix='.xxmi-import-', dir=mods.parent) as temporary:
            staged = Path(temporary)
            with checked_path(path).open('rb') as source:
                if fingerprint(os.fstat(source.fileno())) != stamp:
                    return False
                with ZipFile(source) as archive:
                    for item, relative in zip_members(archive):
                        if not current():
                            return False
                        destination = staged / relative
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(item) as stream, destination.open('xb') as output:
                            while chunk := stream.read(1024 * 1024):
                                if not current():
                                    return False
                                output.write(chunk)
                if fingerprint(os.fstat(source.fileno())) != stamp or fingerprint(path.lstat()) != stamp:
                    return False
            mappings = list(islice(staged.rglob('xxmi-zzmi-lod.json'), 2))
            if len(mappings) > 1:
                log.warning('ZZMI mod import retained original LODs for %s: multiple mappings', path.name)
            elif mappings:
                from core.zzmi_lod import prepare_archive_lods
                receipt['lod_mapping'] = mappings[0].relative_to(staged).as_posix()
                try:
                    if sidecar := prepare_archive_lods(mappings[0].parent, game_version()):
                        receipt['lod_sidecar'] = _sidecar_receipt(staged, sidecar, sidecar.read_bytes())
                except (ValueError, OSError) as error:
                    log.warning('ZZMI mod import retained original LODs for %s: %s', path.name, error)
            new_hashes = set(override_hashes(staged, current))
            overlap = new_hashes and next((key for key in override_hashes(mods, current) if key in new_hashes), None)
            if overlap:
                target = inactive

            (staged / RECEIPT).write_text(json.dumps(receipt), encoding='utf-8')
            if not current():
                return False
            if checked_path(target).exists():
                raise ValueError(f'Mod folder already exists: {target}')
            staged.rename(target)
        if overlap:
            log.info('Imported %s disabled because override %s is already in use', path.name, f'{overlap[1]:08x}')
        else:
            log.info('Imported ZZMI mod %s into %s', path.name, target)
        return True
