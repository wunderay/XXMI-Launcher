"""Copy complete outfit graphs and gate only their in-game entry points."""

import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath


_NAMESPACE = re.compile(r'[\w. -]+(?:\\[\w. -]+)*', re.ASCII)
_HEADING = re.compile(r'\[([^\]]+)\]')
_QUALIFIER = r'(?<![\w\\])(?P<kind>\$|resource|pool|commandlist|customshader|preset|textureoverride|shaderoverride)\\'
_ORIGINAL_PATH = re.compile(_QUALIFIER + r'mods\\', re.IGNORECASE)
_DRAW_MATCH = {
    'match_first_vertex', 'match_first_index', 'match_first_instance',
    'match_vertex_count', 'match_index_count', 'match_instance_count', 'match_priority',
}
_TEXTURE_STATIC = {
    'format', 'width', 'height', 'width_multiply', 'height_multiply', 'iteration',
    'filter_index', 'expand_region_copy', 'deny_cpu_read',
}
_RESIZE = {'override_byte_stride', 'override_vertex_count', 'uav_byte_stride'}
_SHADER_STATIC = {'model', 'depth_filter', 'filter_index', 'disable_scissor'}
_SHADER_FILE = {'vs', 'hs', 'ds', 'gs', 'ps', 'cs'}
_MAX_INI = 8 * 1024**2


@dataclass
class Document:
    path: Path
    namespace: str | None
    preamble: list[str]
    sections: list[tuple[str, list[str]]]


def _path_type(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f'Outfit contains a link or reparse point: {path}')
    return stat.S_IFMT(info.st_mode)


def _walk(source):
    for parent, folders, files in source.walk(on_error=_raise):
        for name in folders:
            if _path_type(path := parent / name) != stat.S_IFDIR:
                raise ValueError(f'Outfit contains a non-regular path: {path}')
        folders.sort()
        for name in files:
            if _path_type(path := parent / name) != stat.S_IFREG:
                raise ValueError(f'Outfit contains a non-regular path: {path}')
            yield path


def _raise(error):
    raise error


def _pair(line):
    if line.lstrip().startswith(';'):
        return '', ''
    key, _, value = line.strip().partition('=')
    return key.strip().lower(), value.strip()


def _read_ini(path):
    with path.open('rb') as stream:
        data = stream.read(_MAX_INI + 1)
    if len(data) > _MAX_INI:
        raise ValueError(f'Outfit INI exceeds the size limit: {path}')
    text = data.decode('utf-8-sig')
    if '\0' in text:
        raise ValueError(f'Expected a UTF-8 outfit INI: {path}')
    sections = []
    namespace = None
    preamble = []
    body = preamble
    for line in text.splitlines():
        if line.lstrip().startswith('['):
            heading = _HEADING.match(line.lstrip())
            if heading is None:
                raise ValueError(f'Malformed INI section: {path}')
            body = []
            sections.append((heading[1].strip(), body))
            continue
        if not sections:
            key, value = _pair(line)
            if key == 'namespace':
                if namespace is not None or (value and not _NAMESPACE.fullmatch(value)):
                    raise ValueError(f'Invalid outfit namespace: {path}')
                namespace = value
            elif key not in ('', 'condition'):
                raise ValueError(f'Unsupported INI preamble field {key!r}: {path}')
        body.append(line)
    return Document(path, namespace, preamble, sections)


def _alias_pattern(namespaces):
    names = '|'.join(re.escape(name) for name in sorted(filter(bool, namespaces), key=len, reverse=True))
    return re.compile(_QUALIFIER + rf'(?P<namespace>{names})\\', re.IGNORECASE) if names else None


def _rewrite(line, aliases, prefix):
    if _ORIGINAL_PATH.search(line) and not line.lstrip().startswith(';'):
        raise ValueError('Hard-coded Mods namespace references must use a named namespace before packaging')
    if aliases is None or line.lstrip().startswith(';'):
        return line
    return aliases.sub(lambda item: f'{item["kind"]}\\{prefix}\\{item["namespace"]}\\', line)


def _check_asset(path, value, source, files):
    if not value or value.lower() == 'null':
        return
    relative = PureWindowsPath(value)
    resolved = path.parent.joinpath(*relative.parts).resolve()
    if relative.anchor or not resolved.is_relative_to(source) or resolved not in files:
        raise ValueError(f'Asset reference is missing or outside the outfit: {path.name}: {value}')


def _gate(body, condition):
    return [f'if {condition}', *body, 'endif'] if any(_pair(line)[0] for line in body) else body


def _guard_key(body, condition):
    original = [entry[1] for line in body if (entry := _pair(line))[0] == 'condition']
    if len(original) > 1 or original == ['']:
        raise ValueError('Outfit Key condition must be defined at most once')
    expression = f'{condition} && ({original[0]})' if original else condition
    return [f'condition = {expression}', *(line for line in body if _pair(line)[0] != 'condition')]


def _guard_override(name, body, condition, allow_resize):
    shader = name.startswith('shaderoverride')
    allowed = {'hash', 'allow_duplicate_hash'} if shader else {'hash', *_DRAW_MATCH}
    forbidden = _SHADER_STATIC if shader else _TEXTURE_STATIC
    implicit_resize = not shader and 'vertexlimitraise' in name
    settings, commands = {}, []
    for line in body:
        key, value = _pair(line)
        if key in forbidden or (not shader and key.startswith('match_') and key not in _DRAW_MATCH):
            raise ValueError(f'{key} is a static option that cannot switch with the outfit')
        if key in allowed or (not shader and key in _RESIZE):
            if key in settings:
                raise ValueError(f'Duplicate override setting {key}')
            settings[key] = value
        else:
            commands.append(line)
    if (implicit_resize or settings.keys() & _RESIZE) and not allow_resize:
        raise ValueError('VertexLimitRaise needs the allow_buffer_resize profile option')
    digest = settings.get('hash', '')
    width = 16 if shader else 8
    if not re.fullmatch(r'(?:0x)?[a-fA-F0-9]{1,16}', digest, re.IGNORECASE):
        raise ValueError('An outfit override needs an exact hexadecimal hash')
    value = int(digest, 16)
    if value >= 1 << (4 * width):
        raise ValueError(f'Outfit override hash exceeds {width} hexadecimal digits')
    settings['hash'] = f'{value:0{width}x}'
    if shader:
        if settings.get('allow_duplicate_hash', '').lower() not in ('overrule', '2'):
            settings['allow_duplicate_hash'] = 'true'
    else:
        settings.setdefault('match_priority', '0')
    return [*(f'{key} = {value}' for key, value in settings.items()), *_gate(commands, condition)], (shader, value)


def _guard_shader_regex(kind, body, condition):
    settings, commands = [], []
    if '.' in kind:
        raise ValueError('ShaderRegex patches cannot switch with the outfit')
    for line in body:
        key, _ = _pair(line)
        if key in ('filter_index', 'temps', 'model'):
            raise ValueError(f'ShaderRegex {key} cannot switch with the outfit')
        (settings if key == 'shader_model' else commands).append(line)
    return [*settings, *_gate(commands, condition)]


def _transform(document, source, files, prefix, aliases, condition, allow_resize):
    lines = []
    selectors = set()
    for line in document.preamble:
        if _pair(line)[0] == 'namespace':
            suffix = f'\\{document.namespace}' if document.namespace else ''
            lines.append(f'namespace = {prefix}{suffix}')
        else:
            lines.append(_rewrite(line, aliases, prefix))

    for name, raw in document.sections:
        kind = name.lower()
        body = []
        for line in raw:
            key, value = _pair(line)
            if (kind.startswith('resource') and key == 'filename') or (
                    kind.startswith('customshader') and key in _SHADER_FILE):
                _check_asset(document.path, value, source, files)
                body.append(line)
            else:
                body.append(_rewrite(line, aliases, prefix))

        if kind == 'present':
            body = _gate(body, condition)
        elif kind == 'constants':
            for line in body:
                key, _ = _pair(line)
                if key and not re.match(r'(?:global\s|(?:(?:pre|post)\s+)?\$[a-z_]\w*(?:\[[^\]]+\])?$)', key):
                    raise ValueError('Outfit Constants can declare and initialize private variables only')
        elif kind.startswith('key'):
            body = _guard_key(body, condition)
        elif kind.startswith(('textureoverride', 'shaderoverride')):
            body, selector = _guard_override(kind, body, condition, allow_resize)
            selectors.add(selector)
        elif kind.startswith('shaderregex'):
            body = _guard_shader_regex(kind, body, condition)
        elif not kind.startswith(('resource', 'commandlist', 'customshader', 'pool')):
            raise ValueError(f'Unsupported outfit section [{name}]')
        lines.extend((f'[{name}]', *body))
    return '\n'.join(lines) + '\n', selectors


def stage_outfit(source, destination, prefix, condition, allow_resize):
    """Compile independently authored overrides while keeping the asset tree intact."""
    if _path_type(source) != stat.S_IFDIR:
        raise ValueError(f'Expected an outfit folder: {source}')
    source = source.resolve()
    files = set(_walk(source))
    documents = {}
    for path in sorted(files):
        relative = path.relative_to(source)
        if path.suffix.lower() == '.ini' and not any(part.lower().startswith('disabled') for part in relative.parts):
            if path.suffix != '.ini':
                raise ValueError(f'Enabled outfit INI must use the .ini extension: {path}')
            documents[path] = _read_ini(path)

    namespaces = {document.namespace for document in documents.values() if document.namespace}
    if any(namespace.lower() in ('zzmi', 'zzmiv1', 'slotfix', 'xxmicuratedskins') for namespace in namespaces):
        raise ValueError(f'Outfit cannot redefine a shared ZZMI namespace: {source}')
    aliases = _alias_pattern(namespaces)
    selectors = set()
    for path in sorted(files):
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        document = documents.get(path)
        if document is None:
            shutil.copyfile(path, target)
            continue
        try:
            text, overridden = _transform(document, source, files, prefix, aliases, condition, allow_resize)
        except ValueError as error:
            raise ValueError(f'{path}: {error}') from error
        selectors.update(overridden)
        target.write_text(text, encoding='utf-8')
    if not selectors:
        raise ValueError(f'No enabled hash overrides found in {source}')
    return selectors
