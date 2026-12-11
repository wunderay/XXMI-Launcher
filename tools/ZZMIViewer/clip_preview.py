"""Sample dense, authored Unity TRS curves and skin an exported local mesh offline."""
import argparse
import json
from pathlib import Path
import re
from zlib import crc32

import numpy as np

from geometry import Mesh, read_asset
from render import Renderer
from texture import load_texture


def dense_curves(text):
    """Read the exact-frame subset emitted by the reader's AnimationClip converter."""
    def scalar(field):
        match = re.search(r'(?m)^ +m_' + field + r': +([^\r\n]+)', text)
        if not match:
            raise ValueError('Missing clip property ' + field)
        return match[1].strip()

    fps = float(scalar('SampleRate'))
    duration = float(scalar('StopTime'))
    if not 0 < fps <= 240 or not 0 < duration <= 120 or float(scalar('StartTime')) != 0:
        raise ValueError('Expected a bounded clip starting at zero.')
    count = round(duration * fps)
    if count < 1 or abs(count - duration * fps) > 1e-3:
        raise ValueError('Expected an integral number of authored samples.')
    tracks = {}
    for kind, channels in [('Rotation', 'xyzw'), ('Position', 'xyz'), ('Scale', 'xyz')]:
        marker = f'\n  m_{kind}Curves:\n'
        if marker not in text:
            raise ValueError('Missing dense ' + kind + ' curves.')
        section = text.split(marker, 1)[1].split('\n  m_', 1)[0]
        values = {}
        for curve in ('\n' + section).split('\n  - curve:\n'):
            if not curve.strip():
                continue
            match = re.search(r'(?m)^    path: path_(\d+)$', curve)
            if not match or int(match[1]) in values:
                raise ValueError('Expected a unique hashed transform path per curve.')
            keys = re.findall(r'(?m)^        time: (\S+)\n        value: \{([^}]+)\}', curve)
            if len(keys) < count:
                raise ValueError('Sparse or missing transform keys cannot be sampled exactly.')
            frames = []
            for index, (time, vector) in enumerate(keys[:count]):
                if not np.isfinite(float(time)) or abs(float(time) * fps - index) > 1e-3:
                    raise ValueError('Curve times do not match the source sample rate.')
                fields = dict(pair.split(': ') for pair in vector.split(', '))
                frames.append([float(fields[c]) for c in channels])
            values[int(match[1])] = np.asarray(frames)
        tracks[kind] = values
    if not tracks['Rotation'] or any(field.keys() != tracks['Rotation'].keys() for field in tracks.values()):
        raise ValueError('Incomplete transform tracks.')
    return scalar('Name'), fps, count, tracks


def trs(q, t, scale):
    length = np.linalg.norm(q)
    if not np.isfinite(length) or length < 1e-7 or not np.isfinite([t, scale]).all():
        raise ValueError('Invalid authored transform.')
    x, y, z, w = q / length
    matrix = np.eye(4)
    matrix[:3, :3] = np.array([
        [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
        [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
        [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)],
    ]) * scale
    matrix[:3, 3] = t
    return matrix


def rig_paths(nodes):
    rig = {node['m_Components'][0]['m_PathID']: node for node in nodes}
    if len(rig) != len(nodes) or 0 in rig:
        raise ValueError('Duplicate or null transform ID.')
    paths = {}
    parents = {}
    while len(paths) < len(rig):
        before = len(paths)
        for key, node in rig.items():
            parent = node['m_Transform']['m_Father']['m_PathID']
            if key in paths or parent and parent not in paths:
                continue
            parents[key] = parent
            paths[key] = '/'.join(filter(None, (paths[parent], node['m_Name']))) if parent else ''
        if len(paths) == before:
            raise ValueError('Incomplete or cyclic transform hierarchy.')
    hashes = {key: crc32(path.encode('utf-8')) for key, path in paths.items()}
    if len(set(hashes.values())) != len(paths):
        raise ValueError('Ambiguous hierarchy path hashes.')
    return hashes, parents


def framing_vertices(used, indices, weights, bone_names, exclude):
    """Keep mixed influences. Camera selection never changes the draw index buffers."""
    if (not isinstance(exclude, list) or any(not isinstance(name, str) or not name for name in exclude)
            or len(set(exclude)) != len(exclude)):
        raise ValueError('Expected a list of unique framing bone names.')
    if not exclude:
        return used
    # The palette IDs have already been checked against the rig and mesh path hashes.
    excluded = np.zeros(len(bone_names), dtype=bool)
    for name in exclude:
        if bone_names.count(name) != 1:
            raise ValueError(f'Unknown or ambiguous framing bone: {name}')
        excluded[bone_names.index(name)] = True
    keep = ((weights[used] > 0) & ~excluded[indices[used]]).any(axis=1)
    if not keep.any():
        raise ValueError('Camera framing cannot exclude every visible vertex.')
    return used[keep]


class ClipPreview:
    def __init__(self, manifest, renderer=None):
        manifest = Path(manifest)
        self.root = manifest.parent
        self.renderer = renderer
        self.materials = None
        self.versions = {}

        def read(name, suffix='.json', limit=8 << 20):
            return read_asset(self.root, name, {suffix}, limit, self.versions)

        spec = json.loads(read(manifest.name, limit=65536))
        raw = json.loads(read(spec['mesh']))
        nodes = json.loads(read(spec['rig']))
        text = read(spec['clip'], '.anim', 32 << 20).decode('utf-8-sig').replace('\r\n','\n')
        self.name, self.fps, self.frame_count, self.tracks = dense_curves(text)
        hashes, parents = rig_paths(nodes)
        matches = [node['m_SkinnedMeshRenderer'] for node in nodes if node.get('m_SkinnedMeshRenderer')
                   and node['m_SkinnedMeshRenderer']['m_Mesh']['Name'] == raw['m_Name']]
        if len(matches) != 1:
            raise ValueError('The rig must have one matching skinned renderer.')
        smr = matches[0]
        self.maps = spec['materials']
        if [m['name'] for m in self.maps] != [m['Name'] for m in smr['m_Materials']]:
            raise ValueError('Material order does not match the source renderer.')
        self.bones = [r['m_PathID'] for r in smr['m_Bones']]
        if [hashes.get(key) for key in self.bones] != raw['m_BoneNameHashes']:
            raise ValueError('The bone palette does not match this rig.')
        required = set()
        for key in self.bones:
            while parents[key]:
                required.add(key)
                key = parents[key]
        self.order = [(k, parents[k], hashes[k]) for k in hashes if k in required]
        paths = self.tracks['Rotation'].keys()
        if any(h not in paths for _, _, h in self.order):
            raise ValueError('A skinned bone or ancestor has no authored transform.')
        # The JSON matrix's first subscript is the column, including translation in M30..32.
        self.bind = np.asarray([[[m[f'M{col}{row}'] for col in range(4)] for row in range(4)]
                                for m in raw['m_BindPose']])
        self.weights = np.asarray([item['weight'] for item in raw['m_Skin']])
        self.indices = np.asarray([item['boneIndex'] for item in raw['m_Skin']])
        n = raw['m_VertexCount']
        if (self.bind.shape != (len(self.bones), 4, 4) or self.weights.shape != (n, 4)
                or self.indices.shape != (n, 4) or not 0 < n <= 100000
                or self.indices.dtype.kind not in 'iu' or self.indices.min() < 0 or self.indices.max() >= len(self.bones)
                or (self.weights < 0).any() or not np.allclose(self.weights.sum(axis=1), 1., atol=1e-4)):
            raise ValueError('Invalid bind matrices or skin weights.')
        self.positions = np.asarray(raw['m_Vertices']).reshape(n, 3)
        self.normals = np.asarray(raw['m_Normals']).reshape(n, 3)
        self.tangents = np.asarray(raw['m_Tangents']).reshape(n, 4)
        self.uv = np.asarray(raw['m_UV0'], dtype='f4').reshape(n, 2)
        self.groups = []
        offset = 0
        for submesh in raw['m_SubMeshes']:
            count = submesh['indexCount']
            group = np.asarray(raw['m_Indices'][offset:offset+count], dtype='i8')
            if (submesh['topology'] != 'Triangles' or submesh['baseVertex'] != 0 or count % 3
                    or len(group) != count or count < 3 or group.min() < 0 or group.max() >= n):
                raise ValueError('Invalid submesh triangle range.')
            self.groups.append(group.astype('u4'))
            offset += count
        if offset != len(raw['m_Indices']) or len(self.groups) != len(self.maps):
            raise ValueError('Unmatched submeshes or materials.')
        visible = spec.get('preview_groups', list(range(len(self.groups))))
        if (not visible or any(type(i) is not int or not 0 <= i < len(self.groups) for i in visible)
                or len(set(visible)) != len(visible)):
            raise ValueError('Invalid preview submesh selection.')
        self.visible = visible
        self.bounds = None
        self.sampled_poses = None
        self.anchor = None
        if spec.get('follow_path'):
            self.anchor = crc32(spec['follow_path'].encode('utf-8'))
            roots = {h for _, parent, h in self.order if parent not in required}
            if self.anchor not in roots:
                raise ValueError('The camera anchor must be a skinned root path.')
        if self.frame_count * n > 10000000:
            raise ValueError('Clip exceeds the offline camera sampling budget.')
        # Independently reconstruct the exported rest pose. This catches the
        # wrong bind matrix convention, palette order, or an incompatible rig.
        rig = {node['m_Components'][0]['m_PathID']: node for node in nodes}
        used = np.unique(np.concatenate([self.groups[i] for i in visible]))
        exclude = spec.get('framing_exclude_bones', [])
        self.framed = framing_vertices(used, self.indices, self.weights,
                                       [rig[key]['m_Name'] for key in self.bones], exclude)
        rest = {}
        for key, parent, _ in self.order:
            transform = rig[key]['m_Transform']
            def vector(field, axes):
                return np.array([transform['m_Local' + field][axis] for axis in axes])
            local = trs(vector('Rotation', 'XYZW'), vector('Position', 'XYZ'), vector('Scale', 'XYZ'))
            rest[key] = rest[parent] @ local if parent in rest else local
        identity = np.asarray([rest[key] for key in self.bones]) @ self.bind
        error = float(np.abs(identity - np.eye(4)).max())
        if not np.isfinite(error) or error > 1e-3:
            raise ValueError('The supplied rest hierarchy and inverse bind poses disagree.')
        self.report = dict(name=self.name, fps=self.fps, frame_count=self.frame_count, mesh=raw['m_Name'],
                           vertices=n, bones=len(self.bones), matched_bones=len(self.bones),
                           matched_paths=len(set(hashes.values()) & paths), clip_paths=len(paths),
                           unused_paths=sorted(paths - set(hashes.values())), draws=len(visible),
                           source_draws=len(self.groups), preview_groups=visible, rest_matrix_max_error=error,
                           follow_path=spec.get('follow_path'), framing_excluded_bones=len(exclude),
                           framing_excluded_vertices=len(used) - len(self.framed))

    def skin(self, frame):
        if type(frame) is not int or not 0 <= frame < self.frame_count:
            raise ValueError(f'Select a source frame from 0 to {self.frame_count - 1}.')
        world = {}
        for key, parent, h in self.order:
            local = trs(*(self.tracks[field][h][frame] for field in ('Rotation', 'Position', 'Scale')))
            world[key] = world[parent] @ local if parent in world else local
        palette = np.asarray([world[k] for k in self.bones]) @ self.bind
        blended = np.einsum('ni,nijk->njk', self.weights, palette[self.indices])
        def apply(value):
            return np.einsum('nij,nj->ni', blended[:, :3, :3], value).astype('f4')
        pos = apply(self.positions) + blended[:, :3, 3].astype('f4')
        if not np.isfinite(pos).all():
            raise ValueError('Nonfinite skinned vertices.')
        tangents = self.tangents.astype('f4')
        tangents[:, :3] = apply(self.tangents[:, :3])
        return pos, apply(self.normals), tangents

    def camera_offset(self, frame):
        if self.anchor is None:
            return np.zeros(3)
        return self.tracks['Position'][self.anchor][frame] * (1, 0, 1)

    def camera_bounds(self):
        if self.bounds is None:
            low, high = np.full(3, np.inf), np.full(3, -np.inf)
            # The bounds pass already evaluates every source pose. Small clips
            # can replay those immutable arrays at any camera angle.
            pose_bytes = len(self.positions) * (3 + 3 + 4) * 4
            sampled = [] if self.frame_count * pose_bytes <= 32 * 1024**2 else None
            for frame in range(self.frame_count):
                pose = self.skin(frame)
                points = pose[0][self.framed] - self.camera_offset(frame)
                if sampled is not None:
                    sampled.append(pose)
                low, high = np.minimum(low, points.min(axis=0)), np.maximum(high, points.max(axis=0))
            self.bounds = low, high
            self.sampled_poses = sampled
        return self.bounds

    def render(self, frame=0, size=512, yaw=12, *, as_image=False):
        if type(frame) is not int or not 0 <= frame < self.frame_count:
            raise ValueError(f'Select a source frame from 0 to {self.frame_count - 1}.')
        if self.renderer is None:
            self.renderer = Renderer()
        if self.materials is None:
            self.materials = {i: {k: load_texture(self.root, name, versions=self.versions).transpose(
                self.renderer.image.Transpose.FLIP_TOP_BOTTOM) for k, name in self.maps[i]['maps'].items()}
                for i in self.visible}
            # Keep the clip's fixed textures on the GPU across poses. Large clips
            # keep streaming one material at a time to limit resident memory.
            base_bytes = sum(im.width * im.height * 4 for maps in self.materials.values() for im in maps.values())
            self.resident_materials = self.materials if base_bytes <= 128 * 1024**2 else None
        offset = self.camera_offset(frame)
        low, high = (bound + offset for bound in self.camera_bounds())
        positions, normals, tangents = self.skin(frame) if self.sampled_poses is None else self.sampled_poses[frame]
        parts = [(Mesh(positions, self.groups[i], low, high, self.uv, normals, tangents), self.materials[i], 0)
                 for i in self.visible]
        before = self.renderer.upload_counts.copy()
        pixels = self.renderer.render_parts(parts, low, high, 'y', size=size, yaw=yaw, pitch=4,
                                            material_set=self.resident_materials, as_image=as_image)
        uploads = {k: v - before[k] for k, v in self.renderer.upload_counts.items()}
        return pixels, dict(self.report, frame=frame, seconds=frame/self.fps, camera_offset=offset.tolist(),
                         gpu_uploads=uploads)

    def close(self):
        if self.renderer is not None:
            self.renderer.release_assets()
        self.materials = None
        self.resident_materials = None
        self.sampled_poses = self.bounds = None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--frame', type=int, default=0)
    parser.add_argument('--size', type=int, default=512)
    parser.add_argument('--yaw', type=float, default=12)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    clip = ClipPreview(args.manifest)
    try:
        png, info = clip.render(args.frame, args.size, args.yaw)
        args.output.write_bytes(png)
        print(json.dumps(info))
    finally:
        clip.close()


if __name__ == '__main__':
    main()
