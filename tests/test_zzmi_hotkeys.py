from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import tempfile
import unittest


PATH = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMISkins' / 'hotkeys.py'
SPEC = spec_from_file_location('zzmi_hotkeys', PATH)
HOTKEYS = module_from_spec(SPEC)
SPEC.loader.exec_module(HOTKEYS)


class ZZMIHotkeysTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'Mods'
        self.root.mkdir()

    def test_default_key_avoids_stock_and_mod_bindings(self):
        main = self.root.parent / 'd3dx.ini'
        main.write_text('[Hunting]\nreload_config = F10\n[KeyCore]\nkey = no_modifiers X\n')
        self.assertEqual(HOTKEYS.select_hotkey(self.root), 'no_ctrl alt no_shift X')
        mod = self.root / 'Popular.ini'
        mod.write_text('[KeyCycle]\nkey = X Alt\nback = Alt+0x56\n', encoding='utf-16')
        self.assertEqual(HOTKEYS.select_hotkey(self.root), 'no_ctrl alt no_shift C')

    def test_override_cannot_collide_and_selections_remain_distinct(self):
        self.root.joinpath('Other.ini').write_text('[KeyCycle]\nkey = F7\n')
        with self.assertRaisesRegex(ValueError, 'conflicts'):
            HOTKEYS.select_hotkey(self.root, 'F7')
        first = HOTKEYS.select_hotkey(self.root)
        second = HOTKEYS.select_hotkey(self.root, used=[first])
        self.assertEqual(second, 'no_ctrl alt no_shift V')
        self.assertEqual(HOTKEYS.select_hotkey(self.root, 'Shift+Q'), 'no_ctrl no_alt shift Q')
        for chord in ('Ctrl+Shift+Q', 'Ctrl+Alt+Shift+F11', 'Ctrl+F1+F2'):
            with self.subTest(chord=chord), self.assertRaisesRegex(ValueError, 'at most two keys'):
                HOTKEYS.select_hotkey(self.root, chord)
        for chord in ('Ctrl+F11', 'Alt+P', 'Shift+9'):
            with self.subTest(chord=chord), self.assertRaisesRegex(ValueError, 'one-handed'):
                HOTKEYS.select_hotkey(self.root, chord)
        self.assertEqual(HOTKEYS.select_hotkey(self.root, 'F11'), 'no_modifiers VK_F11')
        for chord in HOTKEYS.DEFAULT_KEYS:
            key, modifiers, _ = HOTKEYS._chord(chord)
            self.assertEqual(modifiers, {'alt'})
            self.assertIn(key, HOTKEYS._LEFT_HAND_KEYS)

    def test_scan_excludes_own_output_but_includes_disabled_outfits(self):
        disabled = self.root / 'DISABLED_Alt'
        disabled.mkdir()
        disabled.joinpath('Mod.ini').write_text('[KeySkin]\nkey = Alt X\n')
        own = self.root / 'Outfits.ini'
        own.write_text('[KeyOutfits]\nkey = Alt V\n')
        inventory = HOTKEYS.scan_hotkeys(self.root, exclude=(own,))
        self.assertEqual(HOTKEYS.select_hotkey(self.root, bindings=inventory), 'no_ctrl alt no_shift V')
