import tempfile
import unittest
from pathlib import Path

from core.locale_manager import LocaleEngine


class LocaleStringLoadTests(unittest.TestCase):
    def load(self, toml_text):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'strings.toml'
        path.write_text(toml_text, encoding='utf-8')
        engine = LocaleEngine(Path(temp.name))
        engine.strings, engine.src_strings = {}, {}
        with self.assertLogs('core.locale_manager', 'ERROR'):
            engine.load_file_strings(path)
        return engine

    def test_entry_without_src_reports_missing_src(self):
        engine = self.load('[good]\nsrc = "Hi {name}"\nloc = "Hallo {name}"\n\n[broken]\nloc = "Hallo"\n')
        self.assertEqual(engine.strings, {'good': 'Hallo {name}'})
        self.assertEqual(len(engine.locale_errors), 1)
        self.assertIn('missing `src` locale string', engine.locale_errors[0])

    def test_entry_without_loc_reports_missing_loc(self):
        engine = self.load('[broken]\nsrc = "Hi {name}"\n')
        self.assertEqual(engine.strings, {})
        self.assertEqual(len(engine.locale_errors), 1)
        self.assertIn('missing `loc` locale string', engine.locale_errors[0])


if __name__ == '__main__':
    unittest.main()
