import tempfile
import unittest
from pathlib import Path

from core import mod_state_snapshot as snapshot


class SnapshotIniEncodingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'd3dx.ini'

    def directives(self, data):
        self.path.write_bytes(data)
        return [(key, value) for key, value, _ in snapshot._directives(self.path)]

    def test_cp1252_ini_of_even_length_keeps_its_directives(self):
        # Without a BOM, UTF-16 decodes almost any even-length byte string into garbage
        data = b'; caf\xe9\r\n[Include]\r\ninclude = Mods\\xy.ini\r\n'
        self.assertEqual(len(data) % 2, 0)
        self.assertEqual(self.directives(data), [('include', 'Mods\\xy.ini')])

    def test_cp1252_ini_of_odd_length_keeps_its_directives(self):
        data = b'; caf\xe9\r\n[Include]\r\ninclude = Mods\\x.ini\r\n'
        self.assertEqual(len(data) % 2, 1)
        self.assertEqual(self.directives(data), [('include', 'Mods\\x.ini')])

    def test_utf16_ini_is_still_decoded(self):
        text = '; café\r\n[Include]\r\ninclude = Mods\\xy.ini\r\n'
        expected = [('include', 'Mods\\xy.ini')]
        self.assertEqual(self.directives(text.encode('utf-16')), expected)
        self.assertEqual(self.directives(text.encode('utf-16-le')), expected)

    def test_utf8_ini_is_decoded(self):
        text = '\ufeff; café\n[Include]\ninclude = Mods\\xy.ini\n'
        self.assertEqual(self.directives(text.encode('utf-8')), [('include', 'Mods\\xy.ini')])


if __name__ == '__main__':
    unittest.main()
