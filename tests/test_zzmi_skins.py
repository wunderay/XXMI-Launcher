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
        self.assertIn('key = ctrl no_alt no_shift VK_F1\ntype = cycle\n$outfit_alpha = 0, 1, 2', ini)
        self.assertIn('key = ctrl no_alt no_shift VK_F2\ntype = cycle\n$outfit_beta = 0, 1', ini)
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
        with self.assertRaisesRegex(ValueError, 'Hotkey conflicts'):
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


class TestFullZZMIOutfits(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.mods = self.root / 'ZZMI' / 'Mods'
        self.mods.mkdir(parents=True)
        (self.mods / 'Existing.ini').write_text('[KeyInUse]\nkey = ctrl no_alt no_shift VK_F11\n', encoding='utf-8')
        self.profile = self.root / 'Profile.json'
        self.output = self.root / 'ReadyOutfits'
        self.content = {'version': 2, 'characters': [
            {'id': 'alpha', 'outfits': [{'id': 'one', 'source': 'One'}, {'id': 'two', 'source': 'Two'}]},
            {'id': 'beta', 'outfits': [{'id': 'three', 'source': 'Three'}]},
        ]}
        for name, digest in [('One', '12345678'), ('Two', '12345678'), ('Three', '87654321')]:
            self.write_file(name, 'Data/Vertices.buf', b'vertices')
            self.write_file(name, 'Data/Indices.buf', b'indices')
            self.write_file(name, 'Data/Shader.hlsl', b'// fixture')
            self.write_file(name, 'Resources.ini', b'''namespace = Author\\Example
[ResourceVertices]
type = Buffer
stride = 12
filename = Data/Vertices.buf
[ResourceIndices]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = Data/Indices.buf
[CustomShaderCompute]
cs = Data/Shader.hlsl
dispatch = 1, 1, 1
[CommandListDraw]
vb0 = ResourceVertices
ib = ResourceIndices
drawindexed = 300, 0, 0
''')
            self.write_file(name, 'Merged.ini', f'''[Constants]
global $active = 0
global persist $toggle = 0
[KeyToggle]
key = J
condition = $active == 1
type = cycle
$toggle = 0, 1
[TextureOverrideDraw]
hash = {digest}
match_first_index = 42
match_index_count = 400
$active = 1
handling = skip
if $toggle
    run = CustomShader\\Author\\Example\\Compute
endif
run = CommandList\\Author\\Example\\Draw
post $active = 0
[Present]
post $active = 0
'''.encode())
            self.write_file(name, 'DISABLED_original.ini', b'[Loader]\nfilename = ignored\n')

    def write_file(self, name, relative, data):
        path = self.root / name / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def build_package(self):
        self.profile.write_text(json.dumps(self.content), encoding='utf-8')
        return build(self.profile, mods_root=self.mods, destination=self.output)

    def test_preserves_mesh_shader_and_merged_logic(self):
        self.assertEqual(self.build_package(), self.output)
        gate = (self.output / 'Switcher.ini').read_text()
        self.assertIn('key = ctrl no_alt no_shift VK_F9', gate)
        self.assertIn('key = ctrl no_alt no_shift VK_F8', gate)
        self.assertIn('$outfit_alpha = 0, 1, 2', gate)
        self.assertIn('$outfit_beta = 0, 1', gate)
        variant = self.output / 'alpha' / 'two'
        ini = (variant / 'Merged.ini').read_text()
        self.assertIn('condition = $\\XXMICuratedSkins\\outfit_alpha == 2 && ($active == 1)', ini)
        self.assertIn('[TextureOverrideDraw]\nhash = 12345678\nmatch_first_index = 42\nmatch_index_count = 400\n'
                      'match_priority = 0\nif $\\XXMICuratedSkins\\outfit_alpha == 2\n$active = 1\nhandling = skip', ini)
        self.assertIn('run = CommandList\\XXMI_alpha_two\\Author\\Example\\Draw', ini)
        self.assertIn('run = CustomShader\\XXMI_alpha_two\\Author\\Example\\Compute', ini)
        self.assertIn('post $active = 0\nendif', ini)
        self.assertIn('[Present]\nif $\\XXMICuratedSkins\\outfit_alpha == 2\npost $active = 0\nendif', ini)
        self.assertNotIn('outfit_alpha == 0', ini)
        resources = (variant / 'Resources.ini').read_text()
        self.assertIn('namespace = XXMI_alpha_two\\Author\\Example', resources)
        self.assertIn('drawindexed = 300, 0, 0', resources)
        self.assertIn('cs = Data/Shader.hlsl', resources)
        for name in ('Data/Vertices.buf', 'Data/Indices.buf', 'Data/Shader.hlsl', 'DISABLED_original.ini'):
            self.assertEqual((variant / name).read_bytes(), (self.root / 'Two' / name).read_bytes())
        self.assertNotIn('XXMICuratedSkins', (self.root / 'Two' / 'Merged.ini').read_text())

    def test_preserves_command_only_shader_entry_points(self):
        for source in ('One', 'Two'):
            self.write_file(source, 'Render.ini', b'''[ShaderOverrideExact]
hash = 1122334455667788
pre run = CommandListBefore
post run = CommandListAfter
[ShaderRegexUsesDrawHooks]
shader_model = ps_5_0
run = CommandListBefore
[CommandListBefore]
handling = skip
[CommandListAfter]
post x4 = 0
''')
        self.build_package()
        gate = 'if $\\XXMICuratedSkins\\outfit_alpha == 1'
        shader = (self.output / 'alpha/one/Render.ini').read_text()
        self.assertIn(f'[ShaderOverrideExact]\nhash = 1122334455667788\nallow_duplicate_hash = true\n{gate}\n'
                      'pre run = CommandListBefore\npost run = CommandListAfter\nendif', shader)
        self.assertIn(f'[ShaderRegexUsesDrawHooks]\nshader_model = ps_5_0\n{gate}\nrun = CommandListBefore\nendif', shader)
        self.assertIn('[CommandListBefore]\nhandling = skip', shader)

    def test_active_source_under_mods_must_be_disabled(self):
        active = self.mods / 'ActiveSource'
        (self.root / 'One').rename(active)
        first = self.content['characters'][0]['outfits'][0]
        first['source'] = str(active)
        with self.assertRaisesRegex(ValueError, 'Disable or move out the original'):
            self.build_package()
        self.assertFalse(self.output.exists())
        disabled = active.with_name('DISABLED_ActiveSource')
        active.rename(disabled)
        first['source'] = str(disabled)
        self.build_package()
        self.assertTrue((self.output / 'alpha/one/Merged.ini').is_file())

    def test_buffer_resize_requires_explicit_permission(self):
        self.write_file('One', 'Resize.ini', b'''[TextureOverrideVertexLimitRaise]
hash = 11113333
override_vertex_count = 1234
override_byte_stride = 40
''')
        with self.assertRaisesRegex(ValueError, 'allow_buffer_resize'):
            self.build_package()
        self.assertFalse(self.output.exists())
        self.content['allow_buffer_resize'] = True
        self.build_package()
        resize = (self.output / 'alpha/one/Resize.ini').read_text()
        self.assertIn('override_vertex_count = 1234\noverride_byte_stride = 40', resize)

    def test_rejects_ungateable_configuration_without_installing(self):
        for ini, message in [
                (b'[ShaderRegexPatch.Pattern]\npattern\n', 'ShaderRegex patches'),
                (b'[TextureOverrideFuzzy]\nmatch_type = Buffer\n', 'static option'),
                (b'[TextureOverrideShared]\nhash = 87654321\nhandling = skip\n', 'shared by multiple characters'),
                (b'[ResourceOutside]\nfilename = ../other.dds\n', 'outside the outfit'),
                (b'[Include]\ninclude = external.ini\n', 'Unsupported outfit section')]:
            with self.subTest(message=message):
                self.write_file('One', 'Extra.ini', ini)
                with self.assertRaisesRegex(ValueError, message):
                    self.build_package()
                self.assertFalse(self.output.exists())
                self.assertEqual(list(self.root.glob('.xxmi-outfits-*')), [])


if __name__ == '__main__':
    unittest.main()
