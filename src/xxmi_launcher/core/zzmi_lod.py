"""Create per-distance ZZMI overrides from an authored draw mapping."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from core.mod_state_snapshot import SnapshotError, checked_path, safe_relative


LOD_MAP_NAME = 'xxmi-zzmi-lod.json'
LOD_SIDECAR_NAME = 'xxmi-generated-lods.ini'
LOD_HEADER = '; XXMI generated ZZMI LODs for game version '
_INDEX_KEYS = ('match_first_index', 'match_index_count')
_SELECTOR_KEYS = ('hash', *_INDEX_KEYS)
_HASH = re.compile(r'[a-fA-F0-9]{8}')
_NAMESPACE = re.compile(r'[\w.-]+(?:\\[\w.-]+)*', re.ASCII)
_SECTION = re.compile(r'\[([^\]]+)\]')
_MAX_INI_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class Selector:
    hash: str
    first: int | None
    count: int | None

    def overlaps(self, other: 'Selector') -> bool:
        return self.hash == other.hash and all(
            a is None or b is None or a == b
            for a, b in ((self.first, other.first), (self.count, other.count))
        )


def _read(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Expected a regular file at {path.name}.')
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f'{path.name} exceeds the LOD mapping size limit.')
    return data


def _unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f'Duplicate key in ZZMI LOD mapping: {key}.')
        result[key] = value
    return result


def _source_path(root: Path, relative: str) -> Path:
    try:
        parts = safe_relative(relative).split('/')
        path = checked_path(root.joinpath(*parts))
    except SnapshotError as error:
        raise ValueError('ZZMI LOD source_ini must refer to an enabled INI in the mod.') from error
    if (path.suffix.lower() != '.ini' or path.name.lower() == LOD_SIDECAR_NAME or
            any(part.lower().startswith('disabled') for part in parts)):
        raise ValueError('ZZMI LOD source_ini must refer to an enabled INI in the mod.')
    return path


def _parse_ini(data: bytes):
    preamble = []
    sections = []
    body = preamble
    for line in data.decode('utf-8-sig').split('\n'):
        line = line.removesuffix('\r')
        stripped = line.strip(' \t')
        if stripped.startswith('['):
            section = _SECTION.match(stripped)
            if section is None:
                raise ValueError('Malformed section header in ZZMI LOD INI.')
            body = []
            sections.append((section[1].strip(), body))
        else:
            body.append(line)
    return preamble, sections


def _key_value(line: str) -> tuple[str, str]:
    if line.lstrip().startswith(';'):
        return '', ''
    key, _, value = line.partition('=')
    return key.strip().lower(), value.strip()


def _source_namespace(preamble: list[str]) -> str:
    entries = [_key_value(line) for line in preamble if line.strip() and not line.lstrip().startswith(';')]
    if len(entries) != 1 or entries[0][0] != 'namespace' or not _NAMESPACE.fullmatch(entries[0][1]):
        raise ValueError('ZZMI LOD source INI needs a single explicit namespace preamble.')
    return entries[0][1]


def _selector(values: dict) -> Selector:
    valid_hash = values.get('hash')
    if not isinstance(valid_hash, str) or not _HASH.fullmatch(valid_hash):
        raise ValueError('ZZMI LOD selectors require an eight-digit hexadecimal hash.')
    indices = [values.get(key) for key in _INDEX_KEYS]
    for key, number in zip(_INDEX_KEYS, indices):
        if key in values and (type(number) is not int or not 0 <= number <= 0xffffffff):
            raise ValueError(f'ZZMI LOD selectors require an unsigned integer for {key}.')
    return Selector(valid_hash.lower(), *indices)


def _source_selector(body: list[str]) -> Selector:
    selected = {}
    for line in body:
        key, value = _key_value(line)
        if key.startswith('match_') and key not in (*_INDEX_KEYS, 'match_priority'):
            raise ValueError(f'Unsupported ZZMI LOD source matcher: {key}.')
        if key in _SELECTOR_KEYS:
            if key in selected:
                raise ValueError(f'Duplicate {key} in ZZMI LOD source override.')
            if key in _INDEX_KEYS:
                if not re.fullmatch(r'[0-9]{1,10}', value):
                    raise ValueError(f'ZZMI LOD source uses a non-exact {key} matcher.')
                value = int(value)
            selected[key] = value
    return _selector(selected)


def _occupied_selectors(sections):
    for name, body in sections:
        if not name.lower().startswith('textureoverride'):
            continue
        values = {}
        for line in body:
            key, value = _key_value(line)
            values.setdefault(key, value)
        # The loader accepts leading hex and fuzzy draw matchers. A fuzzy or
        # unknown index predicate conservatively reserves all indices on that hash.
        digest = re.match(r'(?:0x)?([a-f0-9]{1,8})', values.get('hash', '').lower())
        if digest:
            indices = [values.get(key, '') for key in _INDEX_KEYS]
            yield Selector(digest[1].zfill(8), *(
                int(value) if re.fullmatch(r'[0-9]{1,10}', value) else None for value in indices
            ))


def _mapping(path: Path, game_version: str | None) -> dict:
    try:
        mapping = json.loads(_read(path, 256 * 1024).decode('utf-8-sig'), object_pairs_hook=_unique_object)
    except RecursionError as error:
        raise ValueError('ZZMI LOD mapping nests too deeply.') from error
    if (not isinstance(mapping, dict) or
            mapping.keys() != {'schema', 'game_version', 'source_ini', 'source_sha256', 'aliases'} or
            type(mapping['schema']) is not int or mapping['schema'] != 1):
        raise ValueError('Unsupported ZZMI LOD mapping format.')
    if (not game_version or not re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,5}){3}', game_version)
            or mapping['game_version'] != game_version):
        raise ValueError('ZZMI LOD mapping requires a matching installed game version.')
    if not isinstance(mapping['aliases'], list) or not 1 <= len(mapping['aliases']) <= 256:
        raise ValueError('ZZMI LOD mapping requires between 1 and 256 aliases.')
    return mapping


def _render_alias(alias: dict, source_overrides: dict, occupied: list[Selector], seen_names: set[str]) -> str:
    if not isinstance(alias, dict) or alias.keys() != {'lod', 'section', 'target'}:
        raise ValueError('Invalid entry in ZZMI LOD aliases.')
    lod = alias['lod']
    section = alias['section']
    target = alias['target']
    if (type(lod) is not int or not 1 <= lod <= 255 or not isinstance(section, str) or
            section.lower() not in source_overrides or not isinstance(target, dict) or
            not target.keys() <= set(_SELECTOR_KEYS)):
        raise ValueError('ZZMI LOD alias requires a distance, a unique source override, and an exact target.')
    body = source_overrides[section.lower()]
    original = _source_selector(body)
    selector = _selector(target)
    if ((original.first is not None and selector.first is None) or
            (original.count is not None and selector.count is None)):
        raise ValueError('ZZMI LOD alias cannot broaden the source index match.')
    if any(selector.overlaps(other) for other in occupied):
        raise ValueError(f'Conflicting ZZMI LOD target selector: {selector.hash}.')
    occupied.append(selector)
    suffix = f'{lod}_{selector.hash}_{selector.first}_{selector.count}'
    name = f'TextureOverrideXXMILod_{suffix}'
    if name.lower() in seen_names:
        raise ValueError(f'Conflicting ZZMI LOD section name: {name}.')
    selectors = [f'{key} = {target[key]}' for key in _SELECTOR_KEYS if key in target]
    commands = [line for line in body if _key_value(line)[0] not in _SELECTOR_KEYS]
    return '\n'.join([f'[{name}]', *selectors, *commands]).rstrip()


def render_archive_lods(mod_root: Path, game_version: str | None = None) -> tuple[Path, bytes] | None:
    """Build the validated sidecar without changing the mod files."""
    root = mod_root.resolve()
    mapping_path = root / LOD_MAP_NAME
    if not mapping_path.exists() and not mapping_path.is_symlink():
        return None
    mapping = _mapping(mapping_path, game_version)
    source_path = _source_path(root, mapping['source_ini'])
    source_data = _read(source_path, _MAX_INI_BYTES)
    if hashlib.sha256(source_data).hexdigest() != mapping['source_sha256']:
        raise ValueError('ZZMI LOD mapping does not match the source INI bytes.')
    preamble, source_sections = _parse_ini(source_data)
    namespace = _source_namespace(preamble)
    source_overrides = {}
    for name, body in source_sections:
        lower_name = name.lower()
        if lower_name.startswith('textureoverride'):
            if lower_name in source_overrides:
                raise ValueError(f'Duplicate ZZMI LOD source override: {name}.')
            source_overrides[lower_name] = body

    destination = source_path.with_name(LOD_SIDECAR_NAME)
    occupied = []
    names = set()
    for path in root.rglob('*'):
        if (path.suffix.lower() != '.ini' or path == destination or path.is_dir()
                or any(part.casefold().startswith('disabled') for part in path.relative_to(root).parts)):
            continue
        if path == source_path:
            sections = source_sections
        else:
            _, sections = _parse_ini(_read(path, _MAX_INI_BYTES))
        occupied.extend(_occupied_selectors(sections))
        names.update(name.lower() for name, _ in sections)

    data = bytearray(f'namespace = {namespace}\n{LOD_HEADER}{game_version}\n', 'utf-8')
    for alias in mapping['aliases']:
        data.extend(b'\n')
        data.extend(_render_alias(alias, source_overrides, occupied, names).encode('utf-8'))
        data.extend(b'\n')
        if len(data) > _MAX_INI_BYTES:
            raise ValueError('Generated ZZMI LOD sidecar exceeds the size limit.')
    return destination, bytes(data)


def prepare_archive_lods(mod_root: Path, game_version: str | None = None) -> Path | None:
    result = render_archive_lods(mod_root, game_version)
    if result is None:
        return None
    destination, data = result
    return write_archive_lods(destination, data)


def write_archive_lods(destination: Path, data: bytes) -> Path:
    if destination.exists() or destination.is_symlink():
        if _read(destination, _MAX_INI_BYTES) != data:
            raise ValueError('The ZZMI LOD sidecar path already contains different content.')
        return destination
    stream = destination.open('xb')
    try:
        with stream:
            stream.write(data)
    except OSError:
        destination.unlink(missing_ok=True)
        raise
    return destination
