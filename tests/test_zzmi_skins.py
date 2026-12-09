import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.ZZMISkins.build import build, compile_profile


REPO = Path(__file__).resolve().parents[1]


class TestZZMIOutfits(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.profile = self.root / 'Profile.json'
        (self.root / 'Textures').mkdir()
        for color in ('Blue', 'Green'):
            (self.root / 'Textures' / f'{color}.dds').write_bytes(b'DDS |\x00\x00\x00' + bytes(120))
        self.content = {'version': 1, 'characters': [
            {'id': 'alpha', 'key': 'F1', 'outfits': [
                {'id': 'blue', 'draws': [self.draw('0123ABCD', 'Blue')]},
                {'id': 'green', 'draws': [self.draw('0123abcd', 'Green')]},
            ]},
            {'id': 'beta', 'key': 'F2', 'outfits': [
                {'id': 'green', 'draws': [self.draw('09000000', 'Green')]},
            ]},
        ]}

    @staticmethod
    def draw(hash_value, color):
        return {'hash': hash_value, 'first_index': 15, 'index_count': 300,
                'textures': {'diffuse': f'Textures/{color}.dds'}}

    def test_two_characters_have_isolated_switches_and_vanilla(self):
        ini = compile_profile(self.content, self.root)
        alpha, beta = [part for part in ini.split('\n\n') if part.startswith('[TextureOverride')]
        self.assertEqual(ini.count('hash = 0123abcd'), 1)
        self.assertIn('global persist $outfit_alpha = 0', ini)
        self.assertIn('key = ctrl alt no_shift VK_F1\ntype = cycle\n$outfit_alpha = 0, 1, 2', ini)
        self.assertIn('key = ctrl alt no_shift VK_F2\ntype = cycle\n$outfit_beta = 0, 1', ini)
        self.assertIn('match_first_index = 15\nmatch_index_count = 300', alpha)
        self.assertIn('if $outfit_alpha == 1\n    Resource\\ZZMI\\Diffuse = ref ResourceOutfit1', alpha)
        self.assertIn('elif $outfit_alpha == 2\n    Resource\\ZZMI\\Diffuse = ref ResourceOutfit2', alpha)
        self.assertIn('if $outfit_beta == 1\n    Resource\\ZZMI\\Diffuse = ref ResourceOutfit2', beta)
        self.assertNotIn('$outfit_beta', alpha)
        self.assertNotIn('$outfit_alpha', beta)
        self.assertNotIn('== 0', alpha + beta)
        self.assertNotIn('handling = skip', ini)
        self.assertEqual(ini.count('filename = '), 2)

    def test_declines_conflicting_draws_and_hotkeys(self):
        characters = self.content['characters']
        beta = characters[1]
        beta['key'] = 'F1'
        with self.assertRaisesRegex(ValueError, 'Duplicate character key'):
            compile_profile(self.content, self.root)
        beta['key'] = 'F2'
        beta['outfits'][0]['draws'][0]['hash'] = '0123abcd'
        with self.assertRaisesRegex(ValueError, 'multiple characters'):
            compile_profile(self.content, self.root)
        draws = characters[0]['outfits'][0]['draws']
        draws.append(self.draw('0123abcd', 'Green'))
        with self.assertRaisesRegex(ValueError, 'Duplicate draw'):
            compile_profile(self.content, self.root)

    def test_declines_input_that_could_change_generated_commands(self):
        draw = self.content['characters'][0]['outfits'][0]['draws'][0]
        for alias in ('../Exit.dds', 'C:/Exit.dds', 'Textures/NUL.dds', 'Textures/Blue.dds\nrun = Other'):
            with self.subTest(alias=alias):
                draw['textures']['diffuse'] = alias
                with self.assertRaisesRegex(ValueError, 'safe, relative'):
                    compile_profile(self.content, self.root)
        draw['textures']['diffuse'] = 'Textures/Blue.dds'
        draw['run'] = 'something'
        with self.assertRaisesRegex(ValueError, 'Draw must have these fields'):
            compile_profile(self.content, self.root)
        del draw['run']
        try:
            (self.root / 'Linked.dds').symlink_to(self.root / 'Textures' / 'Blue.dds')
        except OSError:
            return  # Windows hosts may not allow unprivileged symlinks.
        draw['textures']['diffuse'] = 'Linked.dds'
        with self.assertRaisesRegex(ValueError, 'link or reparse point'):
            compile_profile(self.content, self.root)

    def test_cli_preserves_unmanaged_ini_and_unchanged_generated_file(self):
        self.profile.write_text(json.dumps(self.content), encoding='utf-8')
        output = self.root / 'Outfits.ini'
        output.write_bytes(b'[UserMod]\n')
        command = [sys.executable, str(REPO / 'tools/ZZMISkins/build.py'), str(self.profile)]
        failed = subprocess.run(command, check=False, capture_output=True, text=True)
        self.assertEqual(failed.returncode, 2)
        self.assertIn('existing INI', failed.stderr)
        self.assertEqual(output.read_bytes(), b'[UserMod]\n')
        output.unlink()
        subprocess.run(command, check=True, capture_output=True, text=True)
        os.utime(output, (1_700_000_000, 1_700_000_000))
        self.assertEqual(build(self.profile.resolve()), output.resolve())
        self.assertEqual(output.stat().st_mtime, 1_700_000_000)
        self.profile.write_text('{"version":1,"version":1}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Duplicate JSON field'):
            build(self.profile)
        self.assertEqual(output.stat().st_mtime, 1_700_000_000)


if __name__ == '__main__':
    unittest.main()
