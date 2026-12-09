"""Create per-distance ZZMI overrides from an authored draw mapping."""

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from core.mod_state_snapshot import SnapshotError, checked_path, safe_relative


LOD_MAP_NAME = 'xxmi-zzmi-lod.json'
LOD_SIDECAR_NAME = 'xxmi-generated-lods.ini'
LOD_HEADER = '; XXMI generated ZZMI LODs for game version '
_INDEX_KEYS = ('match_first_index', 'match_index_count')
_SELECTOR_KEYS = ('hash', *_INDEX_KEYS)
_HASH = re.compile(r'[a-fA-F0-9]{8}')
_SHA256 = re.compile(r'[a-f0-9]{64}')
_NAMESPACE = re.compile(r'[\w.-]+(?:\\[\w.-]+)*', re.ASCII)
_SECTION = re.compile(r'\[([^\]]+)\]')
_LOD_SECTION = re.compile(r'TextureOverrideXXMILod_([0-9]+)_', re.IGNORECASE)
_GAME_VERSION = re.compile(r'[0-9]{1,5}(?:\.[0-9]{1,5}){3}')
_LOCAL_SECTION = re.compile(r'(?:commandlist|resource)[\w. -]+', re.IGNORECASE | re.ASCII)
_MAX_MAP_BYTES = 256 * 1024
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


@dataclass(frozen=True)
class LODBreakageProof:
    """A failed draw match verified by the caller against the running game."""

    game_version: str
    sidecar_sha256: str
    mapping_sha256: str
    failed_selector: Selector


@dataclass(frozen=True)
class LODHealth:
    status: str
    reason: str
    generated_version: str | None
    sidecar_sha256: str
    mapping_sha256: str | None
    replacement: tuple[Path, bytes] | None = None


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
            raise ValueError(f'Duplicate key in ZZMI LOD JSON: {key}.')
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


def _parse_json(data: bytes) -> dict:
    try:
        return json.loads(data.decode('utf-8-sig'), object_pairs_hook=_unique_object)
    except RecursionError as error:
        raise ValueError('ZZMI LOD JSON nests too deeply.') from error


def _parse_mapping(data: bytes) -> dict:
    mapping = _parse_json(data)
    if (not isinstance(mapping, dict) or
            mapping.keys() != {'schema', 'game_version', 'source_ini', 'source_sha256', 'aliases'} or
            type(mapping['schema']) is not int or mapping['schema'] != 1):
        raise ValueError('Unsupported ZZMI LOD mapping format.')
    if not isinstance(mapping['game_version'], str) or not _GAME_VERSION.fullmatch(mapping['game_version']):
        raise ValueError('ZZMI LOD mapping requires a four-part game version.')
    if not isinstance(mapping['aliases'], list) or not 1 <= len(mapping['aliases']) <= 256:
        raise ValueError('ZZMI LOD mapping requires between 1 and 256 aliases.')
    return mapping


def read_lod_breakage_proof(path: Path) -> LODBreakageProof | None:
    """Read reviewed draw evidence from the launcher's local repair directory."""
    path = checked_path(path)
    if not path.exists():
        return None
    proof = _parse_json(_read(path, 4096))
    proof_keys = {'schema', 'game_version', 'sidecar_sha256', 'mapping_sha256', 'failed_selector'}
    if (not isinstance(proof, dict) or proof.keys() != proof_keys or
            type(proof['schema']) is not int or proof['schema'] != 1):
        raise ValueError('Unsupported ZZMI LOD breakage proof format.')
    version = proof['game_version']
    hashes = (proof['sidecar_sha256'], proof['mapping_sha256'])
    selector = proof['failed_selector']
    if (not isinstance(version, str) or not _GAME_VERSION.fullmatch(version) or
            not all(isinstance(digest, str) and _SHA256.fullmatch(digest) for digest in hashes) or
            not isinstance(selector, dict) or not selector.keys() <= set(_SELECTOR_KEYS)):
        raise ValueError('Invalid version, digest, or selector in ZZMI LOD breakage proof.')
    return LODBreakageProof(version, *hashes, _selector(selector))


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


def _render_lods(root: Path, mapping: dict, game_version: str) -> tuple[Path, bytes]:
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


def render_archive_lods(mod_root: Path, game_version: str | None = None) -> tuple[Path, bytes] | None:
    """Build the validated sidecar without changing the mod files."""
    root = mod_root.resolve()
    mapping_path = root / LOD_MAP_NAME
    if not mapping_path.exists() and not mapping_path.is_symlink():
        return None
    mapping = _parse_mapping(_read(mapping_path, _MAX_MAP_BYTES))
    if mapping['game_version'] != game_version:
        raise ValueError('ZZMI LOD mapping requires a matching installed game version.')
    return _render_lods(root, mapping, game_version)


def _missing_local_resources(source_path: Path, source_sections, generated_sections) -> list[str]:
    local_sections = {name.lower(): body for name, body in source_sections}
    pending = [line for _, body in generated_sections for line in body]
    visited = set()
    missing = set()
    while pending:
        key, value = _key_value(pending.pop())
        reference = re.sub(r'^(?:ref|copy)\s+', '', value, flags=re.IGNORECASE).lower()
        if reference in visited or not _LOCAL_SECTION.fullmatch(reference):
            continue
        body = local_sections.get(reference)
        if body is None:
            continue
        visited.add(reference)
        if reference.startswith('commandlist') and key in ('run', 'pre run', 'post run'):
            pending.extend(body)
        elif reference.startswith('resource'):
            for line in body:
                key, value = _key_value(line)
                if key == 'filename':
                    try:
                        relative = safe_relative(value.replace('\\', '/'))
                        path = checked_path(source_path.parent / relative)
                    except SnapshotError:
                        continue
                    if not path.is_file():
                        missing.add(relative)
    return sorted(missing)


def _generated_levels(sections, selector=None) -> set[str]:
    return {
        match[1] for name, body in sections if (match := _LOD_SECTION.match(name)) and
        (selector is None or selector in _occupied_selectors([(name, body)]))
    }


def inspect_archive_lods(
    mod_root: Path, game_version: str | None, sidecar: Path, proof: LODBreakageProof | None = None,
) -> LODHealth:
    """Assess the installed sidecar, preserving its bytes even when evidence is incomplete."""
    root = mod_root.resolve()
    sidecar = checked_path(sidecar)
    if sidecar.name != LOD_SIDECAR_NAME or not sidecar.is_relative_to(root):
        raise ValueError('The managed ZZMI LOD sidecar must be inside the mod.')
    data = _read(sidecar, _MAX_INI_BYTES)
    sidecar_digest = hashlib.sha256(data).hexdigest()
    generated_version = None
    mapping_digest = None

    def health(status, reason, replacement=None):
        return LODHealth(status, reason, generated_version, sidecar_digest, mapping_digest, replacement)

    try:
        installed_preamble, installed_sections = _parse_ini(data)
        generated_version = next((
            line.removeprefix(LOD_HEADER) for line in installed_preamble
            if line.startswith(LOD_HEADER) and _GAME_VERSION.fullmatch(line.removeprefix(LOD_HEADER))
        ), None)
        installed_namespace = _source_namespace(installed_preamble)
        mapping_data = _read(root / LOD_MAP_NAME, _MAX_MAP_BYTES)
        mapping_digest = hashlib.sha256(mapping_data).hexdigest()
        mapping = _parse_mapping(mapping_data)
        source_path = _source_path(root, mapping['source_ini'])
        _, source_sections = _parse_ini(_read(source_path, _MAX_INI_BYTES))
        missing = _missing_local_resources(source_path, source_sections, installed_sections)
    except ValueError as error:
        return health('repair-required', str(error))

    failed_levels = set()
    if proof is not None and proof.game_version == game_version and proof.sidecar_sha256 == sidecar_digest:
        failed_levels = _generated_levels(installed_sections, proof.failed_selector)
    if game_version is not None and mapping['game_version'] == game_version:
        try:
            candidate = _render_lods(root, mapping, game_version)
        except ValueError as error:
            return health('repair-required', str(error))
        updated_preamble, updated_sections = _parse_ini(candidate[1])
        if failed_levels:
            if (generated_version is not None and generated_version != game_version and
                    proof.mapping_sha256 == mapping_digest and candidate[0] == sidecar and
                    failed_levels <= _generated_levels(updated_sections) and
                    not any(proof.failed_selector.overlaps(selector) for selector in _occupied_selectors(updated_sections)) and
                    not _missing_local_resources(source_path, source_sections, updated_sections)):
                return health('repair-required', 'Observed draw failure has a validated replacement mapping.', candidate)
            return health('repair-required', 'Observed draw failure requires a corrected mapping for this version.')
        if missing:
            return health('repair-required', f'Missing mod resource files: {", ".join(missing[:10])}')
        if candidate == (sidecar, data):
            return health('healthy', 'Installed sidecar matches the current mapping and local resource check.')
        if (installed_namespace == _source_namespace(updated_preamble) and
                installed_sections == updated_sections):
            return health('healthy', 'The current mapping keeps the existing draw overrides and commands.')
    if missing:
        return health('repair-required', f'Missing mod resource files: {", ".join(missing[:10])}')
    if failed_levels:
        return health('repair-required', 'Observed draw failure requires a corrected mapping for this version.')
    return health('needs-verification', 'Verify the existing overrides against current in-game draws before rebuilding.')


def write_lod_repair_request(
    request_dir: Path, *, mod_name: str, game_version: str | None, health: LODHealth, existing_only: bool = False,
) -> Path:
    """Record one local repair request per unique observed health input."""
    if health.status == 'healthy':
        raise ValueError('A healthy ZZMI LOD sidecar does not need a repair request.')
    payload = {
        'schema': 1,
        'mod': mod_name,
        'game_version': game_version,
        'generated_version': health.generated_version,
        'sidecar_sha256': health.sidecar_sha256,
        'mapping_sha256': health.mapping_sha256,
        'status': health.status,
        'reason': health.reason,
    }
    data = (json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + '\n').encode('utf-8')
    directory = checked_path(request_dir)
    identity = json.dumps([mod_name.casefold(), game_version, health.sidecar_sha256]).encode('utf-8')
    destination = checked_path(directory / f'zzmi-lod-{hashlib.sha256(identity).hexdigest()}.json')
    if existing_only and not destination.is_file():
        return destination
    directory.mkdir(parents=True, exist_ok=True)
    if destination.exists() and _read(destination, _MAX_MAP_BYTES) == data:
        return destination
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(data)
        pending.replace(destination)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    return destination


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
