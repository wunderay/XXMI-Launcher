"""Offline, read-only outfit selection for a prepared MeshViewer library."""
from collections import OrderedDict, defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from hashlib import sha256
import re
from threading import Event
from time import perf_counter

from geometry import MAX_TEXT_BYTES, read_asset
from render import Renderer
from stock_profiles import initial_variables, mod_draws, parse_ini, value

MAPS = (('texture', 'diffuse'), ('normal_map', 'normalmap'),
        ('light_map', 'lightmap'), ('material_map', 'materialmap'))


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


def selected_parts(root, model, entries, shared, variables):
    """Rebuild replacements and texture redirects together for one INI state."""
    from prepare_stock import slot_overrides

    slots = model['slots']
    draws, covered, issues = [], set(), []
    for path, ini in entries:
        parts, replaced = mod_draws(root, path, ini, slots, issues, shared_textures=shared,
                                    variables=variables.get(path))
        draws.extend(parts)
        covered.update(replaced)
    if issues:
        raise ValueError('Unsupported option state. ' + issues[0]['detail'])
    redirects = slot_overrides(entries, slots, root, shared_textures=shared, variables=variables)
    stock, materials = [], {}
    for slot, original in zip(model['part_slots'], model['parts'], strict=True):
        slot = tuple(slot)
        part = original.copy()
        for field, role in MAPS:
            if (*slot, role) in redirects:
                part[field] = redirects[*slot, role]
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
                for field, path in fallback.items():
                    part.setdefault(field, path)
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
        return tuple(option for path, ini in entries for option in
                     cycle_options(path.relative_to(self.viewer.directory).as_posix(), ini, model['slots']))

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
                for name, selected in (options or {}).items():
                    control = allowed.get(name)
                    if not control or selected not in control.values:
                        raise ValueError('Unknown outfit option or unsupported value.')
                    variables[viewer.directory / control.source][control.variable] = selected
                parts, count = selected_parts(viewer.directory, model, entries, shared, variables)
            else:
                parts, count = viewer.complete_model({'mod': label})
        checkpoint()
        if viewer.renderer is None:
            viewer.renderer = Renderer()
        camera = dict(size=size, yaw=yaw, pitch=4, up_axis='z')
        if as_image:
            camera['as_image'] = True
        pixels, info = viewer.render_model(parts, camera, checkpoint=checkpoint, versions_out=versions)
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
    return {**asdict(option), 'id': option.id}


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
        self.pool.shutdown(wait=True, cancel_futures=True)
