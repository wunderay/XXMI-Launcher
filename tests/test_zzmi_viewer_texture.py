from pathlib import Path
import sys
import tempfile
import struct
import unittest
from unittest.mock import patch


VIEWER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'


class ZZMIViewerTextureTest(unittest.TestCase):
    def test_bc7_preserves_authored_mips_and_rejects_invalid_sizes(self):
        # A 7x5 BC7 base takes four 4x4 blocks; the 3x2 mip takes one.
        from texture import BC7Texture
        header = bytearray(148)
        header[:4] = b'DDS '
        header[84:88] = b'DX10'
        struct.pack_into('<II', header, 12, 5, 7)
        struct.pack_into('<I', header, 28, 2)
        struct.pack_into('<5I', header, 128, 99, 3, 0, 1, 0)
        raw = bytes(header) + bytes(range(80))
        texture = BC7Texture.from_dds(raw)
        self.assertIs(texture.data, raw)
        self.assertTrue(texture.srgb)
        self.assertEqual(texture.levels, ((7, 5, 148, 64), (3, 2, 212, 16)))
        with self.assertRaisesRegex(ValueError, 'payload length'):
            BC7Texture.from_dds(raw[:-1])
        struct.pack_into('<I', header, 140, 2)
        self.assertIsNone(BC7Texture.from_dds(header))

    def setUp(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest('Pillow is required')
        self.image = Image
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        with patch.object(sys, 'path', [str(VIEWER), *sys.path]):
            from texture import load_texture
        self.load_texture = load_texture

    def test_decodes_png_and_dds_to_rgba(self):
        with self.image.new('RGB', (4, 4), (0, 255, 0)) as fixture:
            for filename in ('albedo.png', 'albedo.dds'):
                fixture.save(self.root / filename)
                with self.subTest(filename=filename), self.load_texture(self.root, filename) as decoded:
                    self.assertEqual(decoded.mode, 'RGBA')
                    self.assertEqual(decoded.getpixel((0, 0)), (0, 255, 0, 255))

    def test_rejects_traversal_and_mismatched_format(self):
        with self.assertRaisesRegex(ValueError, 'relative mesh filename'):
            self.load_texture(self.root, '../albedo.dds')
        with self.image.new('RGB', (4, 4)) as fixture:
            fixture.save(self.root / 'albedo.dds', format='PNG')
        with self.assertRaisesRegex(ValueError, 'Could not decode'):
            self.load_texture(self.root, 'albedo.dds')
