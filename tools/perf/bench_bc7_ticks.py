"""Measure frame-paced D3D11.2 tile uploads for explicit, single-mip BC7 DDS.

Run each budget in a new process. For a burst control, set --budget-mib above
the total packed size and --map-pages above the total virtual page count.
Use bench_bc7_tiles.py --mode prepare once, then
pass that pack and the same ordered DDS files here. Pack reads run before the
first idle tick. Each tick grows the physical tile pools, uploads the next
pages and waits for GPU completion. Finished texture views are held and sampled
together. This measures texture readiness in an otherwise idle GPU process.
"""
import argparse
from contextlib import ExitStack
import ctypes as c
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from statistics import median
import sys
from time import perf_counter, sleep

import bench_bc7_tiles as gpu


MIB = 1024 * 1024


@dataclass
class Job:
    dimensions: tuple
    payload: bytes
    ranges: list
    cursor: int = 0
    mapped: int = 0
    range_index: int = 0
    range_used: int = 0
    texture: object = None
    pool: object = None
    view: object = None

    @property
    def pages(self):
        return len(self.payload) // gpu.PAGE


class Uploader:
    def __init__(self, stack, dev, ctx):
        self.stack = stack
        self.dev = dev
        self.remap = gpu.method(ctx, 134, gpu.HRESULT, gpu.P, gpu.U, gpu.P, gpu.P,
                                gpu.P, gpu.U, gpu.P, gpu.P, gpu.P, gpu.U)
        self.update = gpu.method(ctx, 137, None, gpu.P, gpu.P, gpu.P, gpu.P, gpu.U)
        self.resize = gpu.method(ctx, 138, gpu.HRESULT, gpu.P, c.c_uint64)
        self.barrier = gpu.method(ctx, 139, None, gpu.P, gpu.P)

    def upload(self, job, count):
        start = job.cursor
        end = start + count
        width, height, _ = job.dimensions
        if not start:
            job.texture = gpu.texture(self.stack, self.dev, job.dimensions, tiled=True)
            gpu.check_tiling(self.dev, job.texture, width, height)
            desc = gpu.Buffer(end * gpu.PAGE, 0, 0, 0, 0x20000, 0)
            job.pool = gpu.create(self.stack, self.dev, 3, [gpu.P, gpu.P], gpu.ref(desc), None)
        else:
            gpu.check(self.resize(job.pool, end * gpu.PAGE))

        # Consecutive unique physical pages initially occupy the first virtual
        # tiles so UpdateTiles can address them. The final map supplies aliases.
        tiles_per_row = width // gpu.EDGE
        origin = (gpu.U * 4)(start % tiles_per_row, start // tiles_per_row, 0, 0)
        region = gpu.Region(count, 0, 0, 0, 0)
        gpu.check(self.remap(job.texture, 1, gpu.ref(origin), gpu.ref(region), job.pool, 1,
                             None, gpu.ref(gpu.U(start)), gpu.ref(gpu.U(count)), 0))
        source = c.cast(c.c_char_p(job.payload), gpu.P).value + start * gpu.PAGE
        self.update(job.texture, gpu.ref(origin), gpu.ref(region), source, 0)
        job.cursor = end
        if end == job.pages:
            self.barrier(job.texture, job.texture)

    def finalize(self, job, count):
        width, height, _ = job.dimensions
        flags, offsets, counts = job.ranges
        cursor = job.mapped
        rows = []
        remaining = count
        while remaining:
            i = job.range_index
            take = min(counts[i] - job.range_used, remaining)
            # In a repeated range (flag 4), every virtual page uses the same offset.
            offset = offsets[i] if flags[i] == 4 else offsets[i] + job.range_used
            rows.append((flags[i], offset, take))
            remaining -= take
            job.range_used += take
            if job.range_used == counts[i]:
                job.range_index += 1
                job.range_used = 0
        arrays = [(gpu.U * len(rows))(*column) for column in zip(*rows)]
        tiles_per_row = width // gpu.EDGE
        origin = (gpu.U * 4)(cursor % tiles_per_row, cursor // tiles_per_row, 0, 0)
        region = gpu.Region(count, 0, 0, 0, 0)
        gpu.check(self.remap(job.texture, 1, gpu.ref(origin), gpu.ref(region), job.pool,
                             len(rows), *arrays, 0))
        job.mapped += count
        if job.mapped == width * height // gpu.PAGE:
            self.barrier(job.texture, job.texture)
            job.view = gpu.create(self.stack, self.dev, 7, [gpu.P, gpu.P], job.texture, None)


def snapshot(memory):
    return {luid: dict(local=local, nonlocal_bytes=shared)
            for _, luid, local, _, shared, _ in memory.sample()}


def benchmark(files, pack, budget_mib, map_pages, hz):
    sys.path.insert(0, str(Path(gpu.__file__).resolve().parents[1] / 'ZZMIViewer'))
    from gpu_memory import ProcessMemory

    period = 1 / hz
    result = dict(budget_mib=budget_mib, map_pages=map_pages, hz=hz, files=[], ticks=[], samples={})
    with ExitStack() as stack:
        dev, ctx, result['tiled_tier'] = gpu.device(stack)
        event = gpu.create(stack, dev, 24, [gpu.P], gpu.ref((gpu.U * 2)(0, 0)))
        sample = gpu.sampler(stack, dev, ctx, event)
        memory = stack.enter_context(ProcessMemory(os.getpid()))
        gpu.fence(ctx, event)
        result['samples']['baseline'] = snapshot(memory)
        start = perf_counter()
        packed, result['files'] = gpu.read_pack(files, pack)
        jobs = [Job(dimensions, payload, ranges) for dimensions, _, (payload, ranges, _) in packed]
        result['pack_read_ms'] = (perf_counter() - start) * 1000

        with ExitStack() as allocations:
            uploader = Uploader(allocations, dev, ctx)
            first_tick = perf_counter()
            index = slot = 0
            while index < len(jobs):
                target = first_tick + slot * period
                sleep_time = target - perf_counter()
                if sleep_time > 0:
                    sleep(sleep_time)
                start = perf_counter()
                remaining = budget_mib * MIB // gpu.PAGE
                mappings = map_pages
                sent = 0
                while index < len(jobs):
                    job = jobs[index]
                    pages = min(remaining, job.pages - job.cursor)
                    if pages:
                        uploader.upload(job, pages)
                        sent += pages * gpu.PAGE
                        remaining -= pages
                    if job.cursor != job.pages or not mappings:
                        break
                    width, height, _ = job.dimensions
                    count = min(mappings, width * height // gpu.PAGE - job.mapped)
                    uploader.finalize(job, count)
                    mappings -= count
                    if not job.view:
                        break
                    index += 1
                gpu.fence(ctx, event)
                end = perf_counter()
                result['ticks'].append(dict(slot=slot, bytes=sent, remapped_pages=map_pages - mappings, ready_views=index,
                                            start_ms=(start - first_tick) * 1000,
                                            upload_to_fence_ms=(end - start) * 1000,
                                            memory=snapshot(memory)))
                # A late tick never runs a catch-up burst.
                slot = max(slot + 1, math.ceil((perf_counter() - first_tick) / period))
            result['first_tick_to_ready_ms'] = (end - first_tick) * 1000
            resources = [(j.texture, j.view) for j in jobs]
            result['first_sample_ms'] = sample(resources)
            result['ready_sample_ms'] = [sample(resources) for _ in range(20)]
            sleep(.15)
            result['samples']['held'] = snapshot(memory)
            for path, record, job in zip(files, result['files'], jobs, strict=True):
                raw = path.read_bytes()
                if gpu.describe(raw) != job.dimensions or sha256(raw).hexdigest() != record['source_sha256']:
                    raise ValueError(f'The pack does not match {path.name}.')
                record['readback_sha256'] = gpu.verify(dev, ctx, job.dimensions, raw, job.texture)
                record['verified_bytes'] = len(raw) - gpu.HEADER
        gpu.fence(ctx, event)
        sleep(.15)
        result['samples']['released'] = snapshot(memory)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', type=Path, nargs='+')
    parser.add_argument('--pack', type=Path, required=True)
    parser.add_argument('--budget-mib', type=int, required=True)
    parser.add_argument('--map-pages', type=int, default=128,
                        help='Maximum final virtual tile mappings per tick (default 128).')
    parser.add_argument('--hz', type=int, default=60)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if os.name != 'nt' or not 1 <= args.budget_mib <= 4096 or not 1 <= args.hz <= 1000 or args.map_pages < 1:
        parser.error('Use Windows, 1–4096 MiB, at least one map page and 1–1000 Hz.')
    if args.report.exists() or not args.report.parent.is_dir():
        parser.error('Choose a new report in an existing directory.')
    for path in args.files:
        if path.suffix.lower() != '.dds' or not path.is_file() or path.stat().st_size > gpu.HEADER + 16384**2:
            parser.error(f'Expected a single-level BC7 DDS file: {path}')
    result = benchmark(args.files, args.pack, args.budget_mib, args.map_pages, args.hz)
    with args.report.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2)
    worst = max(row['upload_to_fence_ms'] for row in result['ticks'])
    print(f"{len(result['ticks'])} ticks, worst {worst:.3f} ms, "
          f"ready in {result['first_tick_to_ready_ms']:.2f} ms, "
          f"ready sample median {median(result['ready_sample_ms']):.3f} ms.")


if __name__ == '__main__':
    main()
