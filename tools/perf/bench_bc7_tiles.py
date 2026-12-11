"""Offline D3D11.2 benchmark for explicit single-mip BC7 DDS files on Windows.

Run dense and tiled modes in separate processes. Both create fresh shader resource
views, fence uploads, exercise all prepared views in a compute pass, then read
back every BC7 block. Use prepare once to write an uncompressed tile pack. Packed mode reads only
that pack until timed sampling finishes, then verifies the original DDS files.
The compute pass measures ready texture access only, not model presentation.
"""
import argparse
from collections import Counter
from contextlib import ExitStack
import ctypes as c
from hashlib import sha256
from itertools import groupby
import json
import os
from pathlib import Path
from statistics import median
import struct
import sys
from time import perf_counter, sleep
import uuid
import zipfile


PAGE = 65536
EDGE = 256  # 64 rows of 64 BC7 blocks, with 16 bytes per 4x4 block
HEADER = 148
P, U, HRESULT, ref = c.c_void_p, c.c_uint32, c.c_long, c.byref


def fields(names):
    return [(name, U) for name in names.split()]


class Texture(c.Structure):
    _fields_ = fields('width height mips layers fmt samples quality usage bind access misc')


class Buffer(c.Structure):
    _fields_ = fields('width usage bind access misc stride')


class Mapped(c.Structure):
    _fields_ = [('data', P), *fields('pitch slice_pitch')]


class Region(c.Structure):
    _fields_ = fields('count box width') + [('height', c.c_ushort), ('depth', c.c_ushort)]


class Level(c.Structure):
    _fields_ = [('width', U), ('height', c.c_ushort), ('depth', c.c_ushort), ('start', U)]


def describe(raw):
    if len(raw) < HEADER:
        raise ValueError('Truncated DDS header.')
    header = struct.unpack_from('<37I', raw)
    height, width, fmt = header[3], header[4], header[32]
    if (raw[:4] != b'DDS ' or header[1] != 124 or header[19] != 32 or not header[20] & 4
            or raw[84:88] != b'DX10' or fmt not in (98, 99) or header[6] > 1 or header[7] > 1
            or header[28] & 0x200200 or header[33] != 3 or header[34] & 4 or header[35] != 1
            or not 0 < width <= 16384 or not 0 < height <= 16384 or width % EDGE or height % EDGE):
        raise ValueError('Expected a single-level 2D BC7 DDS with whole 256x256 tiles.')
    if len(raw) != HEADER + width * height:
        raise ValueError('DDS length does not match the BC7 dimensions.')
    return width, height, fmt


def plan(raw):
    width, height, _ = describe(raw)
    # Extract 2D tiles, not contiguous 64 KiB chunks from the DDS file.
    pages, offsets, constant = {}, [], Counter()
    pitch = width * 4
    for y in range(height // EDGE):
        for x in range(width // EDGE):
            start = HEADER + y * 64 * pitch + x * 1024
            page = b''.join(raw[p:p+1024] for p in range(start, start + 64 * pitch, pitch))
            if page == page[:16] * 4096:
                constant[page[:16]] += 1
            # Compare complete bytes even if two dictionary hashes collide.
            offsets.append(pages.setdefault(page, len(pages)))
    ranges = []
    for offset, group in groupby(offsets):
        count = sum(1 for _ in group)
        if count == 1 and ranges and ranges[-1][0] == 0 and ranges[-1][1] + ranges[-1][2] == offset:
            ranges[-1][2] += 1
        else:
            # D3D11_TILE_RANGE_REUSE_SINGLE_TILE applies to repeated consecutive offsets.
            ranges.append([4 if count > 1 else 0, offset, count])
    arrays = [(U * len(ranges))(*values) for values in zip(*ranges)]
    return b''.join(pages), arrays, dict(physical_tiles=len(pages), repeated_block_tiles=sum(constant.values()),
                                       distinct_repeated_blocks=len(constant), reuse_ranges=sum(r[0] == 4 for r in ranges))


def prepare_pack(files, pack):
    """Write ordinary stored ZIP entries, including checksums for the post-run source check."""
    start = perf_counter()
    records = []
    with zipfile.ZipFile(pack, 'x', compression=zipfile.ZIP_STORED) as archive:
        for i, file in enumerate(files):
            raw = file.read_bytes()
            width, height, fmt = describe(raw)
            payload, arrays, stats = plan(raw)
            records.append(dict(name=file.name, width=width, height=height, format=fmt,
                                source_sha256=sha256(raw).hexdigest(), ranges=list(zip(*arrays)), **stats))
            archive.writestr(f'{i}.pages', payload)
        archive.writestr('manifest.json', json.dumps(dict(version=1, files=records), separators=(',', ':')))
    return dict(mode='prepare', preparation_ms=(perf_counter()-start)*1000, pack_bytes=pack.stat().st_size,
                files=[{k: v for k, v in record.items() if k != 'ranges'} for record in records])


def validate_mapping(record):
    """Validate every API range in Python before converting to unsigned D3D11 arguments."""
    width, height, fmt, count = (record[k] for k in ('width', 'height', 'format', 'physical_tiles'))
    if (any(type(x) is not int for x in (width, height, fmt, count)) or fmt not in (98, 99)
            or not 0 < width <= 16384 or not 0 < height <= 16384 or width % EDGE or height % EDGE
            or not 0 < count <= width * height // PAGE):
        raise ValueError('Invalid prepared BC7 dimensions, format or tile count.')
    remaining = width * height // PAGE
    ranges = record['ranges']
    if not isinstance(ranges, list) or not 1 <= len(ranges) <= remaining:
        raise ValueError('Invalid tile range list.')
    used = set()
    for row in ranges:
        if not isinstance(row, list) or len(row) != 3 or not all(type(v) is int for v in row):
            raise ValueError('Malformed tile range.')
        flag, offset, length = row
        end = offset + (1 if flag == 4 else length)
        if flag not in (0, 4) or not 0 <= offset < end <= count or not 0 < length <= remaining:
            raise ValueError('Tile range exceeds the prepared pool or texture.')
        used.update(range(offset, end))
        remaining -= length
    if remaining or len(used) != count:
        raise ValueError('Missing virtual or unused physical tiles.')
    return (width, height, fmt), [(U * len(ranges))(*values) for values in zip(*ranges)]


def read_pack(files, pack):
    """Read only the prepared representation. ZipFile checks each stored entry's CRC on read."""
    jobs, records = [], []
    with zipfile.ZipFile(pack) as archive:
        expected = ['manifest.json', *(f'{i}.pages' for i in range(len(files)))]
        if (sorted(archive.namelist()) != sorted(expected)
                or any(entry.compress_type != zipfile.ZIP_STORED or entry.file_size != entry.compress_size
                       for entry in archive.infolist())
                or archive.getinfo('manifest.json').file_size > 16 * 1024**2):
            raise ValueError('Expected a stored BC7 tile pack matching the supplied inputs.')
        manifest = json.loads(archive.read('manifest.json'))
        if manifest['version'] != 1 or len(manifest['files']) != len(files):
            raise ValueError('Unsupported tile pack manifest.')
        for i, (file, record) in enumerate(zip(files, manifest['files'], strict=True)):
            if file.name != record['name']:
                raise ValueError('Supply the original DDS files in preparation order.')
            dims, arrays = validate_mapping(record)
            entry = archive.getinfo(f'{i}.pages')
            if entry.file_size != PAGE * record['physical_tiles']:
                raise ValueError('Prepared payload has the wrong size.')
            payload = archive.read(entry)
            if len(payload) != entry.file_size:
                raise ValueError('Truncated tile payload.')
            meta = dict(physical_tiles=record['physical_tiles'])
            jobs.append((dims, None, (payload, arrays, meta)))
            records.append(dict(name=file.name, width=dims[0], height=dims[1], format=dims[2],
                                tiles=dims[0]*dims[1]//PAGE, source_sha256=record['source_sha256'], **meta))
    return jobs, records


def method(obj, slot, result, *types):
    table = c.cast(obj, c.POINTER(c.POINTER(P))).contents
    invoke = c.WINFUNCTYPE(result, P, *types)(table[slot])
    return lambda *args: invoke(obj, *args)


def check(status):
    if status < 0:
        raise RuntimeError(f'Direct3D HRESULT 0x{status & 0xffffffff:08x}')


def own(stack, obj):
    stack.callback(method(obj, 2, U))  # IUnknown::Release
    return obj


def create(stack, obj, slot, types, *args):
    output = P()
    check(method(obj, slot, HRESULT, *types, P)(*args, ref(output)))
    return own(stack, output)


def device(stack):
    d, x = P(), P()
    factory = c.WinDLL('d3d11').D3D11CreateDevice
    factory.argtypes = [P, U, P, U, P, U, U, P, P, P]
    check(factory(None, 1, None, 0, None, 0, 7, ref(d), None, ref(x)))
    own(stack, d)
    own(stack, x)
    # QueryInterface for ID3D11Device2 and ID3D11DeviceContext2.
    dev = create(stack, d, 0, [P], uuid.UUID('9d06dffa-d1e5-4d07-83a8-1bb123f2f841').bytes_le)
    ctx = create(stack, x, 0, [P], uuid.UUID('420d5b32-b90c-4da4-bef0-359f6a24a83a').bytes_le)
    options = (U * 4)()
    check(method(dev, 33, HRESULT, U, P, U)(10, ref(options), 16))  # D3D11_OPTIONS1
    if not options[0]:
        raise RuntimeError('The selected hardware device has no tiled resource support.')
    return dev, ctx, options[0]


def texture(stack, dev, dimensions, tiled=False, staging=False):
    width, height, fmt = dimensions
    desc = Texture(width, height, 1, 1, fmt, 1, 0, 3 if staging else 0, 0 if staging else 8,
                   0x20000 if staging else 0, 0x40000 if tiled else 0)
    return create(stack, dev, 5, [P, P], ref(desc), None)


def check_tiling(dev, tex, width, height):
    count, levels = U(), U(1)
    shape, layout, packed = (U * 3)(), Level(), (U * 3)()
    method(dev, 52, None, P, P, P, P, P, U, P)(
        tex, ref(count), ref(packed), ref(shape), ref(levels), 0, ref(layout))
    actual = [count.value, *shape, layout.width, layout.height, layout.depth, layout.start]
    expected = [width * height // PAGE, EDGE, EDGE, 1, width // EDGE, height // EDGE, 1, 0]
    if actual != expected or levels.value != 1 or packed[0] & 0xff00:
        raise ValueError(f'Unsupported hardware tile layout {actual}')


def upload(stack, dev, ctx, dimensions, raw, packed):
    width, height, _ = dimensions
    tex = texture(stack, dev, dimensions, tiled=packed is not None)
    if packed is None:
        # UpdateSubresource with the original BC7 row pitch.
        method(ctx, 48, None, P, U, P, P, U, U)(
            tex, 0, None, c.cast(c.c_char_p(raw), P).value + HEADER, width * 4, width * height)
    else:
        check_tiling(dev, tex, width, height)
        payload, arrays, meta = packed
        desc = Buffer(len(payload), 0, 0, 0, 0x20000, 0)  # D3D11_RESOURCE_MISC_TILE_POOL
        pool = create(stack, dev, 3, [P, P], ref(desc), None)
        remap = method(ctx, 134, HRESULT, P, U, P, P, P, U, P, P, P, U)
        origin, region = (U * 4)(), Region(meta['physical_tiles'], 0, 0, 0, 0)
        check(remap(tex, 1, ref(origin), ref(region), pool, 1, None, ref(U(0)), ref(U(region.count)), 0))
        # UpdateTiles writes each physical tile once. Aliases are only exposed for reading.
        method(ctx, 137, None, P, P, P, P, U)(tex, ref(origin), ref(region), c.c_char_p(payload), 0)
        barrier = method(ctx, 139, None, P, P)
        barrier(tex, tex)
        region.count = width * height // PAGE
        check(remap(tex, 1, ref(origin), ref(region), pool, len(arrays[0]), *arrays, 0))
        barrier(tex, tex)
    return tex, create(stack, dev, 7, [P, P], tex, None)


def fence(ctx, event):
    method(ctx, 28, None, P)(event)  # End(D3D11_QUERY_EVENT)
    method(ctx, 111, None)()  # Flush
    done = method(ctx, 29, HRESULT, P, P, U, U)
    start = perf_counter()
    while True:
        status = done(event, None, 0, 0)
        check(status)
        if status == 0:
            return
        if perf_counter() - start > 15:
            raise RuntimeError('GPU event timeout.')
        sleep(0)


def verify(dev, ctx, dimensions, raw, tex):
    width, height, _ = dimensions
    with ExitStack() as stack:
        staging = texture(stack, dev, dimensions, staging=True)
        method(ctx, 47, None, P, P)(staging, tex)  # CopyResource
        mapped = Mapped()
        check(method(ctx, 14, HRESULT, P, U, U, U, P)(staging, 0, 1, 0, ref(mapped)))
        stack.callback(method(ctx, 15, None, P, U), staging, 0)
        pitch = width * 4
        if mapped.pitch < pitch:
            raise ValueError('GPU readback row too short.')
        result = sha256()
        for y in range(height // 4):
            gpu = c.string_at(mapped.data + y * mapped.pitch, pitch)
            cpu = raw[HEADER+y*pitch:HEADER+(y+1)*pitch]
            if gpu != cpu:
                first = next(i for i in range(pitch) if cpu[i] != gpu[i])
                raise ValueError(f'Mismatched compressed block at {first // 16}, {y}.')
            result.update(gpu)
        return result.hexdigest()


def sampler(stack, dev, ctx, event):
    """Read a 256x256 grid per view and fence the complete set, including the last write."""
    source = b"""
        Texture2D<float4> image : register(t0);
        RWBuffer<uint4> result : register(u0);
        [numthreads(8,8,1)]
        void main(uint3 id : SV_DispatchThreadID) {
            uint w, h;
            image.GetDimensions(w, h);
            uint2 pos = (id.xy * uint2(w,h)) / 256;
            result[id.y * 256 + id.x] = asuint(image.Load(int3(pos,0)));
        }
    """
    compile_shader = c.WinDLL('d3dcompiler_47').D3DCompile
    compile_shader.argtypes = [c.c_char_p, c.c_size_t, c.c_char_p, P, P, c.c_char_p, c.c_char_p, U, U, P, P]
    blob, errors = P(), P()
    status = compile_shader(source, len(source), None, None, None, b'main', b'cs_5_0', 0, 0, ref(blob), ref(errors))
    if errors:
        own(stack, errors)
    check(status)
    own(stack, blob)
    shader = create(stack, dev, 18, [P, c.c_size_t, P], method(blob, 3, P)(), method(blob, 4, c.c_size_t)(), None)
    buffer = create(stack, dev, 3, [P, P], ref(Buffer(256 * 256 * 16, 0, 128, 0, 0, 0)), None)
    output = create(stack, dev, 8, [P, P], buffer, ref((U * 5)(3, 1, 0, 256 * 256, 0)))
    method(ctx, 69, None, P, P, U)(shader, None, 0)
    method(ctx, 68, None, U, U, P, P)(0, 1, ref(output), None)
    bind = method(ctx, 67, None, U, U, P)
    dispatch = method(ctx, 41, None, U, U, U)

    def sample(resources):
        start = perf_counter()
        for _, view in resources:
            bind(0, 1, ref(view))
            dispatch(32, 32, 1)
        bind(0, 1, ref(P()))
        fence(ctx, event)
        return (perf_counter() - start) * 1000

    return sample


def benchmark(files, mode, rounds, pack=None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ZZMIViewer'))
    from gpu_memory import ProcessMemory, SelectionSamples, summarize

    with ExitStack() as stack:
        dev, ctx, tier = device(stack)
        event = create(stack, dev, 24, [P], ref((U * 2)(0, 0)))
        sample = sampler(stack, dev, ctx, event)
        mem = stack.enter_context(ProcessMemory(os.getpid()))
        result = dict(mode=mode, tier=tier, files=[], samples={}, sample_grid_per_view=[256, 256],
                      timings='Wall time in ms. Excludes device/shader setup and verification. OS cache uncontrolled.')

        def snapshot(stage):
            result['samples'][stage] = {
                luid: dict(local=local, nonlocal_bytes=shared, local_budget=budget)
                for _, luid, local, budget, shared, _ in mem.sample()
            }

        fence(ctx, event)
        snapshot('device')
        with ExitStack() as allocations:
            start = perf_counter()
            if mode == 'packed':
                jobs, result['files'] = read_pack(files, pack)
                read = perf_counter()
                result['read_includes_mapping_and_crc'] = True
            else:
                inputs = [f.read_bytes() for f in files]
                read = perf_counter()
                jobs = []
                for file, raw in zip(files, inputs):
                    dimensions = describe(raw)
                    width, height, fmt = dimensions
                    packed = plan(raw) if mode == 'tiled' else None
                    jobs.append((dimensions, raw, packed))
                    tiles = width * height // PAGE
                    meta = packed[2] if packed else dict(physical_tiles=tiles)
                    result['files'].append(dict(name=file.name, format=fmt, width=width, height=height, tiles=tiles, **meta))
            planned = perf_counter()
            with SelectionSamples(mem) as samples:
                prepared = perf_counter()
                resources = [upload(allocations, dev, ctx, *job) for job in jobs]
                fence(ctx, event)
                ready = perf_counter()
            result['upload_memory'] = summarize(samples.rows, mem.frequency)
            result.update(read_ms=(read-start)*1000, prepare_ms=(planned-read)*1000,
                          prepared_upload_ms=(ready-prepared)*1000,
                          preload_ms=((planned-start) + (ready-prepared))*1000,
                          payload_bytes=sum(rec['physical_tiles'] * PAGE for rec in result['files']))
            snapshot('uploaded')
            result['first_sample_ms'] = sample(resources)
            result['preload_plus_first_sample_ms'] = result['preload_ms'] + result['first_sample_ms']
            result['ready_sample_ms'] = [sample(resources) for _ in range(rounds)]
            result['ready_sample_median_ms'] = median(result['ready_sample_ms'])
            sleep(.15)
            snapshot('sampled')
            for record_index, ((dims, raw, _), (tex, _), record) in enumerate(
                    zip(jobs, resources, result['files'], strict=True)):
                if mode == 'packed':
                    raw = files[record_index].read_bytes()
                    if describe(raw) != dims or sha256(raw).hexdigest() != record['source_sha256']:
                        raise ValueError('The tile pack and original DDS no longer match.')
                record['readback_sha256'] = verify(dev, ctx, dims, raw, tex)
                record['verified_bytes'] = len(raw) - HEADER
            fence(ctx, event)
            sleep(.15)
            snapshot('verified')
        fence(ctx, event)
        sleep(.15)
        snapshot('released')
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', type=Path, nargs='+', help='Explicit paths to local single-mip BC7 DDS files')
    parser.add_argument('--mode', required=True, choices=['dense', 'tiled', 'prepare', 'packed'])
    parser.add_argument('--pack', type=Path, help='New ZIP in prepare mode, existing ZIP in packed mode')
    parser.add_argument('--rounds', type=int, default=20)
    parser.add_argument('--report', type=Path, required=True, help='New JSON file')
    args = parser.parse_args()
    if os.name != 'nt' or not 1 <= args.rounds <= 1000:
        parser.error('Use Windows and 1 to 1000 prepared texture sampling rounds.')
    if args.report.exists() or not args.report.parent.is_dir():
        parser.error('Choose a new report file in an existing directory.')
    for path in args.files:
        if path.suffix.lower() != '.dds' or not path.is_file() or path.stat().st_size > HEADER + 16384**2:
            parser.error(f'Expected a local BC7 DDS file: {path}')
    if (args.mode in ('prepare', 'packed')) != (args.pack is not None):
        parser.error('Use --pack only with prepare or packed mode.')
    if args.pack and args.pack.resolve() == args.report.resolve():
        parser.error('The report and the tile pack need separate paths.')
    result = (prepare_pack(args.files, args.pack) if args.mode == 'prepare' else
              benchmark(args.files, args.mode, args.rounds, args.pack))
    with args.report.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2)
    if args.mode == 'prepare':
        print(f"Prepared {result['pack_bytes']:,} bytes in {result['preparation_ms']:.2f} ms.")
        return
    print(f"{args.mode} verified {sum(row['verified_bytes'] for row in result['files']):,} bytes. "
          f"Preload {result['preload_ms']:.2f} ms, prepared sample median {result['ready_sample_median_ms']:.3f} ms.")


if __name__ == '__main__':
    main()
