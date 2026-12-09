import base64
import json
from pathlib import Path
from unittest.mock import Mock, patch
import runpy
import subprocess
import sys
import tempfile
import unittest


SERVER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer' / 'server.py'
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aUioAAAAASUVORK5CYII='


class ZZMIViewerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.marker = self.directory / '.zzmi-viewer-enabled'
        self.name = 'Skin near.png'
        (self.directory / self.name).write_bytes(base64.b64decode(PNG))

    def test_stdio_negotiates_tools_and_returns_images_in_order(self):
        self.marker.touch()
        (self.directory / 'Skin far.png').write_bytes(base64.b64decode(PNG))
        requests = [
            {'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}},
            {'method': 'notifications/initialized'},
            {'id': 2, 'method': 'tools/list'},
            {'id': 3, 'method': 'tools/call', 'params': {'name': 'list_captures'}},
            {'id': 4, 'method': 'tools/call', 'params': {
                'name': 'view_captures', 'arguments': {'names': [self.name, 'Skin far.png']},
            }},
        ]
        process = subprocess.run(
            [sys.executable, str(SERVER), '--captures-dir', str(self.directory)],
            input=''.join(json.dumps({'jsonrpc': '2.0', **request}) + '\n' for request in requests),
            capture_output=True, text=True, timeout=10, check=True,
        )
        responses = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([response['id'] for response in responses], [1, 2, 3, 4])
        self.assertEqual(responses[0]['result']['protocolVersion'], '2025-06-18')
        self.assertEqual([tool['name'] for tool in responses[1]['result']['tools']], ['capture_game', 'list_captures', 'view_captures'])
        self.assertEqual(json.loads(responses[2]['result']['content'][0]['text']), ['Skin far.png', self.name])
        image = {'type': 'image', 'mimeType': 'image/png', 'data': PNG}
        self.assertEqual(responses[3]['result']['content'], [
            {'type': 'text', 'text': self.name}, image,
            {'type': 'text', 'text': 'Skin far.png'}, image,
        ])

    def test_enable_and_disable_existing_viewer(self):
        viewer = runpy.run_path(str(SERVER))['CaptureViewer'](self.directory)
        self.assertTrue(viewer.call({'name': 'list_captures'})['isError'])
        self.marker.touch()
        self.assertEqual(json.loads(viewer.call({'name': 'list_captures'})['content'][0]['text']), [self.name])
        self.marker.unlink()
        self.assertTrue(viewer.call({'name': 'view_captures', 'arguments': {'names': [self.name]}})['isError'])

    def test_viewer_rejects_paths_and_non_images(self):
        viewer = runpy.run_path(str(SERVER))['CaptureViewer'](self.directory)
        self.marker.touch()
        (self.directory / 'text.png').write_text('plain text')
        for name in ('../Skin near.png', '..\\Skin near.png', str(self.directory / self.name),
                     'C:Skin near.png', 'Skin near.png:alternate.png', 'text.png'):
            with self.subTest(name=name):
                result = viewer.call({'name': 'view_captures', 'arguments': {'names': [name]}})
                self.assertTrue(result['isError'])

    def test_viewer_rejects_linked_captures(self):
        viewer = runpy.run_path(str(SERVER))['CaptureViewer'](self.directory)
        self.marker.touch()
        try:
            (self.directory / 'link.png').symlink_to(self.directory / self.name)
        except (NotImplementedError, OSError):
            self.skipTest('Symbolic links are unavailable.')
        self.assertEqual(json.loads(viewer.call({'name': 'list_captures'})['content'][0]['text']), [self.name])
        self.assertTrue(viewer.call({'name': 'view_captures', 'arguments': {'names': ['link.png']}})['isError'])

    def test_live_capture_is_gated_by_enable_marker(self):
        viewer = runpy.run_path(str(SERVER))['CaptureViewer'](self.directory)
        frame = {'type': 'image', 'mimeType': 'image/png', 'data': PNG}
        capture = Mock(return_value=frame)
        with patch.dict(viewer.call.__func__.__globals__, {'capture_game_frame': capture}):
            self.assertTrue(viewer.call({'name': 'capture_game'})['isError'])
            capture.assert_not_called()
            self.marker.touch()
            self.assertEqual(viewer.call({'name': 'capture_game'})['content'], [frame])
            self.marker.unlink()
            self.assertTrue(viewer.call({'name': 'capture_game'})['isError'])
            capture.assert_called_once_with()
