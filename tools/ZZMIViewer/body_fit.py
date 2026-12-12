"""Resolve slider bindings by the pristine position stream, including variant and LOD suffixes."""
from dataclasses import dataclass, replace
from hashlib import sha256
import math
import os
from pathlib import Path
import re
import struct

from geometry import MAX_BUFFER_BYTES, MAX_TEXT_BYTES, asset_path, read_asset
from stock_profiles import value

REGIONS = ('shoulders', 'arms', 'bust', 'rib_cage', 'waist', 'hips', 'thighs', 'calves', 'glutes')
CONTROLS = {
    'regional': dict.fromkeys(REGIONS, 0.5),
    'stock_floor': dict.fromkeys(REGIONS, 0.5),
    'skeletal': dict.fromkeys(('upper_frame', 'chest', 'waist', 'hips', 'legs'), 0.0),
    'shapes': dict(bust=0.35, glutes=0.0, thighs=0.0),
}


def family(name, lines):
    if name.startswith(('customshaderafresize', 'customshadermffit')) and 'smoothregionalfit' in value(lines, 'cs').lower():
        return 'regional'
    if name.startswith('customshaderbsresize') and value(lines, 'cs').lower().endswith('roundedglutegrowth.hlsl'):
        return 'stock_floor'
    if name.startswith('customshaderresizeskin_remielle'):
        return 'skeletal'
    if name == 'customshadercomputeshapes' and value(lines, 'cs').lower().endswith('shapesgrouped.hlsl'):
        return 'shapes'


def controls(entries):
    kinds = {kind for _, ini in entries for name, lines in ini.items() if (kind := family(name, lines))}
    if len(kinds) == 1:
        return CONTROLS[kinds.pop()]
    return {}


def _local(root, parent, filename):
    # Normalize the INI's parent traversal lexically, then let read_asset
    # inspect *every* component for reparse points before it opens anything.
    raw = filename.strip('"').replace('\\', '/')
    if not raw or ':' in raw or raw.startswith('/'):
        raise ValueError('Invalid slider asset path.')
    return Path(os.path.normpath(parent / raw)).relative_to(root).as_posix()


@dataclass(frozen=True)
class Binding:
    kind: str
    shader: str
    groups: int
    inputs: tuple
    remap_hips: bool = False


def bindings(root, entries, *, aliases=True, versions=None):
    """One section can be referenced by several resource aliases."""
    output = {}
    for path, ini in entries:
        def asset(resource):
            return _local(root, path.parent, value(ini.get(resource, ()), 'filename'))

        active = {}
        for name, lines in ini.items():
            kind = family(name, lines)
            if not kind:
                continue
            shader = _local(root, path.parent, value(lines, 'cs'))
            groups = [int(m[1]) for line in lines
                      if (m := re.fullmatch(r'dispatch\s*=\s*(\d+)\s*,\s*1\s*,\s*1', line, re.I))]
            if len(groups) != (6 if kind == 'shapes' else 1):
                raise ValueError('Unexpected body shader dispatch layout.')

            def slot(n):
                return value(lines, 'cs-t' + str(n)).split()[-1].lower()

            if kind == 'shapes':
                for i, region in enumerate(('lower', 'upper')):
                    resource = 'resourceshunguan' + region + 'bodyposition'
                    fields = tuple((asset(resource + suffix), 40) for suffix in ('.b', '.boobs', '.butt', '.thighs'))
                    output[asset(resource).casefold()] = Binding(kind, shader, groups[i*3], fields)
                continue
            if kind == 'regional':
                resource = ('resource' + name.removeprefix('customshader') + 'input'
                            if name.startswith('customshaderafresize') else
                            'resourcemfneutral' + name.removeprefix('customshadermffit'))
                fields = ((asset(slot(52)), 16),)
            elif kind == 'stock_floor':
                # Prepared stock-floor draws use the standard pre-skin buffers.
                tag = name.removeprefix('customshaderbsresize')
                resource = 'resourcebsneutral' + tag
                fields = ((asset(slot(52)), 16), (asset('resourcebsweights' + tag), 64),
                          (asset('resourcebustfloorbsneutral' + tag), 40))
            else:
                resource = ('resourceremiellelegsposition' if 'remiellelegs_' in name else
                            'resourceremiellebodyposition_preskin')
                fields = tuple((asset(slot(n)), stride) for n, stride in ((52, 16), (53, 64), (54, 16)))
            if kind in ('regional', 'stock_floor'):
                command = 'commandlist' + name.removeprefix('customshader')
                source = value(ini.get(command, ()), 'cs-u5').casefold()
                # A generated position override can share its input with the
                # original typed vb0 resource instead of allocating a copy.
                if match := re.fullmatch(r'copy\s+(resource[\w.-]+)', source):
                    resource = match[1]
            filename = asset(resource)
            key = filename.casefold()
            # Only replay the known Remielle White expression, never evaluate INI text.
            remap = (kind == 'skeletal' and
                     ''.join(value(lines, 'w90').casefold().split()) == '$shape_3visual*(0.5-0.25*$shape_4visual)' and
                     value(lines, 'x91').casefold() == '$shape_4visual')
            item = Binding(kind, shader, groups[0], fields, remap)
            if output.setdefault(key, item) != item:
                raise ValueError('Ambiguous body shader bindings for ' + key)
            if (name == 'customshaderbsresizec3l0' and kind == 'stock_floor'
                    and 'commandlistevlayerunderbody' in ini):
                for prefix in ('fittopoff','fitbootsoff','fitbothoff','surfacebase',
                               'surfacetopoff','surfacebootsoff','surfacebothoff'):
                    pos = 'resource' + prefix + 'position'
                    weights = 'resource' + prefix + 'weights'
                    floor = 'resourcebustfloor' + prefix + 'position'
                    if not all(value(ini.get(k,()),'filename') for k in (pos,weights,floor)):
                        continue
                    selected = replace(item, inputs=(fields[0],(asset(weights),64),(asset(floor),40)))
                    alias = asset(pos).casefold()
                    if output.setdefault(alias, selected) != selected:
                        raise ValueError('Ambiguous outfit variant binding for ' + alias)
            if name.startswith('customshaderafresize'):
                active[filename] = item
        if aliases and active:
            # Only look up an omitted LOD within the same INI. The basename
            # alone is ambiguous across components and distance levels.
            digests = {}
            def digest(filename):
                if filename not in digests:
                    data = read_asset(root, filename, {'.buf'}, MAX_BUFFER_BYTES, versions)
                    digests[filename] = sha256(data).digest()
                return digests[filename]
            for name in ini:
                if not re.fullmatch(r'resourceafresize\d+input', name):
                    continue
                filename = asset(name)
                if filename.casefold() in output:
                    continue
                size = asset_path(root, filename).stat().st_size
                candidates = {item for file, item in active.items()
                              if asset_path(root, file).stat().st_size == size and digest(file) == digest(filename)}
                if len(candidates) == 1:
                    output[filename.casefold()] = candidates.pop()
    return output


def _steps(kind, levels, *, remap_hips=False):
    if kind == 'shapes':
        for i, amount in enumerate(levels, 1):
            params = bytearray(128 * 16)
            struct.pack_into('<f', params, 88 * 16, amount)
            yield bytes(params), {50: 0, 51: i}
        return
    if kind == 'stock_floor':
        slots = (5, None, None, 4, 3, 1, 1, 1, 1, None, 2, 2, None, 2, 2, 6, None, 6, None, 7, 7, 0, 0, 8)
        levels = [0 if i is None else levels[i] for i in slots]
    params = bytearray(128 * 16)
    struct.pack_into(f'<{len(levels)}f', params, 90 * 16, *levels)
    if kind == 'skeletal' and remap_hips:
        # Match the INI's float32 parameters at w90 and x91, including intermediate rounding.
        offset = 90 * 16 + 12
        hips, legs = struct.unpack_from('<2f', params, offset)
        scale, = struct.unpack('<f', struct.pack('<f', .5 - .25 * legs))
        struct.pack_into('<f', params, offset, hips * scale)
    yield bytes(params), ({52: 0} if kind == 'regional' else {52: 0, 53: 1, 54: 2})


def _validate(kind, buffers, count):
    if any(not data or len(data) % stride for data, stride in buffers.values()):
        raise ValueError('Misaligned body shader buffer.')
    data = buffers[0][0]
    if kind == 'shapes':
        if any(len(raw) != count * 40 for raw, _ in buffers.values()):
            raise ValueError('Shape target and position vertex counts differ.')
    elif kind == 'regional':
        if len(data) < 32:
            raise ValueError('Truncated body field.')
        scale, x, y, z, *origin, spacing = struct.unpack_from('<8f', data)
        if (not 0 < scale < 100 or not 0 < spacing < 100 or not all(map(math.isfinite, origin))
                or not all(n.is_integer() and 3 <= n <= 512 for n in (x, y, z))
                or 2 + x*y*z > len(data)//16):
            raise ValueError('Invalid regional body field grid.')
    else:
        bones, version, knots = struct.unpack_from('<3f', data)
        if (not bones.is_integer() or not 1 <= bones <= 4096 or not 5 <= version < 6 or not knots.is_integer()
                or not 2 <= knots <= 64 or 1 + knots + bones*knots*3 > len(data)//16
                or len(buffers[1][0]) != count * 64
                or len(buffers[2][0]) < (count * 40 if kind == 'stock_floor' else bones * 32)):
            raise ValueError('Incompatible body matrices, weights or reference geometry.')


class FitFrame:
    """Reuse one GPU result per shared position stream across indexed draws in this frame."""
    def __init__(self, root, entries, selected, versions, device):
        self.root, self.versions, self.device = root, versions, device
        self.levels = tuple(selected.get('body|' + key, default) for key, default in controls(entries).items())
        if not self.levels or any(type(x) not in (int, float) or not 0 <= x <= 1 for x in self.levels):
            raise ValueError('Body controls require normalized values from 0 to 1.')
        self.entries = entries
        self.bindings = bindings(root, entries, aliases=False)
        self.aliases = {p.casefold() for path, ini in entries for name, lines in ini.items()
                        if re.fullmatch(r'resourceafresize\d+input', name)
                        and (p := _local(root, path.parent, value(lines, 'filename')))}
        self.files = {(path.relative_to(root).as_posix(), name): _local(root, path.parent, value(lines, 'filename'))
                      for path, ini in entries for name, lines in ini.items() if name.startswith('resource')
                      and value(lines, 'stride') == '40' and value(lines, 'filename').lower().endswith('.buf')}
        self.cache, self.report = {}, {}
        self.remaining = 96 * 1024**2

    def apply(self, source, resources, mesh):
        import numpy as np
        filename = self.files.get((source, resources.get('position_resource', '').casefold()))
        if filename and filename.casefold() in self.aliases and filename.casefold() not in self.bindings:
            self.bindings = bindings(self.root, self.entries, versions=self.versions)
            self.aliases.clear()
        item = self.bindings.get(filename.casefold()) if filename else None
        if not item:
            return mesh
        if filename not in self.cache:
            shader = read_asset(self.root, item.shader, {'.hlsl'}, MAX_TEXT_BYTES, self.versions)
            fields = {i: (read_asset(self.root, path, {'.buf'}, MAX_BUFFER_BYTES, self.versions), stride)
                      for i, (path, stride) in enumerate(item.inputs)}
            _validate(item.kind, fields, len(mesh.positions))
            if mesh.normals is None or mesh.tangents is None:
                raise ValueError('A body shader requires interleaved position, normal and tangent data.')
            raw = (fields[0][0] if item.kind == 'shapes' else
                   np.column_stack((mesh.positions, mesh.normals, mesh.tangents)).astype('<f4', copy=False).tobytes())
            steps = _steps(item.kind, self.levels, remap_hips=item.remap_hips)
            result = self.device.run(item.kind, shader, raw, fields, steps, item.groups)
            rows = np.frombuffer(result, '<f4').reshape(-1, 10)
            if not np.isfinite(rows).all():
                raise ValueError('Body shader produced a nonfinite vertex.')
            streams = tuple(np.ascontiguousarray(x) for x in (rows[:, :3], rows[:, 3:6], rows[:, 6:10]))
            if self.remaining >= len(result):
                self.cache[filename] = streams
                self.remaining -= len(result)
            distances = np.linalg.norm(streams[0] - mesh.positions, axis=1)
            self.report[filename] = dict(shader=item.shader, vertices=len(rows),
                                         moved=int(np.count_nonzero(distances)), max_delta=float(distances.max()))
        else:
            streams = self.cache[filename]
        p, n, t = streams
        used = p[mesh.indices]
        return replace(mesh, positions=p, normals=n, tangents=t, minimum=used.min(0), maximum=used.max(0))
