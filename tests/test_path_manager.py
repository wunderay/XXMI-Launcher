import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import core.path_manager as path_manager
from core.path_manager import Paths


class PathManagerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        if os.name != 'nt':
            # Overwriting files goes through a Windows-only read-only attribute check
            patcher = mock.patch.object(path_manager, 'is_read_only', lambda path: False)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tree(self, root):
        return sorted(p.relative_to(root).as_posix() for p in root.rglob('*'))

    def test_copy_dir_to_new_destination_keeps_the_copy(self):
        src = self.base / 'src'
        (src / 'sub').mkdir(parents=True)
        (src / 'a.txt').write_text('a')
        (src / 'sub' / 'b.txt').write_text('b')
        dst = self.base / 'dst'

        Paths.copy_dir(src, dst, silent=True)

        self.assertEqual(self.tree(dst), ['a.txt', 'sub', 'sub/b.txt'])
        self.assertEqual((dst / 'sub' / 'b.txt').read_text(), 'b')
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), ['dst', 'src'])

    def test_copy_dir_merges_into_existing_destination(self):
        src = self.base / 'src'
        src.mkdir()
        (src / 'a.txt').write_text('new')
        dst = self.base / 'dst'
        dst.mkdir()
        (dst / 'a.txt').write_text('old')
        (dst / 'keep.txt').write_text('keep')

        Paths.copy_dir(src, dst, silent=True)

        self.assertEqual(self.tree(dst), ['a.txt', 'keep.txt'])
        self.assertEqual((dst / 'a.txt').read_text(), 'new')
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), ['dst', 'src'])


if __name__ == '__main__':
    unittest.main()
