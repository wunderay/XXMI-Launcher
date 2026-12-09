import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from core.zzmi_lod import LOD_MAP_NAME, LOD_SIDECAR_NAME, prepare_archive_lods


SOURCE_INI = b'''namespace = Example\\Skin

[Constants]
global $enabled = 1

[TextureOverrideBody]
hash = 11223344
match_first_index = 0
match_index_count = 9
if $enabled
    run = CommandListBody
endif

[CommandListBody]
handling = skip
'''
GAME_VERSION = '1.2.3.4'


class ZZMILodTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'skin.ini'
        self.source.write_bytes(SOURCE_INI)
        self.alias = dict(lod=1, section='TextureOverrideBody', target={
            'hash': 'AABBCCDD', 'match_first_index': 12, 'match_index_count': 3,
        })
        self.mapping = dict(schema=1, game_version=GAME_VERSION, source_ini='skin.ini',
                            source_sha256=hashlib.sha256(SOURCE_INI).hexdigest(), aliases=[self.alias])

    def prepare(self, game_version=GAME_VERSION):
        (self.root / LOD_MAP_NAME).write_text(json.dumps(self.mapping), encoding='utf-8')
        return prepare_archive_lods(self.root, game_version)

    def test_unmapped_archive_does_not_generate_lod_override(self):
        self.assertIsNone(prepare_archive_lods(self.root))

    def test_sidecar_preserves_namespace_mod_logic_and_source_bytes(self):
        self.mapping['aliases'].append(dict(lod=2, section='TextureOverrideBody', target={
            'hash': 'ddeeffaa', 'match_first_index': 4, 'match_index_count': 6,
        }))
        sidecar = self.prepare()
        self.assertEqual(sidecar, self.root / LOD_SIDECAR_NAME)
        self.assertEqual(self.source.read_bytes(), SOURCE_INI)
        generated = sidecar.read_bytes()
        self.assertTrue(generated.startswith(b'namespace = Example\\Skin\n'))
        self.assertIn(b'hash = AABBCCDD\nmatch_first_index = 12\nmatch_index_count = 3', generated)
        self.assertIn(b'hash = ddeeffaa\nmatch_first_index = 4\nmatch_index_count = 6', generated)
        self.assertEqual(generated.count(b'if $enabled\n    run = CommandListBody\nendif'), 2)
        self.assertEqual(self.prepare().read_bytes(), generated)

    def test_game_version_and_source_digest_are_required(self):
        for version in (None, '1.2.3.5'):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, 'installed game version'):
                self.prepare(version)
        self.source.write_bytes(SOURCE_INI + b'\n')
        with self.assertRaisesRegex(ValueError, 'source INI bytes'):
            self.prepare()
        self.assertFalse((self.root / LOD_SIDECAR_NAME).exists())

    def test_refuses_broad_or_overlapping_targets(self):
        self.alias['target'].pop('match_index_count')
        with self.assertRaisesRegex(ValueError, 'broaden'):
            self.prepare()
        self.alias['target']['match_index_count'] = 3
        other = self.root / 'other.INI'
        other.write_text('[TextureOverrideElse]\nhash = aabbccdd\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Conflicting ZZMI LOD target'):
            self.prepare()
        other.unlink()
        self.mapping['aliases'].append(dict(self.alias, lod=2))
        with self.assertRaisesRegex(ValueError, 'Conflicting ZZMI LOD target'):
            self.prepare()
        self.assertFalse((self.root / LOD_SIDECAR_NAME).exists())

    def test_index_ranges_select_distinct_draws_with_the_same_hash(self):
        self.mapping['aliases'].append(dict(lod=1, section='TextureOverrideBody', target={
            'hash': 'AABBCCDD', 'match_first_index': 15, 'match_index_count': 3,
        }))
        sidecar = self.prepare()
        self.assertEqual(sidecar.read_bytes().count(b'[TextureOverrideXXMILod_'), 2)

    def test_refuses_paths_and_existing_sidecar_changes(self):
        self.mapping['source_ini'] = '../skin.ini'
        with self.assertRaisesRegex(ValueError, 'enabled INI'):
            self.prepare()
        self.mapping['source_ini'] = 'skin.ini'
        sidecar = self.root / LOD_SIDECAR_NAME
        sidecar.write_text('; user-authored', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'different content'):
            self.prepare()
        self.assertEqual(sidecar.read_text(encoding='utf-8'), '; user-authored')

    def test_refuses_implicit_namespace_and_unhandled_source_matchers(self):
        for old, new, error in (
                (b'namespace = Example\\Skin', b'; implicit namespace', 'explicit namespace'),
                (b'match_index_count = 9', b'match_index_count = >9', 'non-exact'),
                (b'match_index_count = 9', b'match_first_vertex = 9', 'Unsupported')):
            data = SOURCE_INI.replace(old, new)
            self.source.write_bytes(data)
            self.mapping['source_sha256'] = hashlib.sha256(data).hexdigest()
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                self.prepare()


if __name__ == '__main__':
    unittest.main()
