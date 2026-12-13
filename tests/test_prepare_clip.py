import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(find_spec('numpy'), 'NumPy is required to prepare clips.')
class PrepareClipTests(unittest.TestCase):
    def setUp(self):
        package = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'
        modules = patch.object(sys, 'path', [str(package), *sys.path])
        modules.start()
        self.addCleanup(modules.stop)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.body = self.root / 'body.blk'
        self.motion = self.root / 'motion.blk'
        self.body.write_bytes(b'mesh archive')
        self.motion.write_bytes(b'animation archive')
        self.output = self.root / 'library' / 'walk'
        self.game = Mock(work=self.root, texture_ids={})
        self.game.export.return_value = {}
        self.game.run.side_effect = self.export
        self.calls = []

    def export(self, block, target, options):
        kind = options[1].split(':')[0]
        self.calls.append((kind, block))
        if kind == 'GameObject':
            target /= 'CAB-fixture'
            filename = 'object.json'
            content = json.dumps({'m_SkinnedMeshRenderer': {'m_Mesh': {'Name': 'Body'}, 'm_Materials': []}})
        else:
            target /= kind
            filename = 'walk.anim' if kind == 'AnimationClip' else 'body.json'
            content = '{}' if kind == 'Mesh' else 'clip'
        target.mkdir(parents=True)
        if kind != 'Material':
            (target / filename).write_text(content)

    def test_extracts_only_animation_from_second_archive(self):
        from prepare_clip import prepare
        with patch('prepare_clip.ClipPreview') as preview:
            prepare(self.game, self.body, 'Body', 'walk', self.output, clip_archive=self.motion)
        spec = json.loads((self.output / 'manifest.json').read_text())
        self.assertEqual(spec['clip_archive_sha256'], hashlib.sha256(self.motion.read_bytes()).hexdigest())
        self.assertEqual(spec['archive_sha256'], hashlib.sha256(self.body.read_bytes()).hexdigest())
        self.assertEqual(self.calls, [('Mesh', self.body), ('AnimationClip', self.motion),
                                     ('GameObject', self.body), ('Material', self.body)])
        preview.assert_called_once()
        self.assertEqual((self.output / spec['clip']).read_text(), 'clip')

    def test_invalid_rig_leaves_output_available_for_retry(self):
        from prepare_clip import prepare
        with patch('prepare_clip.ClipPreview', side_effect=ValueError('palette mismatch')):
            with self.assertRaisesRegex(ValueError, 'palette mismatch'):
                prepare(self.game, self.body, 'Body', 'walk', self.output)
        self.assertFalse(self.output.exists())
        with patch('prepare_clip.ClipPreview'):
            prepare(self.game, self.body, 'Body', 'walk', self.output)
        self.assertTrue((self.output / 'manifest.json').is_file())
        self.calls.clear()
        with self.assertRaises(FileExistsError):
            prepare(self.game, self.body, 'Body', 'walk', self.output)
        self.assertFalse(self.calls)

    def test_renderer_cab_disambiguates_shared_mesh(self):
        from prepare_clip import prepare
        def two_renderers(block, out, options):
            self.export(block, out, options)
            if options[1] == 'GameObject:Both':
                extra = out / 'CAB-alternate'
                extra.mkdir()
                (extra / 'other.json').write_bytes((out / 'CAB-fixture' / 'object.json').read_bytes())
        self.game.run.side_effect = two_renderers
        with patch('prepare_clip.ClipPreview'):
            with self.assertRaisesRegex(ValueError, '--source-cab'):
                prepare(self.game, self.body, 'Body', 'walk', self.output)
            prepare(self.game, self.body, 'Body', 'walk', self.output, source_cab='CAB-alternate')
        spec = json.loads((self.output / 'manifest.json').read_text())
        self.assertEqual(spec['source_cab'], 'CAB-alternate')

    def test_texture_alias_requires_unique_matching_block_path_id(self):
        from prepare_clip import export_referenced_texture
        cache = self.root / 'texture'
        cache.mkdir()
        self.game.texture_ids = {-8: 'opaque'}
        self.game.objects = {'Texture2D': {'opaque': ('opaque', self.body)}}
        rows = [{'Type': 'Texture2D', 'PathID': -8, 'Name': 'Weapon_Normal'},
                {'Type': 'Texture2D', 'PathID': 17, 'Name': 'Other_Normal'}]

        def extract(block, out, options):
            self.assertEqual(block, self.body)
            if '--map_op' in options:
                (out / 'textures.json').write_text(json.dumps({'assets': rows}, indent=2))
                return
            self.assertEqual(options[options.index('--names') + 1], '^Weapon_Normal$')
            (out / 'Texture2D').mkdir()
            (out / 'Texture2D' / 'Weapon_Normal.png').touch()

        self.game.run.side_effect = extract
        path, receipt = export_referenced_texture(self.game, -8, cache)
        self.assertTrue(path.is_file())
        self.assertEqual(receipt['path_id'], '-8')
        rows.append({'Type': 'Texture2D', 'PathID': -8, 'Name': 'Conflicting_Normal'})
        self.assertIsNone(export_referenced_texture(self.game, -8, cache))
