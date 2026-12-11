"""Launch the offline viewer or measure a repeatable sequence of outfit switches."""
import argparse
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
import math
import os

from PIL import Image, ImageChops, ImageStat


def run_route(args):
    from gpu_memory import ProcessMemory
    with (ProcessMemory(os.getpid()) if getattr(args, 'gpu_memory', False) else nullcontext()) as memory:
        return measure_route(args, memory)


def measure_route(args, memory):
    from gpu_memory import SelectionSamples, summarize
    from server import MeshViewer
    from switcher import Switcher, measure_selection
    from route_stats import summarize_route

    viewer = MeshViewer(args.assets_dir.resolve(), stock_dir=args.stock_dir.resolve(), single_render=True)
    switcher = Switcher(viewer)
    records = []
    previous = {}
    if args.route_file:
        route = json.loads(args.route_file.read_text(encoding='utf-8-sig'))
        if not isinstance(route, list) or not route:
            raise ValueError('A route must be a nonempty array of steps.')
    else:
        route = args.step
    for index, item in enumerate(route, 1):
        options = {}
        if isinstance(item, dict):
            if item.keys() - {'step', 'options'}:
                raise ValueError(f'Unrecognized fields in step {index}.')
            options = item.get('options', {})
            item = item.get('step')
        if not isinstance(item, str) or not isinstance(options, dict) or any(
                type(v) not in (int, float) or not math.isfinite(v) for v in options.values()):
            raise ValueError(f'Invalid step or control values at position {index}.')
        step = item
        kind, sep, label = step.partition(':')
        if not sep or kind not in ('stock', 'mod') or label not in switcher.labels:
            raise ValueError(f'Unknown switch step {step!r}. Use mod:PROFILE or stock:PROFILE.')
        if args.fresh:
            switcher.frames.clear()
        if kind == 'mod' and not switcher.has_mod(label):
            raise ValueError(f'{label} only has a stock view.')
        with (SelectionSamples(memory) if memory else nullcontext()) as samples:
            png, info = measure_selection(switcher, label, kind == 'stock', args.size, args.yaw, options)
        if samples:
            info['gpu_memory'] = summarize(samples.rows, memory.frequency)
        name = f'{index:03d}.png'
        with Image.open(BytesIO(png)) as image:
            rgb = image.convert('RGB')
        digest = sha256(rgb.tobytes()).hexdigest()
        state = (step, tuple(sorted(options.items())))
        record = {**info, 'step': step, 'options': options, 'pixel_sha256': digest,
                  'matches_previous_visit': previous[state] == digest if state in previous else None}
        previous[state] = digest
        if args.frames_dir:
            args.frames_dir.mkdir(parents=True, exist_ok=True)
            (args.frames_dir / name).write_bytes(png)
        if args.reference_dir:
            with Image.open(args.reference_dir / name) as ref:
                if ref.size != rgb.size:
                    raise ValueError(f'Reference {name} has a different viewport size.')
                diff = ImageChops.difference(rgb, ref.convert('RGB'))
            record['reference'] = {'file': name, 'identical': diff.getbbox() is None,
                                   'mean_abs_error_rgb': ImageStat.Stat(diff).mean}
        records.append(record)
    result = {'metric': 'selection to complete PNG on the offline renderer',
            'frame_cache_enabled': not args.fresh, 'size': args.size, 'yaw': args.yaw,
            'profiles': len(switcher.labels), 'summary': summarize_route(records, 1000 / 60), 'steps': records}
    if memory:
        result['gpu_memory_source'] = {'pid': memory.pid, 'qpc_frequency': memory.frequency,
                                       'physical_node': 0, 'unavailable_adapters': memory.unavailable,
                                       'metric': 'sampled process WDDM local/nonlocal usage by adapter LUID'}
    return result


def main():
    home = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
    config_path = home / 'viewer.local.json'
    config = json.loads(config_path.read_text(encoding='utf-8-sig')) if config_path.is_file() else {}
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--assets-dir', type=Path)
    parser.add_argument('--stock-dir', type=Path)
    route = parser.add_mutually_exclusive_group()
    route.add_argument('--step', action='append', help='Repeat with mod:PROFILE or stock:PROFILE.')
    route.add_argument('--route-file', type=Path, help='JSON array of steps and optional per-mod control values.')
    parser.add_argument('--report', type=Path)
    parser.add_argument('--frames-dir', type=Path)
    parser.add_argument('--reference-dir', type=Path, help='Compare matching 001.png, 002.png, etc.')
    parser.add_argument('--size', type=int, default=512)
    parser.add_argument('--yaw', type=float, default=12)
    parser.add_argument('--fresh', action='store_true', help='Bypass the completed-image cache on every step.')
    parser.add_argument('--gpu-memory', action='store_true', help='Sample process GPU memory during each Windows route step.')
    args, gui_args = parser.parse_known_args()
    for field in ('assets_dir', 'stock_dir'):
        if getattr(args, field) is None and config.get(field):
            setattr(args, field, home / config[field])
    if args.stock_dir is None and (home / 'library/library.json').is_file():
        args.stock_dir = home / 'library'
    if not (args.step or args.route_file):
        if args.gpu_memory:
            parser.error('--gpu-memory requires a switch route.')
        from browse_models import main as browse
        sys.argv = [sys.argv[0], *gui_args]
        for key in ('assets_dir', 'stock_dir'):
            if getattr(args, key):
                sys.argv.extend(['--'+key.replace('_','-'), str(getattr(args, key))])
        return browse()
    if gui_args or not args.assets_dir or not args.stock_dir or not args.report:
        parser.error('A route requires an assets folder, stock library and --report.')
    args.report.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = run_route(args)
    except Exception as exc:
        args.report.write_text(json.dumps({'error': str(exc)}, indent=2), encoding='utf-8')
        return 2
    args.report.write_text(json.dumps(result, indent=2), encoding='utf-8')
    return int(any(s['matches_previous_visit'] is False or not s.get('reference', {}).get('identical', True)
                   for s in result['steps']))


if __name__ == '__main__':
    raise SystemExit(main())
