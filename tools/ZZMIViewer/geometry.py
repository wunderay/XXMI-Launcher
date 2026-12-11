"""Read local 3DMigoto and ZZMI triangle meshes for offline inspection."""

from dataclasses import dataclass
import os
from pathlib import Path, PureWindowsPath
import re
import stat


MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_BUFFER_BYTES = 64 * 1024 * 1024
POSITION_FORMATS = {'R32G32B32_FLOAT': 12, 'R32G32B32A32_FLOAT': 16}
INDEX_FORMATS = {'R16_UINT': '<u2', 'R32_UINT': '<u4'}
UV_FORMATS = {'R32G32_FLOAT': ('<f4', 4), 'R16G16_FLOAT': ('<f2', 2)}
ASSET_EXTENSIONS = frozenset({'.fmt', '.ini', '.vb', '.ib', '.buf'})


def asset_path(root, source):
    if not isinstance(source, str) or not source or any(char in source for char in ':\0'):
        raise ValueError('Use a relative mesh filename inside the asset directory.')
    parts = source.replace('\\', '/').split('/')
    path = root
    for part in parts:
        if not part or part in {'.', '..'} or part.endswith((' ', '.')) or PureWindowsPath(part).is_reserved():
            raise ValueError('Use a relative mesh filename inside the asset directory.')
        path /= part
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('Linked files and folders are unavailable to the viewer.')
    return path


def _version(info):
    # On Windows, lstat and fstat can expose different ctime semantics.
    timestamp = getattr(info, 'st_birthtime_ns', info.st_ctime_ns)
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, timestamp)


def assets_current(root, versions):
    try:
        return all(_version(asset_path(root, name).lstat()) == version for name, version in versions.items())
    except (OSError, ValueError):
        return False


def read_asset(root, name, extensions, limit, versions=None):
    path = asset_path(root, name)
    info = path.lstat()
    if (path.suffix.lower() not in extensions or not stat.S_ISREG(info.st_mode) or
            info.st_nlink != 1 or not 0 < info.st_size <= limit):
        raise ValueError(f'{path.name} is not a supported regular asset file within the size limit.')
    flags = getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with open(path, 'rb', opener=lambda file, mode: os.open(file, mode | flags)) as stream:
        opened = os.fstat(stream.fileno())
        if _version(info) != _version(opened) or not stat.S_ISREG(opened.st_mode):
            raise ValueError('The asset changed while it was being opened.')
        contents = stream.read(info.st_size + 1)
        if len(contents) != info.st_size or _version(os.fstat(stream.fileno())) != _version(opened):
            raise ValueError('The asset changed while it was being read.')
    if versions is not None:
        versions[name] = _version(info)
    return contents


@dataclass(frozen=True)
class UVLayout:
    source: str
    stride: int
    offset: int
    format: str


@dataclass(frozen=True)
class Layout:
    positions: str
    indices: str
    stride: int
    offset: int
    position_format: str
    index_format: str
    uv: UVLayout | None = None
    normal_offset: int | None = None
    tangent_offset: int | None = None


@dataclass(frozen=True)
class Mesh:
    positions: object
    indices: object
    minimum: object
    maximum: object
    uv: object | None = None
    normals: object | None = None
    tangents: object | None = None
    up_axis: str = 'y'

    def describe(self):
        return {
            'vertices': len(self.positions), 'triangles': len(self.indices) // 3,
            'bounds': [self.minimum.tolist(), self.maximum.tolist()], 'has_texcoord0': self.uv is not None,
        }


def _format(value):
    return value.strip().upper().removeprefix('DXGI_FORMAT_')


def _text(root, source, extension, versions):
    return read_asset(root, source, {extension}, MAX_TEXT_BYTES, versions).decode('utf-8-sig')


def _fmt_layout(root, source, versions):
    header = {}
    elements = []
    fields = header
    for line in _text(root, source, '.fmt', versions).splitlines():
        key, delimiter, value = line.strip().partition(':')
        if re.fullmatch(r'element\[\d+\]', key, re.I) and delimiter:
            fields = {}
            elements.append(fields)
        elif delimiter:
            fields[key.casefold()] = value.strip()
    attributes = [item for item in elements if item.get('semanticindex', '0') == '0'
                  and item.get('inputslot', '0') == '0' and item.get('inputslotclass', 'per-vertex').lower() == 'per-vertex']
    position = [item for item in attributes if item.get('semanticname', '').upper() == 'POSITION']
    texcoord = [item for item in attributes if item.get('semanticname', '').upper() == 'TEXCOORD']
    if len(position) != 1 or header.get('topology', '').lower() not in {'trianglelist', 'triangle_list'}:
        raise ValueError('The FMT needs one per-vertex POSITION0 in input slot 0 and triangle-list geometry.')
    stem = Path(source.replace('\\', '/'))
    try:
        stride = int(header.get('stride', header.get('vb0 stride', '')))
        vertex_file = stem.with_suffix('.vb').as_posix()
        uv = None
        if len(texcoord) == 1 and _format(texcoord[0].get('format', '')) in UV_FORMATS:
            uv = UVLayout(vertex_file, stride, int(texcoord[0]['alignedbyteoffset']), _format(texcoord[0]['format']))
        def offset(semantic, formats):
            for item in attributes:
                if item.get('semanticname', '').upper() == semantic and _format(item.get('format', '')) in formats:
                    return int(item['alignedbyteoffset'])
            return None
        return Layout(vertex_file, stem.with_suffix('.ib').as_posix(), stride,
                      int(position[0]['alignedbyteoffset']), _format(position[0]['format']), _format(header['format']), uv,
                      offset('NORMAL', POSITION_FORMATS), offset('TANGENT', {'R32G32B32A32_FLOAT'}))
    except (KeyError, ValueError) as error:
        raise ValueError('The FMT needs explicit stride, position offset and vertex/index formats.') from error


def _ini_resources(root, source, versions=None, selected=None):
    sections = {}
    fields = None
    for line in _text(root, source, '.ini', versions).splitlines():
        line = line.split(';', 1)[0].strip()
        if line.startswith('[') and line.endswith(']'):
            name = line[1:-1].strip()
            fields = None
            if name.casefold().startswith('resource') and (selected is None or name.casefold() in selected):
                if name.casefold() in sections:
                    raise ValueError('The INI contains duplicate resource sections.')
                fields = {}
                sections[name.casefold()] = name, fields
        elif re.fullmatch(r'Resource[\w.\\-]+\]', line, re.I):
            # A malformed next section must not overwrite a valid preceding buffer.
            fields = None
        elif fields is not None:
            key, _, value = line.partition('=')
            key = key.strip().casefold()
            if key in {'filename', 'stride', 'format'}:
                entry = value.strip().strip('"')
                if key in fields and fields[key] != entry:
                    raise ValueError('An INI resource repeats a geometry field.')
                fields[key] = entry
    return sections


def inspect_geometry(root: Path, source: str, **resources) -> dict:
    if Path(source).suffix.lower() == '.ini' and not resources:
        positions, indices = [], []
        for name, fields in _ini_resources(root, source).values():
            filename = fields.get('filename', '')
            if Path(filename).suffix.lower() not in ASSET_EXTENSIONS:
                continue
            if _format(fields.get('format', '')) in INDEX_FORMATS:
                indices.append(name)
            elif fields.get('stride', '').isdecimal() and int(fields['stride']) >= 12:
                positions.append(name)
        return {'position_candidates': positions, 'index_candidates': indices}
    return probe_geometry(root, source, **resources)


def _ini_layout(root, source, position_resource, index_resource, uv_resource, uv_format, uv_offset, versions):
    if not isinstance(position_resource, str) or not isinstance(index_resource, str):
        raise ValueError('For an INI, specify one position resource and one index resource.')
    selected = {name.casefold() for name in (position_resource, index_resource, uv_resource) if isinstance(name, str)}
    sections = _ini_resources(root, source, versions, selected)
    directory = Path(source.replace('\\', '/')).parent.as_posix()
    prefix = '' if directory == '.' else directory + '/'
    def local(filename):
        filename = filename.replace(chr(92), '/')
        while filename.startswith('./'):
            filename = filename[2:]
        return prefix + filename
    try:
        position = sections[position_resource.casefold()][1]
        index = sections[index_resource.casefold()][1]
        uv = None
        if any(value is not None for value in (uv_resource, uv_format, uv_offset)):
            if not isinstance(uv_resource, str) or not isinstance(uv_format, str) or type(uv_offset) is not int:
                raise ValueError('Specify a local UV resource, DXGI format and byte offset.')
            fields = sections[uv_resource.casefold()][1]
            uv = UVLayout(local(fields['filename']), int(fields['stride']), uv_offset, _format(uv_format))
        # Local split position resources expose float32 XYZ at the start of each vertex.
        stride = int(position['stride'])
        has_frame = stride == 40 and position['filename'].lower().endswith('position.buf')
        return Layout(local(position['filename']), local(index['filename']), stride,
                      0, 'R32G32B32_FLOAT', _format(index['format']), uv,
                      12 if has_frame else None, 24 if has_frame else None)
    except (KeyError, ValueError) as error:
        raise ValueError('Select local INI resources with filenames, a position stride and a declared index format.') from error


def load_mesh(root: Path, source: str, *, position_resource=None, index_resource=None,
              uv_resource=None, uv_format=None, uv_offset=None, first_index=0, index_count=None,
              base_vertex=0, versions=None) -> Mesh:
    try:
        import numpy as np
    except ImportError as error:
        raise ValueError('Install the optional viewer requirements to inspect mesh buffers.') from error

    extension = Path(source).suffix.lower()
    if extension == '.fmt' and all(value is None for value in
                                   (position_resource, index_resource, uv_resource, uv_format, uv_offset)):
        layout = _fmt_layout(root, source, versions)
    elif extension == '.ini':
        layout = _ini_layout(root, source, position_resource, index_resource, uv_resource, uv_format, uv_offset, versions)
    else:
        raise ValueError('Select a triangle-list FMT or a local ZZMI INI resource pair.')
    position_size = POSITION_FORMATS.get(layout.position_format)
    if (position_size is None or layout.index_format not in INDEX_FORMATS or
            layout.stride > 4096 or layout.offset < 0 or layout.offset + position_size > layout.stride):
        raise ValueError('Unsupported position/index formats, stride or position offset.')
    vertex_data = read_asset(root, layout.positions, {'.vb', '.buf'}, MAX_BUFFER_BYTES, versions)
    index_data = read_asset(root, layout.indices, {'.ib', '.buf'}, MAX_BUFFER_BYTES, versions)
    width = np.dtype(INDEX_FORMATS[layout.index_format]).itemsize
    if len(vertex_data) % layout.stride or len(index_data) % (3 * width):
        raise ValueError('The buffer sizes do not contain whole vertices and triangle-list indices.')
    positions = np.ndarray((len(vertex_data) // layout.stride, 3), dtype='<f4',
                           buffer=vertex_data, offset=layout.offset, strides=(layout.stride, 4))
    indices = np.frombuffer(index_data, dtype=INDEX_FORMATS[layout.index_format])
    if (type(first_index) is not int or type(base_vertex) is not int or not -(2**31) <= base_vertex < 2**31
            or not 0 <= first_index < len(indices)):
        raise ValueError('Invalid DrawIndexed first index or base vertex.')
    count = len(indices) - first_index if index_count is None else index_count
    if type(count) is not int or count <= 0 or count % 3 or first_index + count > len(indices):
        raise ValueError('DrawIndexed count must select whole triangles inside the index buffer.')
    indices = indices[first_index:first_index + count]
    if base_vertex:
        if int(indices.min()) + base_vertex < 0 or int(indices.max()) + base_vertex >= len(positions):
            raise ValueError('The base vertex places an index outside the vertex buffer.')
        indices = (indices.astype('i8') + base_vertex).astype('<u4')
    if not np.isfinite(positions).all() or int(indices.max()) >= len(positions):
        raise ValueError('The mesh contains nonfinite positions or an index outside the vertex buffer.')

    minimum = np.full(3, np.inf, dtype='f4')
    maximum = np.full(3, -np.inf, dtype='f4')
    for axis in range(3):
        for start in range(0, len(indices), 262144):
            used = positions[:, axis][indices[start:start + 262144]]
            minimum[axis] = min(minimum[axis], used.min())
            maximum[axis] = max(maximum[axis], used.max())

    uv = None
    if layout.uv is not None:
        field = layout.uv
        format_info = UV_FORMATS.get(field.format)
        if format_info is None or field.offset < 0 or not 0 < field.stride <= 4096:
            raise ValueError('Unsupported TEXCOORD0 format, stride or byte offset.')
        dtype, width = format_info
        uv_data = vertex_data if field.source == layout.positions else read_asset(
            root, field.source, {'.vb', '.buf'}, MAX_BUFFER_BYTES, versions)
        if len(uv_data) != len(positions) * field.stride or field.offset + 2 * width > field.stride:
            raise ValueError('The TEXCOORD0 buffer does not match the vertex layout.')
        uv = np.ndarray((len(positions), 2), dtype=dtype, buffer=uv_data, offset=field.offset, strides=(field.stride, width))
        if not np.isfinite(uv).all():
            raise ValueError('The mesh contains nonfinite texture coordinates.')
        uv = np.ascontiguousarray(uv, dtype='f4')
    def frame_vector(offset, channels):
        if offset is None:
            return None
        if not 0 <= offset <= layout.stride - channels * 4:
            raise ValueError('Invalid vertex normal or tangent offset.')
        values = np.ndarray((len(positions), channels), '<f4', vertex_data, offset, (layout.stride, 4))
        if not np.isfinite(values).all():
            raise ValueError('The vertex frame contains nonfinite values.')
        return np.ascontiguousarray(values)
    return Mesh(np.ascontiguousarray(positions, dtype='f4'), indices, minimum, maximum, uv,
                frame_vector(layout.normal_offset, 3), frame_vector(layout.tangent_offset, 4),
                'z' if extension == '.ini' else 'y')


def probe_geometry(root: Path, source: str, **resources) -> dict:
    """Validate geometry buffers and return counts and indexed bounds, without opening OpenGL."""
    return load_mesh(root, source, **resources).describe()
