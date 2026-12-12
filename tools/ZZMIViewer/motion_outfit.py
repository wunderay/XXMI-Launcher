"""Apply selected full-resolution outfits to verified local game rigs."""
from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import json

import numpy as np

from clip_preview import rig_paths, trs
from geometry import Mesh, read_asset, load_mesh
from server import MESH_FIELDS, MATERIAL_FIELDS
from stock_profiles import value
from switcher import selected_parts, read_profile

MODELS = {'Evelyn-Regensburg-ver. v1.0': 'Evelyn', 'Saint Yanagi v3.0': 'Yanagi',
          'Caesar Black Suit Toggle': 'Caesar', 'Vivian Vampire v1.0': 'Vivian'}
RIGS = Path(__file__).with_name('outfit_rigs.npz')
TO_WORLD = np.array([[1.,0.,0.,0.], [0.,0.,1.,0.], [0.,-1.,0.,0.], [0.,0.,0.,1.]])


def supports(label):
    return label in MODELS and RIGS.is_file()


def _resolve(switcher, label, options, versions):
    viewer = switcher.viewer
    entries, shared = read_profile(viewer, viewer.profiles[label], versions)
    controls = {c.id:c for c in switcher.options(label, entries=entries)}
    variables, sliders = defaultdict(dict), {}
    for key, number in (options or {}).items():
        control = controls.get(key)
        if not control or type(number) not in (float, int):
            raise ValueError('Unknown outfit selection.')
        if control.source == 'body':
            sliders[key] = number
        elif number in control.values:
            variables[viewer.directory / control.source][control.variable] = number
        else:
            raise ValueError('Unsupported outfit option.')
    layers = {}
    parts, _ = selected_parts(viewer.directory, switcher.model(label), entries, shared, variables,
                              layers=layers, versions=versions)
    if not 1 <= len(parts) <= 256:
        raise ValueError('Invalid outfit draw list.')
    fit = None
    if sliders:
        from body_fit import FitFrame
        fit = FitFrame(viewer.directory, entries, sliders, versions, viewer.body_device())
    return dict(entries), parts, layers, fit


def _weights(viewer, source, entries, versions, name, mesh, rigs, row):
    key, resource, checks = row
    if not resource:
        if sha256(mesh.positions.tobytes()).hexdigest() not in checks:
            raise ValueError('Stock face vertex order has changed.')
        return rigs[key + '_w'], rigs[key + '_id']
    path = viewer.directory / source
    section = entries[path].get(resource, ())
    blend = value(section, 'filename').strip('"')
    relative = (path.parent / blend).relative_to(viewer.directory).as_posix()
    data = read_asset(viewer.directory, relative, {'.buf'}, 64 << 20, versions)
    if sha256(data).hexdigest() not in checks:
        raise ValueError('No verified blend stream for ' + name)
    if key == 'Vivian_Gem' and len(data) == len(mesh.positions)*8:
        # Single rigid influence per vertex. The shipped gem also has exactly
        # one influence per point, with the same index on all nearest points.
        indices = np.frombuffer(data, '<u4').reshape(-1, 2)
        if np.all(indices[:,1] == 1):
            return np.ones((len(indices),1), dtype='f4'), indices[:, :1]
    if len(data) != len(mesh.positions)*32:
        raise ValueError('The blend stream length differs from the position stream.')
    packed = np.frombuffer(data, '<f4').reshape(-1, 8)
    return packed[:, :4], packed[:, 4:].view('<u4')


class OutfitPreview:
    """One immutable snapshot of outfit controls for the clip render worker."""
    def __init__(self, clip, switcher, label, options=None):
        if not supports(label):
            raise ValueError('No verified outfit palette for this model.')
        self.clip = clip
        self.label = label
        self.viewer = switcher.viewer
        self.viewer.require_enabled()
        self.versions = {}
        self.draws = []
        self.materials = None
        self._resident = None
        actor = MODELS[label]
        if switcher.model(label).get('actor') != actor:
            raise ValueError('Selected outfit and archive model differ.')
        base = Path(clip.root)
        spec = json.loads(read_asset(base, 'manifest.json', {'.json'}, 65536))
        nodes = json.loads(read_asset(base, spec['rig'], {'.json'}, 8 << 20))
        hashes, parents = rig_paths(nodes)
        self.paths = {h:k for k,h in hashes.items()}
        rig = {node['m_Components'][0]['m_PathID']:node for node in nodes}
        self.local = {}
        rest = {}
        for key, h in hashes.items():
            if not parents[key]:
                continue
            transform = rig[key]['m_Transform']
            def vector(prop, axes):
                return np.asarray([transform['m_Local' + prop][a] for a in axes])
            vectors = vector('Rotation','XYZW'), vector('Position','XYZ'), vector('Scale','XYZ')
            self.local[key] = (parents[key], h, vectors)
            rest[key] = rest.get(parents[key], np.eye(4)) @ trs(*vectors)
        entries, parts, self.layers, fit = _resolve(switcher, label, options, self.versions)
        streams = {}
        self.palettes = {}
        used = defaultdict(set)
        max_weight_error = 0.
        with np.load(RIGS, allow_pickle=False) as rigs:
            table = json.loads(str(rigs['metadata']))[actor]
            for p in parts:
                source = p['source']
                name = p.get('position_resource',source)
                if name not in table:
                    raise ValueError('No verified palette for ' + name)
                key = table[name][0]
                if key not in self.palettes:
                    self.palettes[key] = rigs[key + '_hashes'], rigs[key + '_bind']
                resources = {k:p[k] for k in MESH_FIELDS if k != 'source' and k in p}
                maps = {k:p[k] for k in MATERIAL_FIELDS if k in p}
                folder, local = self.viewer.asset_location(source)
                versions = {}
                mesh = load_mesh(folder, local, versions=versions, **resources)
                prefix = '@stock/' if source.startswith('@stock/') else ''
                self.versions.update({prefix+k:v for k,v in versions.items()})
                if name not in streams:
                    streams[name] = _weights(self.viewer,source,entries,self.versions,name,mesh,rigs,table[name])
                weights, indices = streams[name]
                if fit is not None:
                    mesh = fit.apply(source, resources, mesh)
                ids, inverse = np.unique(mesh.indices, return_inverse=True)
                w = weights[ids].copy()
                b = indices[ids].copy()
                total = w.sum(axis=1,keepdims=True)
                if not np.isfinite(w).all() or (w < 0).any() or (abs(total-1.) > .08).any():
                    raise ValueError('Unsupported blend weights in ' + name)
                max_weight_error = max(max_weight_error, float(np.max(abs(total-1.))))
                w /= total
                b[w == 0] = 0
                if b.max() >= len(self.palettes[key][0]):
                    raise ValueError('Bone index exceeds its local palette.')
                used[key].update(np.unique(b[w > 0]).tolist())
                def subset(data):
                    return None if data is None else data[ids]
                local_mesh = Mesh(mesh.positions[ids], inverse.reshape(-1).astype('u4'),
                                  mesh.minimum, mesh.maximum, subset(mesh.uv),
                                  subset(mesh.normals), subset(mesh.tangents))
                self.draws.append((key,w,b,local_mesh,source,resources,maps))
        self.required = set()
        largest = 0.
        for key,(paths,bind) in list(self.palettes.items()):
            slots = sorted(used[key])
            nodes = [self.paths.get(int(paths[i])) for i in slots]
            if not nodes or any(k not in rest for k in nodes):
                raise ValueError('The rig lacks an active outfit bone for ' + key)
            check = np.stack([rest[k] for k in nodes]) @ bind[slots]
            error = float(np.abs(check - TO_WORLD).max())
            if not np.isfinite(error) or error > 1e-4:
                raise ValueError('Incompatible rest pose for ' + key)
            largest = max(largest,error)
            for k in nodes:
                while parents[k]:
                    self.required.add(k)
                    k = parents[k]
            self.palettes[key] = len(paths), slots, nodes, bind[slots]
        self.local = {k:v for k,v in self.local.items() if k in self.required}
        self.report = dict(clip.report, outfit=label, draws=len(self.draws),
                           outfit_poses=sum(len(p[1]) for p in self.palettes.values()),
                           outfit_max_bind_error=largest, outfit_weight_correction=max_weight_error,
                           outfit_vertices=sum(len(p[1]) for p in self.draws),
                           outfit_triangles=sum(len(p[3].indices)//3 for p in self.draws))
        if fit is not None:
            if not fit.report:
                raise ValueError('No fitted position streams for this selection.')
            self.report['body_fit'] = fit.report

    def __getattr__(self, name):
        return getattr(self.clip, name)

    def _world(self, frame):
        if type(frame) is not int or not 0 <= frame < self.frame_count:
            raise ValueError('Invalid motion frame.')
        world = self.clip.world(frame) if hasattr(self.clip,'world') else {}
        # Face-only bones can be present in the hierarchy but absent from LOD3.
        for k,(parent,h,defaults) in self.local.items():
            if k in world:
                continue
            values = [self.tracks[key][h][frame] if h in self.tracks[key] else default
                      for key,default in zip(('Rotation','Position','Scale'),defaults)]
            local = trs(*values)
            world[k] = world[parent] @ local if parent in world else local
        return world

    def skin(self, frame):
        world = self._world(frame)
        palettes = {}
        for key,(count,slots,nodes,bind) in self.palettes.items():
            palette = np.zeros((count,3,4),dtype='f4')
            palette[slots] = (np.stack([world[k] for k in nodes]) @ bind)[:,:3]
            palettes[key] = palette
        result = []
        for key,w,b,mesh,*_ in self.draws:
            affine = np.einsum('ni,nijk->njk',w,palettes[key][b])
            def apply(v):
                return np.einsum('nij,nj->ni',affine[:,:,:3],v)
            positions = apply(mesh.positions) + affine[:,:,3]
            if not np.isfinite(positions).all():
                raise ValueError('Invalid outfit pose.')
            normals = apply(mesh.normals) if mesh.normals is not None else None
            tangent = None
            if mesh.tangents is not None:
                tangent = mesh.tangents.copy()
                tangent[:,:3] = apply(tangent[:,:3])
            result.append(replace(mesh,positions=positions,normals=normals,tangents=tangent,
                                  minimum=positions.min(axis=0),maximum=positions.max(axis=0)))
        return result

    def _materials(self):
        loaded = []
        unique = {}
        for _,_,_,mesh,source,resources,maps in self.draws:
            overlays = self.layers.get(maps.get('texture'))
            _, material = self.viewer.mesh_and_texture(source,resources,maps,prepared=(mesh,{}),overlays=overlays)
            self.versions.update(self.viewer.asset[3])
            self.viewer.asset = None
            unique.update({id(im):im for im in material.values() if hasattr(im,'width')})
            loaded.append((material,maps.get('alpha_cutoff',0)))
        self.materials = loaded
        if sum(im.width*im.height*4 for im in unique.values()) <= (128 << 20):
            self._resident = loaded

    def render(self, frame=0, size=512, yaw=12, *, as_image=False):
        self.viewer.require_enabled()
        if not self.viewer.current(self.versions):
            raise ValueError('Outfit assets changed. Reopen the local clip.')
        if self.clip.renderer is None:
            from render import Renderer
            self.clip.renderer = self.viewer.renderer or Renderer()
        renderer = self.viewer.renderer = self.clip.renderer
        if self.materials is None:
            self._materials()
        meshes = self.skin(frame)
        offset = self.clip.camera_offset(frame)
        low,high = (x + offset for x in self.clip.camera_bounds())
        low = np.minimum(low,np.min([m.minimum for m in meshes],axis=0))
        high = np.maximum(high,np.max([m.maximum for m in meshes],axis=0))
        before = renderer.upload_counts.copy()
        parts = [(mesh,material,cutoff) for mesh,(material,cutoff) in zip(meshes,self.materials)]
        pixels = renderer.render_parts(parts,low,high,'y',size=size,yaw=yaw,pitch=4,
                                       material_set=self._resident,as_image=as_image)
        uploads = {k:v-before[k] for k,v in renderer.upload_counts.items()}
        return pixels,dict(self.report,frame=frame,seconds=frame/self.fps,
                           camera_offset=offset.tolist(),gpu_uploads=uploads)

    def close(self):
        self.draws.clear()
        self.materials = self._resident = None
        self.clip.close()
