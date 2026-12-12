"""Offline, read-only outfit selection for a prepared MeshViewer library."""
from collections import OrderedDict, defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from hashlib import sha256
import re
from threading import Event
from time import perf_counter

import body_fit
from geometry import MAX_TEXT_BYTES, read_asset
from render import Renderer
from stock_profiles import commands, initial_variables, mod_draws, parse_ini, value

MAPS = (('texture', 'diffuse'), ('normal_map', 'normalmap'),
        ('light_map', 'lightmap'), ('material_map', 'materialmap'))
LAYER_PASSES = {
    'Body': 'a4f6968bb9699d5eaad3f1eda9f4772d30e19fc884a8920fcbf48c5ce24d40bb',
    'Face': '8e081371a4c12db1594e3716776f076e93593b0ea3c0f4247b4a435a9bd722ca',
    'Hair': 'd100a7d190cecf8700a1cf33a1f5c83dbfc5a51d9de57f3d0710bd237a76c7b7',
}
STOCKING_PASS = '6ae1bbd8b850720af137b809bfb080fee5e0d89f33560e60bfeb6a1474654258'
SILK_PASS = '7cb150c871944695384666d3c59b81d17a331e8ea42b4846c4b7d51a811f8bdd'
SUIT_PASS = 'e762077f8c99a8cfea6da2fbba9ef473db52b40a1950bec3a3578869be05fbfe'
SATIN_PASS = '07d38635a3cf92ff030245dff4b1f59d9e1c338403b954692edc23608b68ed9d'


@dataclass(frozen=True)
class Option:
    source: str
    variable: str
    key: str
    values: tuple
    default: float

    @property
    def id(self):
        return self.source + '|' + self.variable


def cycle_options(source, ini, slots):
    """Only expose local, single-variable cycles read by a static draw condition."""
    pending = [k for k, lines in ini.items() if k.startswith('textureoverride')
               and value(lines, 'hash').casefold() in slots]
    layered = 'resourceyanagibodyvirtualdiffuse' in ini
    if layered:
        pending.extend('customshader' + part.lower() for part in LAYER_PASSES)
    visited, used = set(), set()
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        for line in ini.get(name, ()):
            line = line.casefold()
            if line.startswith(('if ', 'else if ', 'elif ')):
                used.update(re.findall(r'\$[\w\\]+', line))
            key, _, target = line.partition('=')
            if key.strip() == 'run' and target.strip().startswith('commandlist'):
                pending.append(target.strip())
    defaults = initial_variables(ini)
    offered = set()
    if 'commandlistevlayerunderbody' in ini and 'textureoverride0evelyn3333blend' in ini:
        for section, label in (('top','Top'), ('waist','Belt'), ('gloves','Gloves'),
                               ('boots','Boots'), ('stocking','Legwear')):
            lines = ini.get('keyevoutfit' + section, ())
            target = 'commandlistevoutfit' + section
            if value(lines,'run').casefold() == target and target in ini:
                variable = '$ev_draw_' + section
                offered.add(variable)
                yield Option(source, variable, value(lines, 'key'), (0., 1.), 0.)

    # Paired glasses/veil switches assign individual values rather than a CSV cycle.
    if layered and '$clothes' in used:
        variants = {float(m[1]) for section, lines in ini.items() if section.startswith('key')
                    for line in lines if (m := re.fullmatch(r'\$clothes\s*=\s*(\d+)', line, re.I))}
        if len(variants) > 1:
            offered.add('$clothes')
            yield Option(source, '$clothes', 'Glasses / veil', tuple(sorted(variants)), defaults.get('$clothes', 1))
    for name, lines in ini.items():
        if not name.startswith('key') or value(lines, 'type').casefold() != 'cycle':
            continue
        assignments = [line.split('=', 1) for line in lines if line.startswith('$') and '=' in line]
        changing = [(key.strip().casefold(), rhs) for key, rhs in assignments if ',' in rhs.rstrip(', ')]
        if len(changing) != 1:
            continue
        variable, rhs = changing[0]
        if variable not in used or variable in offered or '\\' in variable:
            continue
        tokens = [v.strip() for v in rhs.rstrip(', ').split(',')]
        if not all(re.fullmatch(r'-?\d+(?:\.\d+)?', v) for v in tokens):
            continue
        values = tuple(dict.fromkeys(map(float, tokens)))
        if len(values) < 2:
            continue
        offered.add(variable)
        yield Option(source, variable, value(lines, 'key'), values, defaults.get(variable, 0))


def read_profile(viewer, profile, versions):
    """Use the same bounded reads and source receipts as geometry diagnostics."""
    root = viewer.directory
    entries, shared = [], {}
    for source in profile['sources']:
        data = read_asset(root, source, {'.ini'}, MAX_TEXT_BYTES, versions)
        digest = profile.get('source_hashes', {}).get(source)
        if digest and digest != sha256(data).hexdigest():
            raise ValueError('This profile changed. Rebuild the prepared library to refresh its bindings.')
        path = root / source
        namespace, ini = parse_ini(data.decode('utf-8-sig', errors='replace'))
        entries.append((path, ini))
        if not namespace:
            continue
        for name, lines in ini.items():
            if not name.startswith('resource') or len(lines) != 1:
                continue
            filename = value(lines, 'filename').strip('"').replace('\\', '/')
            if not filename:
                continue
            asset = (path.parent / filename).resolve()
            key = 'resource\\' + namespace + '\\' + name[8:]
            shared[key] = (asset, path) if key not in shared and asset.is_relative_to(root) else None
    return entries, shared


def virtual_diffuses(root, entries, variables, versions):
    """Resolve the fixed, ordered texture loads of the supported virtual diffuse passes."""
    result = {}
    for path, ini in entries:
        if 'resourceyanagibodyvirtualdiffuse' not in ini:
            continue
        for component, digest in LAYER_PASSES.items():
            name = 'customshader' + component.lower()
            source = body_fit._local(root, path.parent, value(ini.get(name, ()), 'cs'))
            actual = sha256(read_asset(root, source, {'.hlsl'}, MAX_TEXT_BYTES, versions)).hexdigest()
            masked = component == 'Body' and actual in (STOCKING_PASS, SATIN_PASS, SUIT_PASS, SILK_PASS)
            satin = actual in (SATIN_PASS, SUIT_PASS, SILK_PASS) and component in ('Body', 'Hair')
            if actual != digest and not masked and not satin:
                raise ValueError(f'Unsupported virtual {component} diffuse shader.')
            state = {'vars': initial_variables(ini, variables.get(path))}
            if component in ('Body', 'Hair') and state['vars'].get('$outfit') == 2:
                # Older outfit keys swapped both accessories. Arm stockings now have a separate choice.
                for variable in (('$gloves',) if actual in (SUIT_PASS, SILK_PASS) else ('$sleeves', '$gloves')):
                    if state['vars'].get(variable) == 1:
                        state['vars'][variable] = 2
            list(commands(ini, name, state))
            layers = []
            for slot in range(40, 48):
                resource = state.get('cs-t' + str(slot))
                if resource and resource != 'null':
                    layers.append(body_fit._local(root, path.parent, value(ini.get(resource, ()), 'filename')))
            if not layers:
                raise ValueError(f'Missing base layer for {component}.')
            mode = int(state.get('x89', 0)) if masked and state.get('cs-t47') != 'null' else 0
            if satin and state['vars'].get('$yanagisatin', 0) > .5:
                # Bits 0-1 select the stocking mask or hair pass. Bit 2
                # identifies the final black palette layer on that pass.
                if component == 'Body' and state.get('cs-t47') == 'resourceyanagiboutfit2' and mode != 2:
                    mode += 4
                elif component == 'Hair' and state.get('cs-t45') == 'resourceyanagihoutfit2':
                    mode = 7
            if actual == SUIT_PASS and mode & 4:
                mode |= 8
            if actual == SILK_PASS and state['vars'].get('$yanagisatin', 0) > .5:
                # The new pass adjusts the first, sleeve and dark outfit textures individually.
                # The low nibble still describes just the final palette layer.
                mode |= 16 if component == 'Body' else 32
                if component == 'Body' and state.get('cs-t46') not in (None, 'null'):
                    sleeve = len(layers) - 1 - int(state.get('cs-t47') not in (None, 'null'))
                    mode |= sleeve << 6
            result[component] = tuple(layers), mode
    return result


def selected_parts(root, model, entries, shared, variables, *, layers=None, versions=None):
    """Rebuild replacements and texture redirects together for one INI state."""
    from prepare_stock import slot_overrides

    slots = model['slots']
    draws, covered, issues = [], set(), []
    for path, ini in entries:
        # Belle chooses the hair mesh during the blend override, before
        # evaluating the indexed draw. Replay only a matching live branch.
        if 'textureoverridebellebasehaira' in ini and 'aa9ffb85' in slots:
            blend = slots['aa9ffb85'].get('blend_vb')
            for section in ('bellebase', 'bellebase2', 'bellehat', 'belleears'):
                lines = ini.get('textureoverride' + section + 'hairblend', ())
                if blend and value(lines, 'hash').casefold() == blend.casefold():
                    selected = value(lines, '$basehair')
                    if selected in ('1', '2', '3', '4'):
                        variables = {**variables, path: {'$basehair': int(selected), **variables.get(path, {})}}
                    break
        parts, replaced = mod_draws(root, path, ini, slots, issues, shared_textures=shared,
                                    variables=variables.get(path))
        draws.extend(parts)
        covered.update(replaced)
    if issues:
        raise ValueError('Unsupported option state. ' + issues[0]['detail'])
    redirects = slot_overrides(entries, slots, root, shared_textures=shared, variables=variables)
    # The companion INI supplies the normal for the inherited passes.
    # Each explicit layer map remains authoritative on individual draws.
    if any('commandlistevlayerunderbody' in ini for _, ini in entries):
        for path, ini in entries:
            if 'resource0evelyn3333anormalmap' not in ini:
                continue
            for name, lines in ini.items():
                if not name.startswith('textureoverride0evelyn'):
                    continue
                component = slots.get(value(lines, 'hash').casefold(), {})
                start = value(lines, 'match_first_index')
                indices = component.get('object_indexes', ())
                if not start.isdecimal() or int(start) not in indices:
                    continue
                state = {'vars': initial_variables(ini, variables.get(path))}
                list(commands(ini, name, state))
                resource = state.get('ps-t4', '')
                if not resource:
                    resource = value(lines, 'resource\\zzmi\\normalmap').casefold().removeprefix('ref ').strip()
                if resource not in ('resource0evelyn0000anormalmap', 'resource0evelyn3333anormalmap'):
                    continue
                filename = value(ini.get(resource, ()), 'filename').strip('"')
                target = (path.parent / filename).resolve()
                if target.is_relative_to(root) and target.is_file() and target.suffix.casefold() == '.dds':
                    key = (component['component_name'], indices.index(int(start)), 'normalmap')
                    redirects.setdefault(key, target.relative_to(root).as_posix())
    stock, materials = [], {}
    virtual = virtual_diffuses(root, entries, variables, versions) if layers is not None else {}

    def bind_layers(slot, part):
        if slot[0] in virtual:
            sources, mode = virtual[slot[0]]
            part['texture'] = sources[0]
            part['auto_maps'] = False
            layers[sources[0]] = (sources[1:], mode)
            # The authored face pass explicitly clears the game's other maps.
            if slot[0] == 'Face':
                for key, _ in MAPS[1:]:
                    part.pop(key, None)

    for slot, original in zip(model['part_slots'], model['parts'], strict=True):
        slot = tuple(slot)
        part = original.copy()
        for field, role in MAPS:
            if (*slot, role) in redirects:
                part[field] = redirects[*slot, role]
        bind_layers(slot, part)
        materials[slot] = {field: part[field] for field, _ in MAPS if field in part}
        if slot not in covered:
            stock.append(part)
    for slot, part in draws:
        if 'uv_resource' in part:
            for field, role in MAPS:
                if (*slot, role) in redirects:
                    part.setdefault(field, redirects[*slot, role])
            if 'texture' not in part:
                fallback = materials.get(slot) or materials.get((slot[0], 0), {})
                # In this prepared Ellen library the second Body submesh
                # carries all 3,553 distinct hair UVs for the inherited draw.
                if (not fallback.get('texture') and slot[0] == 'Hair'
                        and part.get('position_resource', '').casefold() == 'resourced44a8015position'
                        and (part.get('first_index'), part.get('index_count')) == (547518, 12987)):
                    match = next((p for p in model['parts'] if p.get('source') ==
                                  '@stock/meshes/4fd12604954910a6/mesh.fmt' and p.get('index_count') == 24321), {})
                    fallback = {k: match[k] for k, _ in MAPS if k in match}
                for field, path in fallback.items():
                    part.setdefault(field, path)
            bind_layers(slot, part)
    return [part for _, part in draws] + stock, len(stock)


class Switcher:
    """Keep all OpenGL work on one worker. Cache only completed, current frames."""
    def __init__(self, viewer):
        self.viewer = viewer
        self.labels = sorted(viewer.profiles, key=lambda key: (self.model_id(key).casefold(), key.casefold()))
        self.frames = OrderedDict()

    def model_id(self, label):
        return self.viewer.profiles[label].get('model', label)

    def model(self, label):
        return self.viewer.models.get(self.model_id(label), {})

    def has_stock(self, label):
        model = self.model(label)
        return bool(model.get('complete') and model.get('parts'))

    def has_mod(self, label):
        profile = self.viewer.profiles[label]
        return bool(profile.get('sources') or profile.get('parts'))

    def options(self, label, *, entries=None):
        self.viewer.require_enabled()
        model = self.model(label)
        if not model.get('slots') or not self.has_stock(label):
            return ()
        if entries is None:
            entries, _ = read_profile(self.viewer, self.viewer.profiles[label], {})
        cycles = tuple(option for path, ini in entries for option in
                       cycle_options(path.relative_to(self.viewer.directory).as_posix(), ini, model['slots']))
        return cycles + tuple(Option('body', key, 'Body', (), default)
                              for key, default in body_fit.controls(entries).items())

    def render(self, label, stock=False, yaw=12, size=700, options=None, *, checkpoint=lambda: None, as_image=False):
        started = perf_counter()
        viewer = self.viewer
        viewer.require_enabled()
        checkpoint()
        if label not in viewer.profiles:
            raise ValueError('Unknown prepared outfit.')
        stock = stock or not self.has_mod(label)
        if stock and options:
            raise ValueError('Mod controls are unavailable for a stock outfit.')
        if options and (not isinstance(options, dict) or
                        any(not isinstance(k, str) or type(v) not in (float, int) for k, v in options.items())):
            raise ValueError('Use numeric values for outfit controls.')
        key = label, stock, yaw, size, tuple(sorted((options or {}).items())), as_image
        cached = self.frames.get(key)
        if cached and viewer.current(cached[2]):
            self.frames.move_to_end(key)
            checkpoint()
            pixels = cached[0].copy() if as_image else cached[0]
            return pixels, dict(cached[1], cache_hit=True, frame_build_ms={},
                                render_ms=round((perf_counter()-started)*1000, 2))
        profile, model = viewer.profiles[label], self.model(label)
        versions = {}
        controls = ()
        fit, layers = None, {}
        if stock:
            if not self.has_stock(label):
                raise ValueError('No complete stock model is available in this library.')
            parts = model['parts']
            if any(not part.get(field, '@stock/').startswith('@stock/')
                   for part in parts for field in ('source', *(name for name, _ in MAPS))):
                raise ValueError('A stock model cannot use mod assets.')
            count = len(parts)
        else:
            if any(item['severity'] == 'error' for item in profile.get('import_findings', ())):
                raise ValueError('The selected profile has import errors. Check the mod before previewing.')
            entries, shared = read_profile(viewer, profile, versions)
            controls = self.options(label, entries=entries)
            # Use the same evaluator on first display, after a cycle and on
            # reset. Prepared redirects may list an inactive branch first.
            if controls or options:
                allowed = {control.id: control for control in controls}
                variables = defaultdict(dict)
                # The grouped shape pass starts away from its .B rest target.
                has_shapes = any('customshadercomputeshapes' in ini for _, ini in entries)
                sliders = {c.id: c.default for c in controls if c.source == 'body' and has_shapes}
                for name, selected in (options or {}).items():
                    control = allowed.get(name)
                    if control and control.source == 'body':
                        sliders[name] = selected
                        continue
                    if not control or selected not in control.values:
                        raise ValueError('Unknown outfit option or unsupported value.')
                    variables[viewer.directory / control.source][control.variable] = selected
                selection = label, tuple((name, val) for name, val in key[4] if name not in sliders)
                scene = viewer.slider_scene
                if (sliders and scene is not None and getattr(scene, 'selection', None) == selection
                        and viewer.current(scene.versions)):
                    parts, count, layers = scene.parts, scene.stock_draws, scene.layers
                    versions.update(scene.versions)
                elif any(c.values for c in controls):
                    parts, count = selected_parts(viewer.directory, model, entries, shared, variables,
                                                  layers=layers, versions=versions)
                else:
                    parts, count = viewer.complete_model({'mod': label})
                if sliders:
                    fit = body_fit.FitFrame(viewer.directory, entries, sliders, versions, viewer.body_device())
            else:
                parts, count = viewer.complete_model({'mod': label})
        checkpoint()
        if viewer.renderer is None:
            viewer.renderer = Renderer()
        camera = dict(size=size, yaw=yaw, pitch=4, up_axis='z')
        if as_image:
            camera['as_image'] = True
        pixels, info = viewer.render_model(parts, camera, checkpoint=checkpoint, versions_out=versions,
                                           fit=fit, layers=layers)
        if fit is not None:
            if not fit.report:
                raise ValueError('No supported slider stream in the current outfit selection.')
            info['body_fit'] = fit.report
            if viewer.slider_scene is not None:
                viewer.slider_scene.selection = selection
                viewer.slider_scene.stock_draws = count
        if layers:
            info['virtual_diffuse_layers'] = {key: 1 + len(items) for key, (items, mode) in layers.items()}
        checkpoint()
        if not viewer.current(versions):
            raise ValueError('An outfit asset changed while rendering. Please retry.')
        info.update(label=label, stock=stock, stock_draws=count, cache_hit=False, controls=controls,
                    render_ms=round((perf_counter()-started)*1000, 2))
        # Pillow keeps RGB in four-byte pixels. Do not share writable images with the UI.
        cost = pixels.width * pixels.height * 4 if as_image else len(pixels)
        self.frames[key] = pixels.copy() if as_image else pixels, info, versions, cost
        self.frames.move_to_end(key)
        while len(self.frames) > 96 or sum(frame[3] for frame in self.frames.values()) > 64 * 1024**2:
            self.frames.popitem(last=False)
        return pixels, info


def describe_control(option):
    record = {**asdict(option), 'id': option.id}
    if option.source == 'body':
        record.update(minimum=0, maximum=1, continuous=True)
    return record


def measure_selection(switcher, label, stock, size, yaw, options):
    viewer = switcher.viewer
    before = getattr(viewer.renderer, 'upload_counts', {}).copy()
    start = perf_counter()
    png, info = switcher.render(label, stock=stock, size=size, yaw=yaw, options=options)
    elapsed = (perf_counter() - start) * 1000
    uploads = {key: count - before.get(key, 0) for key, count in viewer.renderer.upload_counts.items()}
    return png, {**info, 'controls': [describe_control(option) for option in info['controls']],
                 'gpu_uploads': uploads, 'complete_image_ms': round(elapsed, 3)}


class LatestPreview:
    """One GL worker, one queued request. Only the current ticket may publish."""
    def __init__(self, switcher):
        self.switcher = switcher
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.ticket = None
        self.cancelled = Event()

    def cancel(self):
        self.cancelled.set()
        if self.ticket is not None:
            self.ticket.cancel()
            self.ticket = None

    def submit(self, *args, **kwargs):
        self.cancel()
        self.cancelled = cancelled = Event()

        def checkpoint():
            if cancelled.is_set():
                raise CancelledError()

        self.ticket = self.pool.submit(self.switcher.render, *args, checkpoint=checkpoint, **kwargs)
        return self.ticket

    def take(self, ticket):
        if ticket is not self.ticket or not ticket.done():
            return None
        self.ticket = None
        return ticket.result()

    def close(self):
        self.cancel()
        if hasattr(self.switcher, 'viewer'):
            self.pool.submit(self.switcher.viewer.release_body_device)
        self.pool.shutdown(wait=True)
