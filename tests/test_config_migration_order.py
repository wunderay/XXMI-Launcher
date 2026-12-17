import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'src' / 'xxmi_launcher' / 'core' / 'config_manager.py'


def load_config_migrator():
    """ConfigMigrator from source, without the Windows-only imports of config_manager."""
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'ConfigMigrator')
    namespace = {'AppConfig': object, 'log': SimpleNamespace(debug=lambda *a, **k: None)}
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(SOURCE), 'exec'), namespace)
    return namespace['ConfigMigrator']


class ConfigMigrationOrderTests(unittest.TestCase):
    def patches_run(self, old_version):
        migrator_class = load_config_migrator()
        runs = []

        class Migrator(migrator_class):
            def _run_patch_216(self):
                runs.append('2.1.6')
                return False

            def _run_patch_219(self):
                runs.append('2.1.9')
                return False

            def _run_patch_230(self):
                runs.append('2.3.0')
                return False

        config = SimpleNamespace(Launcher=SimpleNamespace(config_version=old_version))
        Migrator(config).upgrade(old_version, '99.0.0')
        return runs

    def test_older_versions_run_the_newer_patches(self):
        self.assertEqual(self.patches_run('2.1.0'), ['2.1.6', '2.1.9', '2.3.0'])
        self.assertEqual(self.patches_run('2.1.7'), ['2.1.9', '2.3.0'])
        self.assertEqual(self.patches_run('2.2.4'), ['2.3.0'])

    def test_current_versions_run_no_patch(self):
        self.assertEqual(self.patches_run('2.3.0'), [])
        self.assertEqual(self.patches_run('2.5.0'), [])

    def test_two_digit_version_parts_compare_numerically(self):
        # As strings, '2.10.0' < '2.3.0' and '2.1.10' < '2.1.6': old patches would run again and,
        # for 2.1.9, re-enable rendering enforcement the user had turned off
        self.assertEqual(self.patches_run('2.10.0'), [])
        self.assertEqual(self.patches_run('2.1.10'), ['2.3.0'])
        self.assertEqual(self.patches_run('10.0.0'), [])


if __name__ == '__main__':
    unittest.main()
