"""Validated skinned playback for cached motion tracks. Rig validation follows clip_preview.py."""
import json
from pathlib import Path
from zlib import crc32

import numpy as np

from clip_preview import ClipPreview, rig_paths, trs, framing_vertices
from geometry import read_asset

class MotionPreview(ClipPreview):
    """Reuse the viewer render path and apply a separately cached local animation."""

    def __init__(self, manifest, motion, renderer=None):
        manifest = Path(manifest)
        self.root = manifest.parent
        self.renderer = renderer
        self.materials = None
        self.versions = {}

        def read(name, suffix='.json', limit=8 << 20):
            return read_asset(self.root, name, {suffix}, limit, self.versions)

        spec = json.loads(read(manifest.name, limit=65536))
        raw = json.loads(read(spec['mesh'], limit=64 << 20))
        nodes = json.loads(read(spec['rig']))
        self.name, self.fps, self.frame_count, self.tracks, details = motion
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
        paths = set().union(*self.tracks.values())
        if not (paths & {h for _, _, h in self.order}):
            raise ValueError('No transform curves bind to this skinned rig.')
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
        self._follow_node = None
        if spec.get('follow_path'):
            self.anchor = crc32(spec['follow_path'].encode('utf-8'))
            roots = {h for _, parent, h in self.order if parent not in required}
            if self.anchor not in roots:
                # Some characters use Bone_Root/Bip001, not a top-level Bip001.
                # Follow that node in world space to include its animated parents.
                by_name = {n['m_Components'][0]['m_PathID']:n['m_Name'] for n in nodes}
                candidates = [i for i,(k,_,_) in enumerate(self.order)
                              if by_name[k] == spec['follow_path']]
                self._follow_node = candidates[0] if len(candidates)==1 else None
                self.anchor = None
        # Independently reconstruct the exported rest pose. This catches the
        # wrong bind matrix convention, palette order, or an incompatible rig.
        rig = {node['m_Components'][0]['m_PathID']: node for node in nodes}
        used = np.unique(np.concatenate([self.groups[i] for i in visible]))
        exclude = spec.get('framing_exclude_bones', [])
        self.framed = framing_vertices(used, self.indices, self.weights,
                                       [rig[key]['m_Name'] for key in self.bones], exclude)
        rest = {}
        defaults = {}
        for key, parent, _ in self.order:
            transform = rig[key]['m_Transform']
            def vector(field, axes):
                return np.array([transform['m_Local' + field][axis] for axis in axes])
            defaults[key] = (vector('Rotation', 'XYZW'), vector('Position', 'XYZ'), vector('Scale', 'XYZ'))
            local = trs(*defaults[key])
            rest[key] = rest[parent] @ local if parent in rest else local
        identity = np.asarray([rest[key] for key in self.bones]) @ self.bind
        error = float(np.abs(identity - np.eye(4)).max())
        if not np.isfinite(error) or error > 1e-3:
            raise ValueError('The supplied rest hierarchy and inverse bind poses disagree.')
        self.report = dict(name=self.name, fps=self.fps, frame_count=self.frame_count, mesh=raw['m_Name'],
                           vertices=n, bones=len(self.bones), matched_bones=sum(hashes[k] in paths for k in self.bones),
                           matched_paths=len(set(hashes.values()) & paths), clip_paths=len(paths),
                           unused_paths=sorted(paths - set(hashes.values())), draws=len(visible),
                           source_draws=len(self.groups), preview_groups=visible, rest_matrix_max_error=error,
                           follow_path=spec.get('follow_path'), framing_excluded_bones=len(exclude),
                           framing_excluded_vertices=len(used) - len(self.framed))

        self.report.update(details)
        self.report['camera_anchor'] = ('world' if self._follow_node is not None else
                                        'local' if self.anchor is not None else 'fixed')
        self.report.update(required_paths=len(self.order), animated_paths=sum(h in paths for _,_,h in self.order),
                           rest_paths=sum(h not in paths for _,_,h in self.order),
                           rest_channels=sum(h not in group for _,_,h in self.order for group in self.tracks.values()))
        self.report['partial'] = bool(self.report['rest_channels'] or self.report.get('extra_curves') or spec.get('missing_materials'))
        self.report['missing_materials'] = spec.get('missing_materials', [])
        self._prepare_transforms(defaults)

    def _prepare_transforms(self, defaults):
        """Bind once and process each hierarchy depth as a group at playback."""
        self._ids = [k for k, _, _ in self.order]
        indices = {k:i for i,k in enumerate(self._ids)}
        self._palette = np.array([indices[k] for k in self.bones])
        self._base = np.array([np.concatenate(defaults[k]) for k in self._ids])
        self._channels = []
        for field, span in (('Rotation',slice(0,4)),('Position',slice(4,7)),('Scale',slice(7,10))):
            pairs = [(i,self.tracks[field][h]) for i,(_,_,h) in enumerate(self.order)
                     if h in self.tracks[field]]
            if pairs:
                self._channels.append((np.array([i for i,v in pairs]),span,
                                       np.stack([v for i,v in pairs],axis=1)))
        if self.anchor is not None and self.anchor not in self.tracks['Position']:
            self.anchor = None
        depth = {}
        levels = {}
        for i,(key,parent,h) in enumerate(self.order):
            depth[key] = depth.get(parent,-1)+1
            if depth[key]:
                levels.setdefault(depth[key],[]).append((i,indices[parent]))
        self._levels = [np.array(levels[d]).T for d in sorted(levels)]

    def _world(self, frame):
        if type(frame) is not int or not 0 <= frame < self.frame_count:
            raise ValueError(f'Select a source frame from 0 to {self.frame_count - 1}.')
        local = self._base.copy()
        for ids,span,samples in self._channels:
            local[ids,span] = samples[frame]
        q = local[:,:4]
        length = np.linalg.norm(q,axis=1)
        if not np.isfinite(local).all() or np.any(length < 1e-7):
            raise ValueError('Invalid transform at this frame.')
        x,y,z,w = (q / length[:,None]).T
        result = np.zeros((len(q),4,4))
        result[:,:3,:3] = np.asarray([
            [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
            [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
            [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]
        ]).transpose(2,0,1) * local[:,None,7:10]
        result[:,:3,3] = local[:,4:7]
        result[:,3,3] = 1
        for children,parents in self._levels:
            result[children] = result[parents] @ result[children]
        return result

    def world(self, frame):
        return dict(zip(self._ids,self._world(frame)))

    def camera_offset(self, frame):
        if self._follow_node is not None:
            return self._world(frame)[self._follow_node,:3,3] * (1,0,1)
        return super().camera_offset(frame)

    def palette(self, frame):
        return self._world(frame)[self._palette] @ self.bind

    def skin(self, frame):
        palette = self.palette(frame)
        blended = np.einsum('ni,nijk->njk',self.weights,palette[self.indices])
        def apply(value):
            return np.einsum('nij,nj->ni',blended[:,:3,:3],value).astype('f4')
        pos = apply(self.positions) + blended[:,:3,3].astype('f4')
        tangents = self.tangents.astype('f4')
        tangents[:,:3] = apply(self.tangents[:,:3])
        if not np.isfinite(pos).all():
            raise ValueError('Nonfinite skinned vertices.')
        return pos,apply(self.normals),tangents

    def camera_bounds(self):
        if self.bounds is not None:
            return self.bounds
        # Sample a fixed budget for long clips. The current frame always expands
        # these bounds if necessary, so a short burst cannot be cropped away.
        budget = min(180,max(4,1_000_000 // len(self.positions)))
        if self.frame_count <= budget:
            self.report['camera_samples'] = self.frame_count
            return super().camera_bounds()
        self.report['camera_samples'] = budget
        low,high = np.full(3,np.inf),np.full(3,-np.inf)
        for frame in np.linspace(0,self.frame_count-1,budget,dtype=int).tolist():
            pts = self.skin(frame)[0][self.framed] - self.camera_offset(frame)
            low,high = np.minimum(low,pts.min(axis=0)),np.maximum(high,pts.max(axis=0))
        self.bounds = low,high
        return self.bounds

    def render(self, frame=0, size=512, yaw=12, *, as_image=False):
        self.camera_bounds()
        if self.report['camera_samples'] < self.frame_count:
            pts = self.skin(frame)[0][self.framed] - self.camera_offset(frame)
            low,high = self.bounds
            self.bounds = np.minimum(low,pts.min(axis=0)),np.maximum(high,pts.max(axis=0))
        return super().render(frame,size,yaw,as_image=as_image)
