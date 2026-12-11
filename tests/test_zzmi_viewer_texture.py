from pathlib import Path
import sys
import tempfile
import struct
import unittest
from importlib.util import find_spec
from unittest.mock import patch


VIEWER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'


class ZZMIViewerTextureTest(unittest.TestCase):
    def test_streamed_textures_reuse_matching_storage_and_preserve_channel_data(self):
        if not find_spec('moderngl'):
            self.skipTest('Requires a GL context.')
        from render import Renderer
        try:
            renderer = Renderer()
        except ValueError as error:
            self.skipTest(str(error))
        self.addCleanup(renderer.context.release)
        self.addCleanup(renderer.release_assets)
        red = self.image.new('RGBA', (8, 8), (255, 0, 0, 255))
        normal = self.image.new('RGBA', (4, 4), (16, 127, 255, 255))
        blue = self.image.new('RGBA', (8, 8), (0, 0, 255, 128))
        renderer._upload_material({'base_color': red, 'normal_map': normal})
        first = dict(renderer.samplers)
        renderer._upload_material({'base_color': blue, 'normal_map': normal})
        self.assertIs(renderer.samplers[0], first[0])
        self.assertIs(renderer.samplers[1], first[1])
        self.assertEqual(renderer.samplers[0].read(), blue.tobytes())
        self.assertEqual(renderer.samplers[1].read(), normal.tobytes())
        self.assertEqual(renderer.upload_counts['textures'], 3)
        self.assertEqual(renderer.upload_counts['reused_texture_storage'], 1)
        renderer._upload_material({})
        self.assertFalse(renderer.streamed_textures)

    @unittest.skipUnless(find_spec('numpy') and find_spec('PIL'), 'Viewer image dependencies required')
    def test_outline_matches_reference_at_edges_and_across_tile_sizes(self):
        import numpy as np
        from PIL import Image, ImageFilter
        from render import outline_alpha

        rng = np.random.default_rng(42)
        for shape in ((1, 7), (15, 1), (9, 13), (32, 47)):
            alpha = Image.fromarray(rng.integers(0, 256, size=shape, dtype=np.uint8))
            for radius in (2, 4, 6):
                with self.subTest(shape=shape, radius=radius):
                    expected = alpha.filter(ImageFilter.MaxFilter(2 * radius + 1))
                    self.assertEqual(outline_alpha(alpha, radius).tobytes(), expected.tobytes())

    @unittest.skipUnless(sys.platform == 'win32' and find_spec('moderngl'), 'Native OpenGL upload requires Windows')
    def test_native_bc6h_gpu_round_trip(self):
        import ctypes
        from render import Renderer
        from texture import BC6HTexture

        try:
            renderer = Renderer()
        except ValueError as error:
            self.skipTest(str(error))
        self.addCleanup(renderer.context.release)
        self.addCleanup(renderer.release_assets)
        if not renderer.bc7_upload:
            self.skipTest('This driver does not expose BPTC uploads.')
        gl = ctypes.WinDLL('opengl32')
        gl.wglGetProcAddress.restype = ctypes.c_void_p
        address = gl.wglGetProcAddress(b'glGetCompressedTexImage')
        if address in (None, 1, 2, 3, ctypes.c_void_p(-1).value):
            self.skipTest('This driver does not expose compressed texture readback.')
        readback = ctypes.WINFUNCTYPE(None, ctypes.c_uint, ctypes.c_int, ctypes.c_void_p)(address)
        for dxgi, expected in [(95, 0x8E8F), (96, 0x8E8E)]:
            image = BC6HTexture((8, 4), dxgi, bytes(range(48)), ((8, 4, 0, 32), (4, 2, 32, 16)))
            renderer._upload_material({'light_map': image})
            renderer.samplers[2].use(0)
            for level, (_, _, offset, size) in enumerate(image.levels):
                internal = ctypes.c_int()
                gl.glGetTexLevelParameteriv(0x0DE1, level, 0x1003, ctypes.byref(internal))
                self.assertEqual(internal.value, expected)
                retrieved = ctypes.create_string_buffer(size)
                readback(0x0DE1, level, retrieved)
                self.assertEqual(gl.glGetError(), 0)
                self.assertEqual(retrieved.raw, image.data[offset:offset + size])
        self.assertEqual(renderer.upload_counts['native_bc6h_textures'], 2)
        self.assertEqual(renderer.upload_counts['native_bc7_textures'], 0)

    def test_native_bc6h_preserves_signedness_blocks_and_mip_offsets(self):
        from texture import BC6HTexture, BC7Texture
        from render import BPTC_FORMATS

        header = bytearray(148)
        header[:4] = b'DDS '
        header[84:88] = b'DX10'
        struct.pack_into('<II', header, 12, 5, 7)
        struct.pack_into('<I', header, 28, 2)
        path = self.root / 'lighting.dds'
        for fmt, expected in [(95, 0x8E8F), (96, 0x8E8E)]:
            struct.pack_into('<5I', header, 128, fmt, 3, 0, 1, 0)
            payload = bytes(header) + bytes(range(80))
            path.write_bytes(payload)
            self.assertIsNone(BC7Texture.from_dds(payload))
            native = self.load_texture(self.root, path.name, native_bc7=True)
            self.assertIsInstance(native, BC6HTexture)
            self.assertEqual(BPTC_FORMATS[native.dxgi_format], expected)
            self.assertFalse(native.srgb)
            self.assertEqual(native.data, payload)
            self.assertEqual(native.levels, ((7, 5, 148, 64), (3, 2, 212, 16)))
            with self.assertRaisesRegex(ValueError, 'payload length'):
                BC6HTexture.from_dds(payload[:-1])
        struct.pack_into('<I', header, 140, 2)
        self.assertIsNone(BC6HTexture.from_dds(header))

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
        modules = patch.object(sys, 'path', [str(VIEWER), *sys.path])
        modules.start()
        self.addCleanup(modules.stop)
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
