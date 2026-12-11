"""CPU-only regression tests for the offline BC7 tiled-resource benchmark."""
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from bench_bc7_tiles import EDGE, PAGE, describe, plan, prepare_pack, read_pack, validate_mapping


def dds(rows):
    width = len(rows[0]) * EDGE
    height = len(rows) * EDGE
    header = [0] * 37
    header[:8] = [int.from_bytes(b'DDS ', 'little'), 124, 659463, height, width, height * width, 1, 1]
    header[19:22] = [32, 4, int.from_bytes(b'DX10', 'little')]
    header[32:] = [99, 3, 0, 1, 0]
    payload = b''.join(tile[i:i+1024] for row in rows for i in range(0, PAGE, 1024) for tile in row)
    return struct.pack('<37I', *header) + payload


class TilingTests(unittest.TestCase):
    def test_reconstructs_nonuniform_tiles_and_reuses_consecutive_offsets(self):
        a = bytes(PAGE)
        b = b''.join(bytes([i]) * 1024 for i in range(64))
        c = bytes([23]) * PAGE
        original = dds([[a, a, b], [c, b, a]])
        self.assertEqual(describe(original), (768, 512, 99))
        packed, arrays, meta = plan(original)
        self.assertEqual(len(packed), 3 * PAGE)
        self.assertEqual(meta['repeated_block_tiles'], 4)
        self.assertEqual(meta['distinct_repeated_blocks'], 2)
        self.assertEqual(meta['reuse_ranges'], 1)
        pages = []
        for flag, offset, count in zip(*arrays):
            self.assertIn(flag, (0, 4))
            for i in range(count):
                index = offset if flag == 4 else offset + i
                pages.append(packed[index*PAGE:(index+1)*PAGE])
        self.assertEqual(dds([pages[:3], pages[3:]]), original)

    def test_stored_pack_round_trip_does_not_read_originals_during_preload(self):
        with TemporaryDirectory() as directory:
            file = Path(directory) / 'atlas.dds'
            pack = Path(directory) / 'cache.zip'
            raw = dds([[bytes(PAGE), bytes(PAGE), bytes([13]) * PAGE]])
            file.write_bytes(raw)
            prepare_pack([file], pack)
            with self.assertRaises(FileExistsError):
                prepare_pack([file], pack)
            file.unlink()
            jobs, records = read_pack([file], pack)
            self.assertEqual(records[0]['physical_tiles'], 2)
            self.assertEqual(jobs[0][2][0], bytes(PAGE) + bytes([13]) * PAGE)
            self.assertEqual(list(jobs[0][2][1][0]), [4, 0])
            self.assertIsNone(jobs[0][1])

    def test_mapping_validation_rejects_unsafe_driver_arguments(self):
        meta = dict(width=512, height=256, format=98, physical_tiles=2)
        for ranges in ([[0, 0, 3]], [[4, 2, 2]], [[1, 0, 2]], [[4, 0, 2]],
                       [[0, 0, 1]], [[0, -1, 2]], [[0, 0, 2.0]]):
            with self.subTest(ranges=ranges), self.assertRaises(ValueError):
                validate_mapping(dict(meta, ranges=ranges))

    def test_refuses_truncation_partial_tiles_non_bc7_and_extra_subresources(self):
        raw = dds([[bytes(PAGE)]])
        for data in (raw[:-1], raw[:100], raw + b'x'):
            with self.assertRaises(ValueError):
                describe(data)
        for index, invalid in [(4, 255), (7, 2), (32, 95), (33, 4), (34, 4), (35, 2)]:
            changed = bytearray(raw)
            struct.pack_into('<I', changed, index * 4, invalid)
            with self.subTest(index=index), self.assertRaises(ValueError):
                describe(changed)
