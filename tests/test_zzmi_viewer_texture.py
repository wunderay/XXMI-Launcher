from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


VIEWER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'


class ZZMIViewerTextureTest(unittest.TestCase):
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
