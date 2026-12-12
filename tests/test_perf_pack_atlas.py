import importlib.util
import json
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / 'tools' / 'perf' / 'pack_atlas.py'
spec = importlib.util.spec_from_file_location('pack_atlas', TOOL)
atlas = importlib.util.module_from_spec(spec)
spec.loader.exec_module(atlas)


def dds(pixels):
    height = len(pixels) // 8192
    return (b'DDS ' + struct.pack('<7I', 124, 0x100f, height, 2048, 8192, 0, 1) + bytes(44)
            + struct.pack('<II4s', 32, 4, b'DX10') + bytes(20)
            + struct.pack('<10I', 0x1000, 0, 0, 0, 0, 28, 3, 0, 1, 1) + pixels)


def changed(data, offset, word):
    return data[:offset] + struct.pack('<I', word) + data[offset + 4:]


class AtlasTests(unittest.TestCase):
    def test_round_trip_across_directory_rows_and_high_bytes(self):
        half = random.Random(43).randbytes(256 * 8192)
        source = dds(half * 2)
        packed, unique, total = atlas.pack(source)
        self.assertEqual((unique, total), (2176, 4096))
        self.assertLess(len(packed), len(source))
        self.assertEqual(struct.unpack_from('<I', packed, 12)[0] % 8, 1)
        atlas.verify(source, packed)
        # Independent reader uses the original pixel coordinates to locate each pointer.
        pixels = bytearray(512 * 8192)
        for y in range(512):
            for x in range(0, 2048, 16):
                slot = (y >> 8) * 2048 + ((y >> 4) & 15) * 128 + (x >> 4)
                a, b, c, d = packed[148 + 4 * slot:152 + 4 * slot]
                start = 148 + ((d << 8) + b + y % 16) * 8192 + ((c << 8) + a) * 4
                dst = y * 8192 + x * 4
                pixels[dst:dst + 64] = packed[start:start + 64]
        self.assertEqual(dds(pixels), source)

    def test_transparent_rgb_and_filter_neighbors_are_significant(self):
        source = dds(b'\x10\x20\x30\x00' * (128 * 2048))
        packed, unique, _ = atlas.pack(source)
        # Interior, right edge, bottom edge, corner. All 16x16 interiors are identical.
        self.assertEqual(unique, 4)
        atlas.verify(source, packed)
        for dx, dy in [(0, 0), (16, 0), (0, 16), (16, 16)]:
            with self.subTest(dx=dx, dy=dy), self.assertRaises(ValueError):
                atlas.verify(source, changed(packed, 148 + (1 + dy) * 8192 + dx * 4, 0))
        for ptr in (0, 0xffffffff, 0x101):
            with self.subTest(ptr=ptr), self.assertRaises(ValueError):
                atlas.verify(source, changed(packed, 148, ptr))

    def test_incompressible_input_keeps_original(self):
        source = dds(random.Random(4).randbytes(128 * 8192))
        result = atlas.pack(source)
        self.assertIs(result.data, source)
        atlas.verify(source, result.data)
        with self.assertRaises(ValueError):
            atlas.verify(source, changed(source, 148, 0))

    def test_reject_other_layouts_and_malformed_files(self):
        source = dds(bytes(128 * 8192))
        invalid = [b'', source[:-1], source + b'!', dds(b''), atlas.pack(source).data]
        invalid += [changed(source, offset, word) for offset, word in
                    [(0, 0), (12, 16385), (16, 1280), (20, 512), (28, 2),
                     (84, 0), (128, 99), (132, 4), (140, 2), (144, 2)]]
        for i, data in enumerate(invalid):
            with self.subTest(i=i), self.assertRaises(ValueError):
                atlas.pack(data)

    def test_cli_reports_only(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'synthetic.dds'
            source = dds(bytes(128 * 8192))
            path.write_bytes(source)
            result = subprocess.check_output([sys.executable, '-B', TOOL, path], text=True)
            stats = json.loads(result)
            self.assertEqual(stats['unique_blocks'], 1)
            self.assertLess(stats['packed_bytes'], stats['source_bytes'])
            self.assertEqual(path.read_bytes(), source)
            self.assertEqual(list(path.parent.iterdir()), [path])
