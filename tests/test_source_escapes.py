import unittest
import warnings
from pathlib import Path

SOURCE_ROOT = Path(__file__).parents[1] / 'src'


class SourceEscapeTests(unittest.TestCase):
    def test_sources_compile_without_syntax_warnings(self):
        # Invalid escapes such as '\G' are a SyntaxWarning now and become errors in later Python versions
        paths = sorted(SOURCE_ROOT.rglob('*.py'))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path.relative_to(SOURCE_ROOT).as_posix()):
                with warnings.catch_warnings():
                    warnings.simplefilter('error', SyntaxWarning)
                    compile(path.read_bytes(), str(path), 'exec', dont_inherit=True)


if __name__ == '__main__':
    unittest.main()
