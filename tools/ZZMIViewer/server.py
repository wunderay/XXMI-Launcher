"""Opt-in MCP server for offline previews of user-supplied ZZMI meshes."""

import argparse
import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import stat
import sys
from time import perf_counter_ns

from geometry import asset_path, assets_current, inspect_geometry, load_mesh, read_asset
from render import LayeredDiffuse, Renderer
from texture import BPTCTexture, load_texture


PROTOCOL_VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
ENABLE_FILE = '.zzmi-viewer-enabled'
MESH_FIELDS = {
    'source': {'type': 'string', 'description': 'Root-relative FMT or ZZMI INI path.'},
    'position_resource': {'type': 'string', 'description': 'Explicit INI position resource section.'},
    'index_resource': {'type': 'string', 'description': 'Explicit INI index resource section.'},
    'uv_resource': {'type': 'string', 'description': 'Explicit INI TEXCOORD0 buffer resource.'},
    'uv_format': {'type': 'string', 'enum': ['R32G32_FLOAT', 'R16G16_FLOAT']},
    'uv_offset': {'type': 'integer', 'minimum': 0, 'description': 'Byte offset of TEXCOORD0 in the INI UV stream.'},
    'first_index': {'type': 'integer', 'minimum': 0},
    'index_count': {'type': 'integer', 'minimum': 3},
    'base_vertex': {'type': 'integer'},
}
CAMERA_FIELDS = {
    'size': {'type': 'integer', 'minimum': 128, 'maximum': 1024, 'default': 512},
    'width': {'type': 'integer', 'minimum': 128, 'maximum': 2048},
    'height': {'type': 'integer', 'minimum': 128, 'maximum': 2048},
    'reverse_z': {'type': 'boolean', 'default': False, 'description': 'Use with a reversed-depth Direct3D draw matrix.'},
    'yaw': {'type': 'number', 'minimum': -360, 'maximum': 360, 'default': 20},
    'pitch': {'type': 'number', 'minimum': -89, 'maximum': 89, 'default': 12},
    'up_axis': {'enum': ['y', 'z'], 'description': 'Defaults to Z for ZZMI split buffers and Y for FMT.'},
    'shading': {'enum': ['character', 'neutral'], 'default': 'character'},
    'outline': {'type': 'integer', 'minimum': 0, 'maximum': 3, 'default': 1},
    'light_yaw': {'type': 'number', 'minimum': -360, 'maximum': 360, 'default': -30},
    'light_pitch': {'type': 'number', 'minimum': -90, 'maximum': 90, 'default': 38},
    'object_to_clip': {'type': 'array', 'items': {'type': 'number'}, 'minItems': 16, 'maxItems': 16,
                       'description': 'Optional row-major Direct3D object-to-clip matrix acting on column positions.'},
}
MATERIAL_FIELDS = {
    'texture': {'type': 'string', 'description': 'Base-color DDS or PNG. Matching *Diffuse companion maps load automatically.'},
    'auto_maps': {'type': 'boolean', 'default': True, 'description': 'Load conventionally named companion maps.'},
    **{name: {'type': 'string'} for name in ('normal_map', 'light_map', 'material_map')},
    'alpha_cutoff': {'type': 'number', 'minimum': 0, 'maximum': 1, 'default': 0},
}
PART_FIELDS = {**MESH_FIELDS, **MATERIAL_FIELDS}
CLIP_ID = {'type': 'string', 'description': 'Optional prepared clip ID from list_clips. Omit for the host-selected clip.'}
TOOLS = [
    {
        'name': 'list_clips',
        'description': 'List prepared animation clip IDs available in the selected library.',
        'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    },
    {
        'name': 'inspect_clip',
        'description': 'Report the selected offline animation clip, skeleton matches, frame count and frame rate.',
        'inputSchema': {'type': 'object', 'properties': {'clip': CLIP_ID}, 'additionalProperties': False},
    },
    {
        'name': 'render_clip_frame',
        'description': 'Sample the selected animation clip on its prepared mesh and return a PNG and frame details.',
        'inputSchema': {'type': 'object', 'properties': {
            'clip': CLIP_ID, 'frame': {'type': 'integer', 'minimum': 0}, 'size': CAMERA_FIELDS['size'],
            'yaw': {**CAMERA_FIELDS['yaw'], 'default': 12}},
            'required': ['frame'], 'additionalProperties': False},
    },
    {
        'name': 'list_profiles',
        'description': 'List prepared profiles. Supply a profile for its cycles and normalized body controls.',
        'inputSchema': {'type': 'object', 'properties': {'profile': {'type': 'string'}}, 'additionalProperties': False},
    },
    {
        'name': 'render_selection',
        'description': 'Switch the offline viewer to an outfit and return its complete PNG, upload counts and elapsed time.',
        'inputSchema': {'type': 'object', 'properties': {
            'profile': {'type': 'string'}, 'view': {'enum': ['stock', 'mod']},
            'options': {'type': 'object', 'additionalProperties': {'type': 'number'}},
            'size': CAMERA_FIELDS['size'], 'yaw': {**CAMERA_FIELDS['yaw'], 'default': 12}},
            'required': ['profile', 'view'], 'additionalProperties': False},
    },
    {
        'name': 'diagnose_mods',
        'description': 'Validate prepared mod draws, geometry, declared files and textures. Omit mod to check every profile.',
        'inputSchema': {'type': 'object', 'properties': {'mod': {'type': 'string'}}, 'additionalProperties': False},
    },
    {
        'name': 'inspect_mesh',
        'description': 'Discover local INI resources or validate mesh buffers and report counts and indexed bounds.',
        'inputSchema': {'type': 'object', 'properties': MESH_FIELDS, 'required': ['source'],
                        'additionalProperties': False},
    },
    {
        'name': 'render_mesh',
        'description': 'Render a static mesh or DrawIndexed range with character materials and configurable lighting.',
        'inputSchema': {'type': 'object', 'properties': {**PART_FIELDS, **CAMERA_FIELDS}, 'required': ['source'],
                        'additionalProperties': False},
    },
    {
        'name': 'render_model',
        'description': 'Render selected outfit draws with their own materials and one shared camera and depth buffer.',
        'inputSchema': {'type': 'object', 'properties': {**CAMERA_FIELDS,
            'mod': {'type': 'string', 'description': 'Prepared mod or outfit profile in the local stock library.'},
            'include_stock': {'type': 'boolean', 'default': True}, 'parts': {
            'type': 'array', 'minItems': 1, 'maxItems': 256, 'items': {
                'type': 'object', 'properties': PART_FIELDS, 'required': ['source'], 'additionalProperties': False}}},
            'anyOf': [{'required': ['mod']}, {'required': ['parts']}], 'additionalProperties': False},
    },
]


def message(text):
    return {'type': 'text', 'text': text}


class ClipCatalog:
    DEFAULT = '@default'

    def __init__(self, stock_dir, manifest):
        self.home = stock_dir.parent if stock_dir is not None else None
        self.explicit = manifest

    def manifest(self, key):
        if not isinstance(key, str):
            raise ValueError('Select a clip ID from list_clips.')
        if key == self.DEFAULT and self.explicit is not None:
            root, name = self.explicit.parent, self.explicit.name
        elif key == self.DEFAULT and self.home is not None:
            root, name = self.home, 'clip-sample/manifest.json'
        elif self.home is not None and key and '/' not in key and '\\' not in key:
            root, name = self.home, f'clips/{key}/manifest.json'
        else:
            raise ValueError('Select an available clip ID from list_clips.')
        try:
            path = asset_path(root, name)
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                return path
        except (OSError, ValueError):
            pass
        raise ValueError('The selected clip is unavailable. Use list_clips or supply --clip-manifest.')

    def entries(self):
        keys = [self.DEFAULT]
        if self.home is not None:
            try:
                folder = asset_path(self.home, 'clips')
                keys.extend(sorted((p.name for p in folder.iterdir()), key=str.casefold))
            except (OSError, ValueError):
                pass
        available = {}
        for key in keys:
            try:
                available[key] = self.manifest(key)
            except ValueError:
                continue
        return available


class ClipSession:
    """Keep one configured clip and its render resources on the calling thread."""
    def __init__(self, manifest):
        self.manifest = manifest
        self.preview = None

    def load(self, renderer=None):
        if self.preview is None:
            if self.manifest is None or not self.manifest.is_file():
                raise ValueError('No prepared clip found. Select a clip manifest or supply --clip-manifest.')
            from clip_preview import ClipPreview
            self.preview = ClipPreview(self.manifest, renderer=renderer)
        return self.preview

    def close(self):
        if self.preview is not None:
            self.preview.close()
            self.preview = None

    def select(self, manifest):
        if self.manifest != manifest:
            self.close()
            self.manifest = manifest


class TextureResidency:
    """Validated image reuse on the render thread, separate from the active draw."""

    def __init__(self, limit):
        self.limit = limit
        self.entries = OrderedDict()
        self.bytes = 0

    def clear(self):
        self.entries.clear()
        self.bytes = 0

    def get(self, key, folder, local):
        entry = self.entries.get(key)
        if entry is not None:
            image, version, size = entry
            if assets_current(folder, {local: version}):
                self.entries.move_to_end(key)
                return image, version
            del self.entries[key]
            self.bytes -= size
        return None

    def put(self, key, image, version):
        # Pillow uses four bytes per decoded RGBA pixel. Native DDS includes all mips.
        size = len(image.data) if isinstance(image, BPTCTexture) else image.width * image.height * 4
        if size > self.limit:
            return
        if key in self.entries:
            self.bytes -= self.entries.pop(key)[2]
        while len(self.entries) >= 128 or self.bytes + size > self.limit:
            self.bytes -= self.entries.popitem(last=False)[1][2]
        self.entries[key] = image, version, size
        self.bytes += size


class SliderScene:
    """Hold one bounded, validated rest scene while only the body parameters change."""
    def __init__(self, parts, layers):
        self.parts = [part.copy() for part in parts]
        self.layers = dict(layers or {})
        self.draws = []
        self.versions = {}
        self.materials = set()
        self.bytes = 0

    def append(self, source, resources, mesh, material, cutoff):
        if id(material) not in self.materials:
            self.materials.add(id(material))
            for image in material.values():
                if isinstance(image, LayeredDiffuse):
                    self.bytes += image.size[0] * image.size[1] * 4
                    images = image.images
                else:
                    images = (image,)
                for item in images:
                    self.bytes += len(item.data) if isinstance(item, BPTCTexture) else item.width * item.height * 6
        if self.bytes > 640 * 1024**2:
            return False
        self.draws.append((source, resources, mesh, material, cutoff))
        return True


class MeshViewer:
    def __init__(self, directory, *, single_render=False, stock_dir=None, clip_manifest=None):
        self.directory = directory
        self.stock_dir = stock_dir
        self.clips = ClipCatalog(stock_dir, clip_manifest)
        if clip_manifest is None and stock_dir is not None:
            clip_manifest = stock_dir.parent / 'clip-sample' / 'manifest.json'
        self.clip = ClipSession(clip_manifest)
        self.profiles = {}
        self.models = {}
        self.game_version = None
        self.coverage = None
        self.restored_hair = {}
        if stock_dir is not None:
            catalog = asset_path(stock_dir, 'library.json')
            library = json.loads(catalog.read_text(encoding='utf-8'))
            self.profiles = library['profiles']
            self.models = library.get('models', {})
            self.game_version = library.get('game_version')
            from stock_diffuse import restore_prepared_hair
            self.restored_hair = restore_prepared_hair(self)
        self.single_render = single_render
        self.renderer = None
        self.fit_device = None
        self.slider_scene = None
        self.asset = None
        self.material_cache = None
        self.switcher = None
        # Keep decoded maps from being evicted by large, cheap-to-read native DDS.
        self.decoded_maps = TextureResidency(288 * 1024**2)
        self.native_maps = TextureResidency(32 * 1024**2)

    def enabled(self):
        if self.single_render:
            return True
        try:
            info = (self.directory / ENABLE_FILE).lstat()
        except OSError:
            return False
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    def require_enabled(self):
        if not self.enabled():
            self.release_body_device()
            self.clip.close()
            if self.switcher is not None:
                self.switcher.frames.clear()
            self.asset = None
            self.material_cache = None
            self.decoded_maps.clear()
            self.native_maps.clear()
            if self.renderer is not None:
                self.renderer.release_assets()
            raise ValueError('The ZZMI mesh viewer is disabled.')

    def body_device(self):
        if self.fit_device is None:
            from fit_d3d11 import FitDevice
            self.fit_device = FitDevice()
        return self.fit_device

    def release_body_device(self):
        self.slider_scene = None
        if self.fit_device is not None:
            self.fit_device.close()
            self.fit_device = None

    def mesh_and_texture(self, source, resources, maps, *, prepared=None, overlays=None):
        root, mesh_file = self.asset_location(source)
        auto = maps.get('auto_maps', True)
        if type(auto) is not bool:
            raise ValueError('auto_maps must be true or false.')
        paths = {k: v for k, v in maps.items() if k not in ('alpha_cutoff', 'auto_maps')}
        if any(not isinstance(v, str) for v in paths.values()):
            raise ValueError('Use root-relative filenames for textures.')
        diffuse = paths.pop('texture', None)
        if diffuse is not None:
            paths['base_color'] = diffuse
            if overlays is not None:
                sources, mode = overlays
                paths[f'layer_base{mode}'] = diffuse
                paths.update({f'overlay{i}': item for i, item in enumerate(sources)})
            texture_root, local = self.asset_location(diffuse)
            base = Path(local.replace('\\', '/'))
            if auto and base.stem.lower().endswith('diffuse'):
                for role, suffix in [('normal_map', 'NormalMap'), ('light_map', 'LightMap'), ('material_map', 'MaterialMap')]:
                    if role in paths:
                        continue
                    for ext in dict.fromkeys([base.suffix, '.dds', '.png', '.jpg', '.jpeg']):
                        sibling = base.with_name(base.stem[:-7] + suffix + ext).as_posix()
                        try:
                            asset_path(texture_root, sibling)
                        except FileNotFoundError:
                            continue
                        paths[role] = ('@stock/' if diffuse.startswith('@stock/') else '') + sibling
                        break
        native = bool(getattr(self.renderer, 'bc7_upload', None))
        selection = source, resources, paths, native
        if self.asset is not None:
            previous, mesh, texture, versions = self.asset
            if selection == previous and self.current(versions):
                return mesh, texture
            self.asset = None
        versions = {}
        if prepared is None:
            mesh = load_mesh(root, mesh_file, versions=versions, **resources)
        else:
            mesh, captured_versions = prepared
            versions.update(captured_versions)
        if source.startswith('@stock/'):
            versions = {'@stock/' + key: val for key, val in versions.items()}
        if self.material_cache is not None and self.material_cache[0] == (paths, native) and self.current(self.material_cache[2]):
            _, texture, texture_versions = self.material_cache
        else:
            texture, texture_versions = self.load_material(paths, native)
            self.material_cache = (paths, native), texture, texture_versions
        versions.update(texture_versions)
        self.asset = selection, mesh, texture, versions
        return mesh, texture

    def load_material(self, paths, native):
        # Resolve and revalidate on the render thread. Decode only unique misses,
        # with at most two PNGs in flight and no speculative reads of later draws.
        loaded, missing = {}, {}
        for path in dict.fromkeys(paths.values()):
            folder, local = self.asset_location(path)
            key = folder, local, native
            cached = self.decoded_maps.get(key, folder, local) or self.native_maps.get(key, folder, local)
            if cached is None:
                missing[path] = key
            else:
                loaded[path] = cached

        def decode(key):
            folder, local, native_bc7 = key
            tracked = {}
            image = load_texture(folder, local, versions=tracked, native_bc7=native_bc7)
            return image, tracked[local]

        if len(missing) > 1 and all(name.lower().endswith('.png') for name in missing):
            with ThreadPoolExecutor(max_workers=2) as workers:
                loaded.update(zip(missing, workers.map(decode, missing.values())))
        else:
            loaded.update((path, decode(key)) for path, key in missing.items())
        for path, key in missing.items():
            image, version = loaded[path]
            pool = self.native_maps if isinstance(image, BPTCTexture) else self.decoded_maps
            pool.put(key, image, version)
        material = {role: loaded[path][0] for role, path in paths.items()}
        if paths.get('base_color') == '@stock/textures/4495303911ebe02e43dc.png':
            # This atlas uses fractional alpha for the lens surfaces. Other
            # materials can encode unrelated control masks in this channel.
            material['base_color'].info['zzmi_lens'] = True
        if layer_key := next((key for key in paths if key.startswith('layer_base')), None):
            images = [material.pop(layer_key)]
            while (key := f'overlay{len(images)-1}') in material:
                images.append(material.pop(key))
            material['base_color'] = LayeredDiffuse(tuple(images), int(layer_key.removeprefix('layer_base')))
        return material, {path: version for path, (_, version) in loaded.items()}

    def asset_location(self, name):
        if name.startswith('@stock/'):
            if self.stock_dir is None:
                raise ValueError('This scene requires a prepared stock library.')
            return self.stock_dir, name[len('@stock/'):]
        return self.directory, name

    def current(self, versions):
        for name, fingerprint in versions.items():
            folder, local = self.asset_location(name)
            if not assets_current(folder, {local: fingerprint}):
                return False
        return True

    def call(self, params):
        try:
            self.require_enabled()
            name, args = params.get('name'), params.get('arguments', {})
            if name in ('list_clips', 'inspect_clip', 'render_clip_frame'):
                try:
                    return self.clip_tool(name, args)
                except (KeyError, TypeError, IndexError, OverflowError) as error:
                    raise ValueError(f'Invalid prepared clip data: {error}') from error
            if name in ('list_profiles', 'render_selection'):
                return self.selection_tool(name, args)
            if name == 'diagnose_mods':
                if not isinstance(args, dict) or args.keys() - {'mod'}:
                    raise ValueError('Specify an optional mod profile name.')
                return {'content': [message(json.dumps(self.diagnostics(args.get('mod'))))]}
            if not isinstance(args, dict) or (name != 'render_model' and not isinstance(args.get('source'), str)):
                raise ValueError('Provide a root-relative mesh source.')
            source = args.get('source')
            resources = {key: args[key] for key in MESH_FIELDS if key in args and key != 'source'}
            if name == 'inspect_mesh' and args.keys() <= MESH_FIELDS.keys():
                information = inspect_geometry(self.directory, source, **resources)
                content = [message(json.dumps(information))]
            elif (name == 'render_mesh' and args.keys() <= (PART_FIELDS.keys() | CAMERA_FIELDS.keys())
                  or name == 'render_model' and args.keys() <= (CAMERA_FIELDS.keys() | {'parts', 'mod', 'include_stock'})):
                camera = {key: args[key] for key in CAMERA_FIELDS if key in args}
                started = perf_counter_ns()
                if self.renderer is None:
                    self.renderer = Renderer()
                if name == 'render_mesh':
                    previous = self.asset
                    maps = {k: args[k] for k in MATERIAL_FIELDS if k in args}
                    mesh, material = self.mesh_and_texture(source, resources, maps)
                    pixels = self.renderer.render(mesh, material=material, alpha_cutoff=args.get('alpha_cutoff', 0), **camera)
                    information = {**mesh.describe(), 'cache_hit': previous is self.asset,
                                   'material': 'lit base color' if 'base_color' in material else 'solid geometry preview',
                                   'maps': sorted(material)}
                else:
                    parts, stock_count = self.complete_model(args)
                    if stock_count and 'up_axis' not in camera:
                        camera['up_axis'] = 'z'
                    pixels, information = self.render_model(parts, camera)
                    information['stock_draws'] = stock_count
                information.update(renderer=self.renderer.device, shading=camera.get('shading', 'character'),
                                   render_ms=round((perf_counter_ns() - started) / 1e6, 2))
                content = [
                    message(json.dumps(information)),
                    {'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(pixels).decode('ascii')},
                ]
            else:
                raise ValueError('Unknown tool or invalid arguments.')
            self.require_enabled()
            return {'content': content}
        except OSError:
            return {'content': [message('A required local mesh file is unavailable.')], 'isError': True}
        except ValueError as error:
            return {'content': [message(str(error))], 'isError': True}

    def clip_tool(self, name, args):
        if not isinstance(args, dict):
            raise ValueError('Supply clip arguments as a JSON object.')
        key = args.get('clip', self.clips.DEFAULT)
        if name == 'list_clips':
            if args:
                raise ValueError('list_clips takes no arguments.')
            keys = list(self.clips.entries())
            default = self.clips.DEFAULT if self.clips.DEFAULT in keys else None
            content = [message(json.dumps({'clips': keys, 'default': default}))]
        elif name == 'inspect_clip':
            if args.keys() - {'clip'}:
                raise ValueError('Specify only an optional prepared clip ID.')
            self.clip.select(self.clips.manifest(key))
            content = [message(json.dumps(self.clip.load(self.renderer).report))]
        else:
            frame, size, yaw = args.get('frame'), args.get('size', 512), args.get('yaw', 12)
            if args.keys() - {'clip', 'frame', 'size', 'yaw'} or type(frame) is not int or frame < 0:
                raise ValueError('Specify a zero-based frame index and optional size and yaw.')
            if (type(size) is not int or not 128 <= size <= 1024
                    or type(yaw) not in (int, float) or not -360 <= yaw <= 360):
                raise ValueError('Use a size between 128 and 1024 and a yaw between -360 and 360.')
            self.clip.select(self.clips.manifest(key))
            clip = self.clip.load(self.renderer)
            self.require_enabled()
            if frame >= clip.frame_count:
                raise ValueError(f'Select a frame from 0 through {clip.frame_count - 1}.')
            if self.renderer is not None:
                clip.renderer = self.renderer
            try:
                png, info = clip.render(frame=frame, size=size, yaw=yaw)
            finally:
                self.renderer = clip.renderer
            content = [message(json.dumps(info)),
                       {'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(png).decode('ascii')}]
        self.require_enabled()
        return {'content': content}

    def stock_coverage(self, model):
        if self.coverage is None:
            report = {}
            if self.stock_dir is not None:
                try:
                    report = json.loads(read_asset(self.stock_dir, 'stock-coverage.json', {'.json'}, 4 * 1024**2))
                except FileNotFoundError:
                    pass
            if not isinstance(report, dict) or not isinstance(report.get('models', {}), dict):
                raise ValueError('The stock coverage report must contain a model map.')
            self.coverage = report.get('models', {}) if report.get('game_version') == self.game_version else {}
            for key, note in self.restored_hair.items():
                row = self.coverage.get(key)
                if row and row.get('untextured_slots') == [['Hair', 0]]:
                    row.update(untextured_slots=[], untextured_meshes=[], draws_with_diffuse=row.get('stock_draws'),
                               notes=[note])
        return self.coverage.get(model)

    def selection_tool(self, name, args):
        from switcher import Switcher, describe_control, measure_selection

        if not isinstance(args, dict):
            raise ValueError('Specify a JSON object of tool arguments.')
        if self.switcher is None:
            self.switcher = Switcher(self)
        switcher = self.switcher
        label = args.get('profile')
        if 'profile' in args and (not isinstance(label, str) or label not in self.profiles):
            raise ValueError('Unknown prepared profile.')
        if name == 'list_profiles':
            if args.keys() - {'profile'}:
                raise ValueError('Specify only an optional profile.')
            profiles = []
            for key in ([label] if label is not None else switcher.labels):
                item = {'profile': key, 'model': switcher.model_id(key),
                        'stock': switcher.has_stock(key), 'mod': switcher.has_mod(key)}
                if note := switcher.model(key).get('preview_note'):
                    item['preview_note'] = note
                if label is not None:
                    item['controls'] = [describe_control(option) for option in switcher.options(key)]
                    if coverage := self.stock_coverage(item['model']):
                        item['stock_coverage'] = coverage
                profiles.append(item)
            content = [message(json.dumps({'game_version': self.game_version, 'pose': 'static',
                                           'profiles': profiles}))]
        else:
            view = args.get('view')
            size, yaw, options = args.get('size', 512), args.get('yaw', 12), args.get('options', {})
            if (args.keys() - {'profile', 'view', 'size', 'yaw', 'options'} or label is None
                    or view not in ('stock', 'mod')):
                raise ValueError('Select an available profile and a stock or mod view.')
            if view == 'mod' and not switcher.has_mod(label):
                raise ValueError('This profile only has a stock view.')
            if (type(size) is not int or not 128 <= size <= 1024 or type(yaw) not in (int, float)
                    or not -360 <= yaw <= 360):
                raise ValueError('Size must be 128 to 1024 and yaw must be -360 to 360.')
            if not isinstance(options, dict) or any(type(v) not in (int, float) or
                    not -sys.float_info.max <= v <= sys.float_info.max for v in options.values()):
                raise ValueError('Use finite numeric values for outfit controls.')
            png, record = measure_selection(switcher, label, view == 'stock', size, yaw, options)
            record.update(game_version=self.game_version, pose='static')
            if note := switcher.model(label).get('preview_note'):
                record['preview_note'] = note
            content = [message(json.dumps(record)),
                       {'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(png).decode('ascii')}]
        self.require_enabled()
        return {'content': content}

    def diagnostics(self, name=None):
        from diagnostics import diagnose
        if not self.profiles:
            raise ValueError('Select a prepared library to diagnose its mod profiles.')
        if name is not None and (not isinstance(name, str) or name not in self.profiles):
            raise ValueError('Unknown mod profile in the selected stock library.')
        return diagnose(self, [name] if name is not None else sorted(self.profiles), MESH_FIELDS)

    def complete_model(self, args):
        parts = args.get('parts')
        name = args.get('mod')
        include = args.get('include_stock', True)
        if type(include) is not bool or (name is not None and not isinstance(name, str)):
            raise ValueError('Select a mod name and a boolean include_stock value.')
        if name is None and isinstance(parts, list) and parts and include:
            sources = {p.get('source', '').replace('\\', '/').casefold() for p in parts
                       if isinstance(p, dict) and isinstance(p.get('source'), str)}
            hits = [key for key, profile in self.profiles.items() if sources and sources <=
                    {s.casefold() for s in profile['sources']}]
            if len(hits) == 1:
                name = hits[0]
        if name is None:
            return parts, 0
        if name not in self.profiles:
            raise ValueError('Unknown mod profile in the selected stock library.')
        profile = self.profiles[name]
        parts = profile['parts'] if parts is None else parts
        if not isinstance(parts, list):
            raise ValueError('Select outfit draws as a list.')
        stock = profile['stock'] if include else []
        return parts + stock, len(stock)

    def render_model(self, parts, camera, *, checkpoint=None, versions_out=None, fit=None, layers=None):
        # Reuse the geometry already decoded to fit the shared camera, within a
        # fixed per-frame budget. Larger outfits fall back to streaming draws.
        remaining_mesh_bytes = 64 * 1024 * 1024
        if not isinstance(parts, list) or not 1 <= len(parts) <= 256:
            raise ValueError('Select between one and 256 outfit draws.')
        bounds, draws, axes = [], [], set()
        geometry_start = perf_counter_ns()
        scene = self.slider_scene
        if (fit is not None and scene is not None and scene.parts == parts and scene.layers == (layers or {})
                and versions_out is not None and self.current(scene.versions)):
            for path, version in scene.versions.items():
                if versions_out.setdefault(path, version) != version:
                    raise ValueError('An outfit asset changed while rendering.')

            def adjusted():
                for source, resources, mesh, material, cutoff in scene.draws:
                    if checkpoint is not None:
                        checkpoint()
                    self.require_enabled()
                    yield fit.apply(source, resources, mesh), material, cutoff

            draw_start = perf_counter_ns()
            pixels = self.renderer.render_parts(adjusted(), *scene.frame, material_set=scene, **camera)
            return pixels, {**scene.info, 'rest_scene_hit': True,
                            'frame_build_ms': {'geometry': round((draw_start - geometry_start) / 1e6, 3),
                                               'fit_draw_readback_encode': round((perf_counter_ns()-draw_start)/1e6, 3)}}
        self.slider_scene = scene = None
        triangles = 0
        # First read just geometry to frame the outfit. Stream the material sets through
        # the second pass so large 4K maps from every part never accumulate in memory.
        for part in parts:
            if checkpoint is not None:
                checkpoint()
            if not isinstance(part, dict) or not isinstance(part.get('source'), str) or part.keys() - PART_FIELDS.keys():
                raise ValueError('Each outfit draw needs a source and supported mesh/material fields.')
            resources = {k: part[k] for k in MESH_FIELDS if k != 'source' and k in part}
            maps = {k: part[k] for k in MATERIAL_FIELDS if k in part}
            versions = {}
            folder, local = self.asset_location(part['source'])
            mesh = load_mesh(folder, local, versions=versions, **resources)
            axes.add(mesh.up_axis)
            bounds.append((mesh.minimum, mesh.maximum))
            triangles += mesh.indices.size // 3
            mesh_bytes = sum(array.nbytes for array in
                             (mesh.indices, mesh.positions, mesh.uv, mesh.normals, mesh.tangents)
                             if array is not None)
            retained = mesh if mesh_bytes <= remaining_mesh_bytes else None
            if retained is not None:
                remaining_mesh_bytes -= mesh_bytes
            draws.append((part['source'], resources, maps, versions, retained))
        if len(axes) > 1 and 'up_axis' not in camera:
            raise ValueError('Specify a common up_axis for mixed source layouts in the same coordinate system.')
        geometry_ns = perf_counter_ns() - geometry_start
        preparation_ns = 0
        if fit is not None and versions_out is not None and all(d[-1] is not None for d in draws):
            scene = SliderScene(parts, layers)
            scene.versions.update(versions_out)

        def loaded():
            nonlocal preparation_ns, scene
            for source, resources, maps, versions, retained in draws:
                prepare_start = perf_counter_ns()
                if checkpoint is not None:
                    checkpoint()
                self.require_enabled()
                if not assets_current(self.asset_location(source)[0], versions):
                    raise ValueError('An outfit mesh changed while rendering.')
                prepared = (retained, versions) if retained is not None else None
                overlays = (layers or {}).get(maps.get('texture'))
                mesh, material = self.mesh_and_texture(source, resources, maps, prepared=prepared, overlays=overlays)
                if getattr(self, 'menu_faces', False):
                    from menu_faces import apply
                    mesh = apply(source, mesh)
                if scene is not None:
                    if scene.append(source, resources, mesh, material, maps.get('alpha_cutoff', 0)):
                        scene.versions.update(self.asset[3])
                    else:
                        scene = None
                # Keep the neutral camera bounds so that changing a slider cannot
                # disguise a detached face or shift the untouched stock geometry.
                if fit is not None:
                    mesh = fit.apply(source, resources, mesh)
                if versions_out is not None:
                    for path, version in self.asset[3].items():
                        if versions_out.setdefault(path, version) != version:
                            raise ValueError('An outfit asset changed while rendering.')
                preparation_ns += perf_counter_ns() - prepare_start
                yield mesh, material, maps.get('alpha_cutoff', 0)
        low = tuple(min(b[0][i] for b in bounds) for i in range(3))
        high = tuple(max(b[1][i] for b in bounds) for i in range(3))
        render_start = perf_counter_ns()
        frame = low, high, axes.pop()
        pixels = self.renderer.render_parts(loaded(), *frame, **camera)
        render_ns = perf_counter_ns() - render_start - preparation_ns
        info = {'draws': len(draws), 'triangles': triangles,
                'bounds': [list(map(float, low)), list(map(float, high))]}
        if scene is not None:
            scene.frame, scene.info = frame, info
            self.slider_scene = scene
        return pixels, {**info, 'frame_build_ms': {'geometry': round(geometry_ns / 1e6, 3),
                                                   'draw_asset_preparation': round(preparation_ns / 1e6, 3),
                                                   'render_readback_encode': round(render_ns / 1e6, 3)}}


def dispatch(viewer, request):
    if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or not isinstance(request.get('method'), str):
        return {'error': {'code': -32600, 'message': 'Invalid Request'}}
    if 'id' not in request:
        return None
    method = request['method']
    params = request.get('params', {})
    if not isinstance(params, dict):
        return {'error': {'code': -32602, 'message': 'Invalid params'}}
    if method == 'initialize':
        version = params.get('protocolVersion')
        return {'result': {
            'protocolVersion': version if version in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            'capabilities': {'tools': {}},
            'serverInfo': {'name': 'zzmi-mesh-viewer', 'version': '2.1.0'},
        }}
    if method == 'ping':
        return {'result': {}}
    if method == 'tools/list':
        return {'result': {'tools': TOOLS}}
    if method == 'tools/call':
        return {'result': viewer.call(params)}
    return {'error': {'code': -32601, 'message': 'Method not found'}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets-dir', type=Path, required=True, help='Dedicated directory of local mesh assets')
    parser.add_argument('--render-scene', type=Path, help='Render one local JSON outfit description and exit')
    parser.add_argument('--output', type=Path, help='Destination PNG for --render-scene')
    parser.add_argument('--stock-dir', type=Path, help='Prepared stock cache (defaults to stock beside the viewer)')
    parser.add_argument('--clip-manifest', type=Path, help='Prepared offline clip for inspect_clip and render_clip_frame')
    parser.add_argument('--mod', help='Render one prepared mod by name')
    parser.add_argument('--diagnose', action='store_true', help='Check all prepared mods, or one selected with --mod')
    parser.add_argument('--report', type=Path, help='Write the diagnostic JSON report to this file')
    args = parser.parse_args()
    directory = args.assets_dir.resolve()
    if not directory.is_dir():
        parser.error('--assets-dir must be an existing directory')
    if args.mod and args.render_scene:
        parser.error('Select a mod or a scene.')
    stock_dir = args.stock_dir or Path(__file__).resolve().parent / 'stock'
    if args.stock_dir is None and not (stock_dir / 'library.json').is_file():
        stock_dir = None
    if args.diagnose:
        if args.render_scene or args.output:
            parser.error('Use --report to save diagnostics.')
        viewer = MeshViewer(directory, single_render=True, stock_dir=stock_dir)
        try:
            report = viewer.diagnostics(args.mod)
        except ValueError as exc:
            parser.error(str(exc))
        output = json.dumps(report, indent=2)
        if args.report:
            args.report.write_text(output, encoding='utf-8')
            print(json.dumps(report['status_counts']))
        else:
            print(output)
        return int(bool(report['status_counts'].get('error')))
    if args.report:
        parser.error('--report requires --diagnose')
    if bool(args.render_scene or args.mod) != bool(args.output):
        parser.error('Specify a scene or mod and a PNG output together.')
    if args.render_scene is not None or args.mod:
        if args.output.suffix.lower() != '.png':
            parser.error('Choose a .png output file.')
        scene = {'mod': args.mod}
        if args.render_scene is not None:
            with args.render_scene.open(encoding='utf-8-sig') as stream:
                scene = json.load(stream)
        viewer = MeshViewer(directory, single_render=True, stock_dir=stock_dir)
        result = viewer.call({'name': 'render_model', 'arguments': scene})
        if result.get('isError'):
            parser.error(result['content'][0]['text'])
        args.output.write_bytes(base64.b64decode(result['content'][1]['data']))
        print(result['content'][0]['text'])
        return
    viewer = MeshViewer(directory, stock_dir=stock_dir, clip_manifest=args.clip_manifest)
    for line in sys.stdin.buffer:
        try:
            request = json.loads(line.decode('utf-8'))
        except (UnicodeError, ValueError):
            request_id = None
            response = {'error': {'code': -32700, 'message': 'Parse error'}}
        else:
            request_id = request.get('id') if isinstance(request, dict) else None
            response = dispatch(viewer, request)
        if response is not None:
            print(json.dumps({'jsonrpc': '2.0', 'id': request_id, **response}), flush=True)


if __name__ == '__main__':
    sys.exit(main())
