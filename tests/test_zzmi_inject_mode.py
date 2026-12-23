"""Exercise the launch decision without starting a process or loading a DLL."""
import ast
import importlib.util
import logging
import unittest
from dataclasses import dataclass, field, fields
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import Mock, patch

from core.config.enums import (
    GameLaunch, InjectMode, InjectModeLegacy, ProcessPriority, ProcessStartMethodLegacy, StartMethod, WindowMode,
)
from core.platforms.game import Game


CORE = Path(__file__).resolve().parents[1] / 'src' / 'xxmi_launcher' / 'core'


def load_settings():
    # Keep the Windows-only imports, launcher singleton and native loader out of the fixture.
    scope = dict(globals(), AppConfig=object, log=logging.getLogger(__name__), Config=SimpleNamespace(),
                 DllInjector=Mock(), Events=Mock())
    for source, name in (
        ('packages/model_importers/model_importer.py', 'ModelImporterConfig'),
        ('packages/model_importers/zzmi_package.py', 'ZZMIConfig'),
        ('config_manager.py', 'ConfigMigrator'),
        ('packages/migoto_package.py', 'InjectorContext'),
        ('packages/migoto_package.py', 'MigotoInjector'),
        ('game_launcher.py', 'GameLauncher'),
    ):
        path = CORE / source
        tree = ast.parse(path.read_text(encoding='utf-8'))
        node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)
        if name == 'GameLauncher':
            node.body = [n for n in node.body if getattr(n, 'name', None) == 'get_injector_context']
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    return SimpleNamespace(**scope)


class ZZMIInjectModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = load_settings()

    def context(self, importer):
        importer.importer_folder = str(CORE)
        self.settings.Config.Active = SimpleNamespace(Importer=importer)
        launcher = self.settings.GameLauncher()
        launcher.xxmi_injector = SimpleNamespace(package_path=CORE)
        return launcher.get_injector_context('fixture.exe')

    def test_fresh_and_saved_settings_exclude_desktop_hook(self):
        config = self.settings.ZZMIConfig
        self.assertEqual(config.supported_inject_modes, (InjectMode.DIRECT, InjectMode.SKIP))
        self.assertNotIn('supported_inject_modes', {f.name for f in fields(config)})
        for importer in (config(), config(xxmi_dll_inject_mode=InjectMode.HOOK),
                         config(xxmi_dll_inject_mode=InjectMode.DIRECT)):
            self.assertIs(importer.xxmi_dll_inject_mode, InjectMode.DIRECT)
            self.assertFalse(self.context(importer).use_hook)

    @unittest.skipUnless(importlib.util.find_spec('cattrs'), 'requires the launcher config converter')
    def test_saved_hook_round_trips_as_direct(self):
        from core.config.serialization import converter

        saved = {'xxmi_dll_inject_mode': 'HOOK', 'supported_inject_modes': ['HOOK'], 'process_timeout': 45}
        config = converter.structure(saved, self.settings.ZZMIConfig)
        result = converter.unstructure(config)
        self.assertEqual(result['xxmi_dll_inject_mode'], 'DIRECT')
        self.assertNotIn('supported_inject_modes', result)
        self.assertEqual(result['process_timeout'], 45)

    def test_stale_in_memory_hook_cannot_reach_loader(self):
        importer = self.settings.ZZMIConfig()
        importer.xxmi_dll_inject_mode = InjectMode.HOOK
        context = self.context(importer)
        factory = self.settings.DllInjector
        with self.settings.MigotoInjector(context) as injector:
            injector.run()
            injector.verify()
        factory.assert_called_once_with(injector_lib_path=context.injector_path, load_hook=False, load_inject=True)
        factory.return_value.hook_library.assert_not_called()
        factory.return_value.inject_libraries.assert_called_once_with(
            [context.xxmi_dll_path], 'fixture.exe', timeout=importer.process_timeout)

    def test_skip_preserves_explicit_extra_libraries(self):
        importer = self.settings.ZZMIConfig(xxmi_dll_inject_mode=InjectMode.SKIP)
        self.assertIsNone(self.context(importer))
        importer.extra_libraries_enabled = True
        extra = CORE / 'fixture.dll'
        importer.extra_libraries = str(extra)
        with patch.object(Path, 'is_file', return_value=True):
            context = self.context(importer)
            self.assertFalse(context.use_hook)
            self.assertEqual(context.inject_dll_paths, [extra])
            self.assertFalse(importer.is_xxmi_dll_used())

    def test_legacy_hook_migration_respects_each_importer(self):
        for config, expected in ((self.settings.ZZMIConfig, InjectMode.DIRECT),
                                 (self.settings.ModelImporterConfig, InjectMode.HOOK)):
            importer = config(custom_launch_enabled=True, custom_launch_inject_mode=InjectModeLegacy.HOOK)
            package = SimpleNamespace(Importer=importer)
            app = SimpleNamespace(Importers=SimpleNamespace(fixture=package))
            self.settings.ConfigMigrator(app)._run_patch_230()
            self.assertIs(importer.xxmi_dll_inject_mode, expected)
            self.assertEqual(self.context(importer).use_hook, expected is InjectMode.HOOK)
