import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


def module(name, **values):
    value = types.ModuleType(name)
    value.__dict__.update(values)
    return value


class CommandFileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # Windows-only and launcher-wide modules are stubbed; the command file handler needs none of them
        stubs = {name: MagicMock() for name in (
            'winreg', 'winshell', 'pythoncom', 'core.path_manager', 'core.event_manager', 'core.config_manager',
            'core.platforms.game', 'core.config.enums', 'core.utils.process_manager', 'core.mod_manager',
            'core.prepared_loading')}
        stubs['core.package_manager'] = module('core.package_manager', Package=object, PackageMetadata=object)
        name = '_model_importer_fixture'
        path = Path(__file__).parents[1] / 'src/xxmi_launcher/core/packages/model_importers/model_importer.py'
        spec = importlib.util.spec_from_file_location(name, path)
        self.loaded = importlib.util.module_from_spec(spec)
        modules = patch.dict(sys.modules, {**stubs, name: self.loaded})
        modules.start()
        self.addCleanup(modules.stop)
        spec.loader.exec_module(self.loaded)

    def test_unknown_command_error_names_the_command(self):
        ini_path = self.root / 'auto_update.xcmd'
        ini_path.write_text('[PreLaunch]\nrename = Core/old.ini\n', encoding='utf-8')
        handler = self.loaded.ModelImporterCommandFileHandler(ini_path)

        with self.assertRaises(ValueError) as raised:
            handler.execute_command_section(self.loaded.ModelImporterCommandFileSection.PreLaunch)

        self.assertIn('rename', str(raised.exception))
        self.assertNotIn('{name}', str(raised.exception))

    def test_version_as_ints_returns_one_int_per_part(self):
        cases = (('global $version = 0.71\n', [0, 7, 1]), ('global $version = 2.10\n', [2, 1, 0]),
                 ('global $version = 1.2\n', [1, 2, 0]))
        for text, expected in cases:
            ini_path = self.root / 'main.ini'
            ini_path.write_text(text, encoding='utf-8')
            with self.subTest(text=text):
                self.assertEqual(self.loaded.Version(ini_path).as_ints(), expected)
        ini_path.write_text('global $version = 1.2\n', encoding='utf-8')
        two_part = self.loaded.Version(ini_path, pattern=r'^global \$version = (\d+)\.(\d)')
        self.assertEqual(two_part.as_ints(), [1, 2, 0])


if __name__ == '__main__':
    unittest.main()
