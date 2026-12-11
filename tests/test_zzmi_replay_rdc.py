import importlib.util
import json
import os
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock
import zlib


module_path = Path(__file__).resolve().parents[1] / 'tools/ZZMIViewer/replay_rdc.py'
spec = importlib.util.spec_from_file_location('replay_rdc', module_path)
replay_rdc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay_rdc)


def png_fixture():
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data))
    image = struct.pack('>IIBBBBB', 4, 2, 8, 6, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', image) + chunk(b'IDAT', zlib.compress(bytes(34))) + chunk(b'IEND', b'')


class ReplayTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.capture = Path(root.name) / 'fixture.rdc'
        self.capture.touch()
        self.output = Path(root.name) / 'export'
        self.rd = Mock()
        self.rd.GetVersionString.return_value = 'mock'
        self.rd.ResultCode.Succeeded = 0
        self.rd.ActionFlags = NS(Drawcall=1, Indexed=2, Instanced=4)
        self.rd.ResourceId.Null.return_value = 0
        self.cap = self.rd.OpenCaptureFile.return_value
        self.cap.OpenFile.return_value = 0
        self.ctrl = Mock()
        self.cap.OpenCapture.return_value = (0, self.ctrl)
        self.ctrl.GetAPIProperties.return_value.pipelineType = self.rd.GraphicsAPI.D3D11
        self.ctrl.GetFatalErrorStatus.return_value = 0
        draw = NS(eventId=8, events=[NS(eventId=7)], children=[], flags=7, numIndices=42,
                  numInstances=2, GetName=lambda _: 'DrawIndexedInstanced')
        self.ctrl.GetRootActions.return_value = [NS(eventId=1, events=[], children=[draw], flags=0)]
        self.ctrl.GetFrameInfo.return_value.frameNumber = 12
        fmt = NS(compType=3, Name=lambda: 'RGBA8')
        target = NS(resource=23, format=fmt, firstMip=1, firstSlice=3)
        self.ctrl.GetPipelineState.return_value.GetOutputTargets.return_value = [NS(resource=0), target]
        self.ctrl.GetTextures.return_value = [NS(resourceId=23, format=fmt, width=8, height=4, msSamp=1)]

        def save_texture(save, filename):
            self.ctrl.SetFrameEvent.assert_called_once()
            self.assertEqual((save.resourceId, save.mip, save.slice.sliceIndex, save.sample.sampleIndex),
                             (23, 1, 3, 0))
            Path(filename).write_bytes(png_fixture())
            return 0

        self.ctrl.SaveTexture.side_effect = save_texture

    def test_replays_non_draw_event_and_publishes_pair(self):
        report = replay_rdc.replay(self.rd, self.capture, 7, 1, self.output)
        self.ctrl.SetFrameEvent.assert_called_once_with(7, True)
        self.assertEqual(report['frame_counts'], {'actions': 2, 'draw_actions': 1})
        self.assertEqual(report['owning_action']['event'], 8)
        self.assertEqual(report['selected_event'], 7)
        self.assertEqual(report['target']['png_width'], 4)
        self.assertEqual(json.loads((self.output / 'event.json').read_text()), report)
        self.assertEqual((self.output / 'target.png').read_bytes(), png_fixture())
        self.cap.Shutdown.assert_called_once()
        self.ctrl.Shutdown.assert_called_once()
        self.rd.ShutdownReplay.assert_called_once()
        with self.assertRaises(FileExistsError):
            replay_rdc.replay(self.rd, self.capture, 7, 1, self.output)

    def test_missing_event_unbound_target_and_wrong_api(self):
        for eid, slot, message in [(90, 1, 'not found'), (8, 0, 'unbound')]:
            with self.assertRaisesRegex(ValueError, message):
                replay_rdc.replay(self.rd, self.capture, eid, slot, self.output)
        self.ctrl.GetAPIProperties.return_value.pipelineType = 'other'
        with self.assertRaisesRegex(ValueError, 'D3D11'):
            replay_rdc.replay(self.rd, self.capture, 8, 1, self.output)
        self.assertFalse(self.output.exists())
        self.ctrl.SaveTexture.assert_not_called()

    def test_failed_export_cleans_up(self):
        self.ctrl.SaveTexture.side_effect = None
        self.ctrl.SaveTexture.return_value.Message.return_value = 'device error'
        with self.assertRaisesRegex(RuntimeError, 'device error'):
            replay_rdc.replay(self.rd, self.capture, 8, 1, self.output)
        self.assertEqual(list(self.capture.parent.iterdir()), [self.capture])
        self.ctrl.Shutdown.assert_called_once()
        self.rd.ShutdownReplay.assert_called_once()

    def test_embedded_runtime_and_last_draw(self):
        self.ctrl.GetFrameInfo.return_value.frameNumber = 0xffffffff
        report = replay_rdc.replay(self.rd, self.capture, 'last-draw', 1, self.output, runtime_initialized=True)
        self.assertIsNone(report['frame_number'])
        self.assertEqual(report['selected_event'], 8)
        self.assertEqual(report['owning_action']['instances'], 2)
        self.rd.InitialiseReplay.assert_not_called()
        self.rd.ShutdownReplay.assert_not_called()
        self.ctrl.Shutdown.assert_called_once()

    @unittest.skipUnless(os.environ.get('ZZMI_TEST_RDC') and os.environ.get('ZZMI_TEST_RDC_EVENT'),
                         'requires an existing D3D11 .rdc, event ID and matching RenderDoc bindings')
    def test_real_local_capture(self):
        capture = Path(os.environ['ZZMI_TEST_RDC'])
        event = int(os.environ['ZZMI_TEST_RDC_EVENT'])
        target = int(os.environ.get('ZZMI_TEST_RDC_TARGET', '0'))
        if os.environ.get('ZZMI_TEST_RDC_QRENDERDOC'):
            replay_rdc.portable_replay(Path(os.environ['ZZMI_TEST_RDC_QRENDERDOC']), capture,
                                       event, target, self.output)
            report = json.loads((self.output / 'event.json').read_text(encoding='utf-8'))
        else:
            import renderdoc
            report = replay_rdc.replay(renderdoc, capture, event, target, self.output)
        self.assertEqual(report['graphics_api'], 'D3D11')
        self.assertGreater(report['frame_counts']['actions'], 0)
        self.assertGreater((self.output / 'target.png').stat().st_size, 24)


if __name__ == '__main__':
    unittest.main()
