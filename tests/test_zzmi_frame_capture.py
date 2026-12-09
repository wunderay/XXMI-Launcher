import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from core import zzmi_frame_capture as capture


class ZZMIFrameCaptureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.executable = self.root / 'Program Files' / 'XXMI Tools' / capture.PRESENTMON_EXE
        self.executable.parent.mkdir(parents=True)
        self.executable.write_bytes(b'verified fixture')
        self.windows = self.root / 'Windows'
        self.system = self.windows / 'System32'
        self.output = self.root / 'Performance' / 'ZZMI'

    def test_starts_hidden_limited_capture_and_reuses_running_session(self):
        process = Mock()
        process.poll.return_value = None

        def spawn(command, **kwargs):
            self.assertEqual(command, [
                str(self.executable), '--process_name', 'ZenlessZoneZeroBeta.exe',
                '--session_name', 'XXMI-ZenlessZoneZeroBeta.exe', '--output_stdout', '--v1_metrics',
                '--no_track_input', '--no_track_gpu', '--terminate_on_proc_exit',
                '--timed', str(capture.MAX_CAPTURE_SECONDS), '--terminate_after_timed',
            ])
            self.assertEqual(kwargs['cwd'], self.system)
            self.assertEqual(kwargs['creationflags'], 0x08000200)
            self.assertEqual(kwargs['env']['SystemRoot'], str(self.windows))
            self.assertTrue(kwargs['close_fds'])
            kwargs['stdout'].write('CSV data'.encode('utf-16'))
            kwargs['stderr'].write('Log data'.encode('utf-16'))
            return process

        with (patch.object(capture, '_captures', {}),
              patch.object(capture, '_windows_locations', return_value=(self.executable, self.system, self.windows)),
              patch.object(capture, '_locked_executable') as locked,
              patch.object(capture, 'PRESENTMON_SIZE', 16),
              patch.object(capture, 'PRESENTMON_SHA256', hashlib.sha256(b'verified fixture').hexdigest()),
              patch.object(capture.subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True),
              patch.object(capture.subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x00000200, create=True),
              patch.object(capture.subprocess, 'Popen', side_effect=spawn) as start):
            locked.return_value.__enter__.return_value = b'verified fixture'
            frames = capture.start_zzmi_capture(self.output, process_name='ZenlessZoneZeroBeta.exe')
            self.assertEqual(capture.start_zzmi_capture(self.output, process_name='zenlesszonezerobeta.exe'), frames)
            locked.assert_called_once_with(self.executable)
            start.assert_called_once()

        self.assertEqual(frames.parent.parent, self.output)
        self.assertEqual(frames.read_text(encoding='utf-16'), 'CSV data')
        self.assertEqual(frames.with_name('presentmon.log').read_text(encoding='utf-16'), 'Log data')

    def test_refuses_changed_executable_before_creating_output(self):
        with (patch.object(capture, '_captures', {}),
              patch.object(capture, '_windows_locations', return_value=(self.executable, self.system, self.windows)),
              patch.object(capture, 'PRESENTMON_SIZE', 16),
              patch.object(capture, '_locked_executable') as locked,
              patch.object(capture.subprocess, 'Popen') as start):
            locked.return_value.__enter__.return_value = b'modified fixture'
            with self.assertRaisesRegex(ValueError, 'approved PresentMon release'):
                capture.start_zzmi_capture(self.output)
            start.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_refuses_non_game_target(self):
        with patch.object(capture, '_windows_locations') as locations:
            with self.assertRaisesRegex(ValueError, 'only supports'):
                capture.start_zzmi_capture(self.output, process_name='--output_file')
            locations.assert_not_called()

    def test_summarizes_dominant_game_swap_chain_and_excludes_invalid_intervals(self):
        frames = self.root / 'frames.csv'
        frames.write_text(
            'Application,ProcessID,SwapChainAddress,Dropped,msBetweenPresents,msBetweenDisplayChange\n'
            'ZenlessZoneZero.exe,42,abc,0,0,NA\n'
            'ZenlessZoneZero.exe,42,abc,0,10,10\n'
            'ZenlessZoneZero.exe,42,abc,0,15,20\n'
            'ZenlessZoneZero.exe,42,abc,0,40,40\n'
            'ZenlessZoneZero.exe,42,abc,1,60,2000\n'
            'ZenlessZoneZero.exe,42,abc,0,Inf,-1\n'
            'ZenlessZoneZero.exe,42,other,0,120,120\n'
            'ZenlessZoneZero.exe,42,other,0,120,120\n'
            'desktop.exe,43,other,0,120,120\n'
            'ZenlessZoneZero.exe,42,abc,0,5000',
            encoding='utf-16',
        )
        summary = capture.summarize_capture(frames)
        self.assertEqual(summary['process_id'], '42')
        self.assertEqual(summary['swap_chain'], 'abc')
        self.assertEqual(summary['present'], {
            'count': 4, 'median_ms': 27.5, 'p95_ms': 60, 'p99_ms': 60, 'over_threshold': 2,
        })
        self.assertEqual(summary['display'], {
            'count': 3, 'median_ms': 20, 'p95_ms': 40, 'p99_ms': 40, 'over_threshold': 1,
        })

    def test_supports_present_only_data_but_rejects_missing_schema(self):
        frames = self.root / 'frames.csv'
        frames.write_text('Unexpected,Header\n')
        with self.assertRaisesRegex(ValueError, 'completed PresentMon v1'):
            capture.summarize_capture(frames)
        frames.write_text(
            'Application,ProcessID,SwapChainAddress,Dropped,msBetweenPresents,msBetweenDisplayChange\n'
            'ZenlessZoneZero.exe,42,abc,1,40,NA\n',
            encoding='utf-8',
        )
        summary = capture.summarize_capture(frames)
        self.assertIsNone(summary['display'])
        self.assertEqual(summary['present']['count'], 1)
