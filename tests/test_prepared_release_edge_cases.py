import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.prepared_release import _StagedFile, _restore_preparation_ini


@unittest.skipIf(os.name == 'nt', 'Exercises the portable staging branch')
class StagedFileDescriptorTests(unittest.TestCase):
    def test_failed_fdopen_closes_descriptor_and_removes_staged_file(self):
        with tempfile.TemporaryDirectory() as directory:
            created = []
            real_mkstemp = tempfile.mkstemp

            def remember(*args, **kwargs):
                created.append(real_mkstemp(*args, **kwargs))
                return created[-1]

            with patch('core.prepared_release.tempfile.mkstemp', remember), \
                    patch('core.prepared_release.os.fdopen', side_effect=MemoryError):
                with self.assertRaises(MemoryError):
                    _StagedFile(Path(directory), b'payload')
            fd, name = created[0]
            with self.assertRaises(OSError):
                os.fstat(fd)
            self.assertFalse(Path(name).exists())


class RestorePreparationIniLineEndingTests(unittest.TestCase):
    def test_last_section_without_newline_does_not_merge_into_next_header(self):
        previous = b'[Constants]\nx = 1\n[ModLoading]\nmode = 1'
        current = b'[ModLoading]\nmode = 2\n[Present]\ny = 2\n'
        self.assertEqual(_restore_preparation_ini(current, previous),
                         b'[ModLoading]\nmode = 1\n[Present]\ny = 2\n')

    def test_file_without_final_newline_does_not_gain_one(self):
        previous = b'[ModLoading]\nmode = 1\n[Present]\n'
        current = b'[Present]\n[ModLoading]\nmode = 2'
        self.assertEqual(_restore_preparation_ini(current, previous),
                         b'[Present]\n[ModLoading]\nmode = 1')

    def test_appended_section_keeps_final_newline_and_crlf(self):
        previous = b'[ModLoading]\r\nmode = 1'
        current = b'[Present]\r\ny = 2'
        self.assertEqual(_restore_preparation_ini(current, previous),
                         b'[Present]\r\ny = 2\r\n[ModLoading]\r\nmode = 1')
        self.assertEqual(_restore_preparation_ini(b'[Present]\n', previous),
                         b'[Present]\n[ModLoading]\r\nmode = 1\n')

    def test_bare_header_keeps_newline_so_it_is_still_recognised(self):
        previous = b'[ModLoading]\n[Present]\n'
        current = b'[ModLoading]\nmode = 2'
        restored = _restore_preparation_ini(current, previous)
        self.assertEqual(restored, b'[ModLoading]\n')
        self.assertEqual(_restore_preparation_ini(restored, previous), restored)

    def test_unchanged_round_trip_is_byte_identical(self):
        for data in (b'[ModLoading]\nmode = 1\n[Present]\n', b'[Present]\n[ModLoading]\nmode = 1',
                     b'[ModLoading]\r\nmode = 1\r\n\r\n[Present]\r\n'):
            self.assertEqual(_restore_preparation_ini(data, data), data)


if __name__ == '__main__':
    unittest.main()
