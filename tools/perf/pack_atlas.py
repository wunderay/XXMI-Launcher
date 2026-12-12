"""Measure exact block sharing in legacy 2048-wide RGBA8 DDS atlases.

Run `python tools/perf/pack_atlas.py atlas.dds` for a read-only JSON report.
The packed layout requires a compatible reader and the original height.
"""
import argparse
import json
from pathlib import Path
import struct
from time import perf_counter
from typing import NamedTuple


WIDTH = 2048
MAX_HEIGHT = 16384
HEADER = 148
STRIDE = WIDTH * 4
BLOCK = 16
EDGE = BLOCK + 1  # Include right, bottom and diagonal neighbors for bilinear filtering.
PER_ROW = WIDTH // EDGE


class Packed(NamedTuple):
    data: bytes
    unique: int
    blocks: int


def _height(data, *, source):
    if not isinstance(data, bytes):
        raise TypeError('Expected DDS bytes.')
    if len(data) < HEADER:
        raise ValueError('Truncated DDS header.')
    fields = struct.unpack_from('<4s36I', data)
    h = fields[3]
    if (fields[:3] != (b'DDS ', 124, 0x100f) or fields[4:8] != (WIDTH, STRIDE, 0, 1)
            or fields[19:22] != (32, 4, 0x30315844) or fields[27:29] != (0x1000, 0)
            or fields[-5:] != (28, 3, 0, 1, 1)):
        raise ValueError('Expected a 2048-wide, single-mip DX10 RGBA8 DDS with straight alpha.')
    if not 0 < h <= MAX_HEIGHT or len(data) != HEADER + h * STRIDE:
        raise ValueError('Invalid DDS dimensions or payload length.')
    if source and h % 128:
        raise ValueError('Source height must be a multiple of 128.')
    return h


def _blocks(data, height):
    # Only the outer texture edges read zero. Internal borders cross into the next block.
    for y in range(0, height, BLOCK):
        start = HEADER + y * STRIDE
        rows = [data[i:i + STRIDE].ljust(STRIDE + 4, b'\0')
                for i in range(start, start + EDGE * STRIDE, STRIDE)]
        for x in range(0, STRIDE, BLOCK * 4):
            yield b''.join(row[x:x + EDGE * 4] for row in rows)


def pack(source: bytes) -> Packed:
    """Deduplicate complete RGBA blocks in memory. Keep the original if it is smaller or tied."""
    height = _height(source, source=True)
    count = (WIDTH // BLOCK) * (height // BLOCK)
    directory = (count + WIDTH - 1) // WIDTH
    pointers = bytearray(directory * STRIDE)
    slots = {}
    for i, block in enumerate(_blocks(source, height)):
        slot = slots.setdefault(block, len(slots))
        x = (slot % PER_ROW) * EDGE
        y = directory + (slot // PER_ROW) * EDGE
        struct.pack_into('4B', pointers, i * 4, x & 255, y & 255, x >> 8, y >> 8)

    needed = directory + ((len(slots) + PER_ROW - 1) // PER_ROW) * EDGE
    rows = needed + (1 - needed) % 8  # Packed heights are always 1 modulo 8.
    if rows >= height:
        return Packed(source, len(slots), count)
    result = bytearray(HEADER + rows * STRIDE)
    result[:HEADER] = source[:HEADER]
    struct.pack_into('<I', result, 12, rows)
    result[HEADER:HEADER + len(pointers)] = pointers
    for block, slot in slots.items():
        x = (slot % PER_ROW) * EDGE
        y = directory + (slot // PER_ROW) * EDGE
        for row in range(EDGE):
            start = HEADER + (y + row) * STRIDE + x * 4
            result[start:start + EDGE * 4] = block[row * EDGE * 4:(row + 1) * EDGE * 4]
    return Packed(bytes(result), len(slots), count)


def verify(source: bytes, candidate: bytes) -> None:
    """Check every source pixel and all four filter taps, including RGB under zero alpha."""
    height = _height(source, source=True)
    rows = _height(candidate, source=False)
    if candidate == source:
        return
    if rows >= height or rows % 8 != 1 or candidate[:12] + candidate[16:HEADER] != source[:12] + source[16:HEADER]:
        raise ValueError('Invalid packed atlas header.')
    directory = (height + 255) // 256
    for i, expected in enumerate(_blocks(source, height)):
        a, b, c, d = struct.unpack_from('4B', candidate, HEADER + i * 4)
        x, y = a | (c << 8), b | (d << 8)
        if (x % EDGE or y < directory or (y - directory) % EDGE
                or x + EDGE > WIDTH or y + EDGE > rows):
            raise ValueError(f'Invalid pointer for block {i}.')
        pos = HEADER + y * STRIDE + x * 4
        actual = b''.join(candidate[j:j + EDGE * 4] for j in range(pos, pos + EDGE * STRIDE, STRIDE))
        if actual != expected:
            raise ValueError(f'Pixel or filter border mismatch in block {i}.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('atlas', type=Path)
    args = parser.parse_args()
    try:
        if args.atlas.stat().st_size > HEADER + STRIDE * MAX_HEIGHT:
            raise ValueError('File exceeds the maximum atlas size.')
        source = args.atlas.read_bytes()
        start = perf_counter()
        packed = pack(source)
        elapsed = perf_counter() - start
        verify(source, packed.data)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(source_bytes=len(source), packed_bytes=len(packed.data),
                          blocks=packed.blocks, unique_blocks=packed.unique, pack_seconds=elapsed)))


if __name__ == '__main__':
    main()
