import base64
from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SERVER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer' / 'server.py'
FMT = """stride: 20
topology: trianglelist
format: DXGI_FORMAT_R16_UINT
element[0]:
  SemanticName: TEXCOORD
  Format: DXGI_FORMAT_R16G16_FLOAT
  AlignedByteOffset: 4
element[1]:
  SemanticName: POSITION
  Format: DXGI_FORMAT_R32G32B32_FLOAT
  AlignedByteOffset: 8
"""
INI = """[ResourceBodyPosition]
type = Buffer
stride = 12
filename = Meshes\\BodyPosition.buf
[ResourceBodyIndex]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = Meshes\\BodyIndex.buf
[ResourceBodyUV]
type = Buffer
stride = 8
filename = Meshes\\BodyTexcoord.buf
"""
POSITIONS = [(-1, -1, 0), (1, -1, 0), (0, 1, 0), (500, 500, 500)]
UV = [(0, 1), (1, 1), (0.5, 0), (0, 0)]


class ZZMIViewerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.marker = self.directory / '.zzmi-viewer-enabled'
        (self.directory / 'Mesh.fmt').write_text(FMT)
        (self.directory / 'Mesh.vb').write_bytes(b''.join(
            struct.pack('<I2e3f', 0, *uv, *position) for position, uv in zip(POSITIONS, UV)))
        (self.directory / 'Mesh.ib').write_bytes(struct.pack('<3H', 0, 1, 2))
        (self.directory / 'mod.ini').write_text(INI)
        meshes = self.directory / 'Meshes'
        meshes.mkdir()
        (meshes / 'BodyPosition.buf').write_bytes(b''.join(struct.pack('<3f', *point) for point in POSITIONS))
        (meshes / 'BodyIndex.buf').write_bytes(struct.pack('<3I', 0, 1, 2))
        (meshes / 'BodyTexcoord.buf').write_bytes(b''.join(struct.pack('<2f', *uv) for uv in UV))
        with patch.object(sys, 'path', [str(SERVER.parent), *sys.path]):
            self.server = runpy.run_path(str(SERVER))
        self.viewer = self.server['MeshViewer'](self.directory)

    def ask(self, name, **args):
        return self.viewer.call({'name': name, 'arguments': args})

    def test_stdio_negotiates_tools_and_dynamic_enable(self):
        self.assertTrue(self.ask('inspect_mesh', source='mod.ini')['isError'])
        self.marker.touch()
        requests = [
            {'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}},
            {'method': 'notifications/initialized'},
            {'id': 2, 'method': 'tools/list'},
            {'id': 3, 'method': 'tools/call', 'params': {
                'name': 'inspect_mesh', 'arguments': {'source': 'mod.ini'},
            }},
        ]
        process = subprocess.run(
            [sys.executable, str(SERVER), '--assets-dir', str(self.directory)],
            input=''.join(json.dumps({'jsonrpc': '2.0', **request}) + '\n' for request in requests),
            capture_output=True, text=True, timeout=10, check=True,
        )
        responses = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([response['id'] for response in responses], [1, 2, 3])
        self.assertEqual(responses[0]['result']['protocolVersion'], '2025-06-18')
        self.assertEqual([tool['name'] for tool in responses[1]['result']['tools']], ['inspect_mesh', 'render_mesh'])
        self.assertEqual(json.loads(responses[2]['result']['content'][0]['text'])['index_candidates'], ['ResourceBodyIndex'])
        self.marker.unlink()
        self.assertTrue(self.ask('inspect_mesh', source='mod.ini')['isError'])

    def test_rejects_external_paths_and_linked_assets(self):
        self.marker.touch()
        for name in ('../mod.ini', '..\\mod.ini', str(self.directory / 'mod.ini'), 'C:mod.ini'):
            with self.subTest(name=name):
                self.assertTrue(self.ask('inspect_mesh', source=name)['isError'])
        try:
            (self.directory / 'link.ini').symlink_to(self.directory / 'mod.ini')
        except (NotImplementedError, OSError):
            return
        self.assertTrue(self.ask('inspect_mesh', source='link.ini')['isError'])

    @unittest.skipUnless(find_spec('numpy'), 'Optional NumPy viewer dependency is unavailable.')
    def test_loads_fmt_and_ini_geometry_uv_and_indexed_bounds(self):
        self.marker.touch()
        for source, resources in (
            ('Mesh.fmt', {}),
            ('mod.ini', dict(position_resource='ResourceBodyPosition', index_resource='ResourceBodyIndex',
                             uv_resource='ResourceBodyUV', uv_format='R32G32_FLOAT', uv_offset=0)),
        ):
            with self.subTest(source=source):
                result = self.ask('inspect_mesh', source=source, **resources)
                self.assertFalse(result.get('isError', False), result)
                geometry = json.loads(result['content'][0]['text'])
                self.assertEqual(geometry, {'vertices': 4, 'triangles': 1, 'has_texcoord0': True,
                                            'bounds': [[-1, -1, 0], [1, 1, 0]]})

    @unittest.skipUnless(find_spec('numpy'), 'Optional NumPy viewer dependency is unavailable.')
    def test_rejects_out_of_range_index(self):
        self.marker.touch()
        (self.directory / 'Mesh.ib').write_bytes(struct.pack('<3H', 0, 1, 4))
        result = self.ask('inspect_mesh', source='Mesh.fmt')
        self.assertTrue(result['isError'])
        self.assertIn('outside the vertex buffer', result['content'][0]['text'])

    @unittest.skipUnless(all(find_spec(name) for name in ('numpy', 'moderngl', 'glcontext', 'PIL')),
                         'Optional offscreen viewer dependencies are unavailable.')
    def test_offscreen_renderer_uses_supplied_base_color_dds(self):
        from PIL import Image

        self.marker.touch()
        Image.new('RGB', (4, 4), (255, 12, 12)).save(self.directory / 'albedo.dds')
        for texture in ({}, {'texture': 'albedo.dds'}):
            result = self.ask('render_mesh', source='Mesh.fmt', size=128, yaw=0, pitch=0, **texture)
            if result.get('isError') and 'Could not start the standalone OpenGL' in result['content'][0]['text']:
                self.skipTest('An offscreen OpenGL 3.3 device is unavailable.')
            self.assertFalse(result.get('isError', False), result)
            self.assertEqual(result['content'][1]['mimeType'], 'image/png')
            with Image.open(BytesIO(base64.b64decode(result['content'][1]['data']))) as image:
                self.assertEqual(image.size, (128, 128))
                red, _, blue = image.getpixel((64, 64))
                if texture:
                    self.assertGreater(red, blue * 5)
                else:
                    self.assertGreater(blue, red)
                metadata = json.loads(result['content'][0]['text'])
                self.assertEqual(metadata['material'], 'lit base color' if texture else 'solid geometry preview')

        previous = self.viewer.renderer.vao
        self.assertFalse(self.ask('render_mesh', source='Mesh.fmt', texture='albedo.dds', yaw=30).get('isError', False))
        self.assertIs(self.viewer.renderer.vao, previous)
        updated = self.directory / 'new.dds'
        Image.new('RGB', (4, 4), (12, 255, 12)).save(updated)
        updated.replace(self.directory / 'albedo.dds')
        result = self.ask('render_mesh', source='Mesh.fmt', texture='albedo.dds', size=128, yaw=0, pitch=0)
        self.assertFalse(result.get('isError', False), result)
        self.assertIsNot(self.viewer.renderer.vao, previous)
        with Image.open(BytesIO(base64.b64decode(result['content'][1]['data']))) as image:
            red, green, _ = image.getpixel((64, 64))
            self.assertGreater(green, red * 5)
        self.marker.unlink()
        self.assertTrue(self.ask('render_mesh', source='Mesh.fmt')['isError'])
        self.assertIsNone(self.viewer.renderer.vao)
