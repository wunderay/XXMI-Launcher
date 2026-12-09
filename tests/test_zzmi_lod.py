import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from core.zzmi_lod import (
    LOD_MAP_NAME, LOD_SIDECAR_NAME, inspect_archive_lods, prepare_archive_lods,
    read_lod_breakage_proof, write_lod_repair_request,
)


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
        self.save_mapping()
        return prepare_archive_lods(self.root, game_version)

    def save_mapping(self):
        data = json.dumps(self.mapping).encode('utf-8')
        (self.root / LOD_MAP_NAME).write_bytes(data)
        return hashlib.sha256(data).hexdigest()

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

    def test_version_change_only_records_one_stable_pending_request(self):
        sidecar = self.prepare()
        original = sidecar.read_bytes()
        self.assertEqual(inspect_archive_lods(self.root, GAME_VERSION, sidecar).status, 'healthy')
        new_version = '1.2.3.5'
        initial = inspect_archive_lods(self.root, new_version, sidecar)
        self.assertEqual(initial.status, 'needs-verification')
        self.assertIsNone(initial.replacement)
        request_dir = self.root / 'requests'
        request_kwargs = dict(mod_name='Example Skin', game_version=new_version)
        request = write_lod_repair_request(request_dir, health=initial, **request_kwargs)
        same_request = write_lod_repair_request(request_dir, health=initial, **request_kwargs)
        self.assertEqual(request, same_request)
        self.mapping['game_version'] = new_version
        self.alias['target']['hash'] = '11224455'
        self.save_mapping()
        changed = inspect_archive_lods(self.root, new_version, sidecar)
        self.assertEqual(changed.status, 'needs-verification')
        self.assertIsNone(changed.replacement)
        self.assertEqual(write_lod_repair_request(request_dir, health=changed, **request_kwargs), request)
        report = json.loads(request.read_bytes())
        self.assertEqual(report['mapping_sha256'], changed.mapping_sha256)
        self.assertEqual(sidecar.read_bytes(), original)

    def test_matching_new_version_mapping_preserves_identical_overrides(self):
        sidecar = self.prepare()
        original = sidecar.read_bytes()
        self.mapping['game_version'] = '1.2.3.5'
        self.save_mapping()
        health = inspect_archive_lods(self.root, '1.2.3.5', sidecar)
        self.assertEqual(health.status, 'healthy')
        self.assertEqual(sidecar.read_bytes(), original)

    def test_inspection_reports_missing_referenced_buffer(self):
        source_data = SOURCE_INI + b'vb0 = ResourcePosition\n\n[ResourcePosition]\nfilename = buffers/skin.buf\n'
        self.source.write_bytes(source_data)
        self.mapping['source_sha256'] = hashlib.sha256(source_data).hexdigest()
        sidecar = self.prepare()
        health = inspect_archive_lods(self.root, '1.2.3.5', sidecar)
        self.assertEqual(health.status, 'repair-required')
        self.assertIn('buffers/skin.buf', health.reason)
        self.assertIsNone(health.replacement)
        (self.root / 'buffers').mkdir()
        (self.root / 'buffers' / 'skin.buf').write_bytes(b'replacement buffer')
        self.assertEqual(inspect_archive_lods(self.root, GAME_VERSION, sidecar).status, 'healthy')

    def test_requires_verified_draw_evidence_and_replacement_mapping(self):
        sidecar = self.prepare()
        original = sidecar.read_bytes()
        new_version = '1.2.3.5'
        failed_selector = self.alias['target'].copy()
        self.mapping['game_version'] = new_version
        self.alias['target']['hash'] = '11224455'
        proof_file = self.root / 'repair.proof.json'
        self.assertIsNone(read_lod_breakage_proof(proof_file))
        proof_data = dict(schema=1, game_version=new_version,
                          sidecar_sha256=hashlib.sha256(original).hexdigest(),
                          mapping_sha256=self.save_mapping(), failed_selector=failed_selector)

        def inspect_with_proof():
            proof_file.write_bytes(json.dumps(proof_data).encode('utf-8'))
            return inspect_archive_lods(self.root, new_version, sidecar, read_lod_breakage_proof(proof_file))

        replacement = inspect_with_proof().replacement
        self.assertEqual(replacement[0], sidecar)
        self.assertIn(b'hash = 11224455', replacement[1])
        self.assertNotIn(b'hash = AABBCCDD', replacement[1])
        self.assertEqual(sidecar.read_bytes(), original)

        self.alias['target']['hash'] = '99887766'
        self.save_mapping()
        self.assertIsNone(inspect_with_proof().replacement)
        self.alias['target']['hash'] = 'AABBCCDD'
        proof_data['mapping_sha256'] = self.save_mapping()
        self.assertIsNone(inspect_with_proof().replacement)
        self.alias['target']['hash'] = '11224455'
        self.alias['lod'] = 2
        proof_data['mapping_sha256'] = self.save_mapping()
        self.assertIsNone(inspect_with_proof().replacement)

    def test_same_build_draw_evidence_does_not_allow_automatic_replacement(self):
        sidecar = self.prepare()
        failed_selector = self.alias['target'].copy()
        original = sidecar.read_bytes()
        self.alias['target']['hash'] = '11224455'
        proof_file = self.root / 'repair.proof.json'
        proof_file.write_bytes(json.dumps(dict(schema=1, game_version=GAME_VERSION,
                                               sidecar_sha256=hashlib.sha256(original).hexdigest(),
                                               mapping_sha256=self.save_mapping(),
                                               failed_selector=failed_selector)).encode('utf-8'))
        result = inspect_archive_lods(self.root, GAME_VERSION, sidecar, read_lod_breakage_proof(proof_file))
        self.assertEqual(result.status, 'repair-required')
        self.assertIsNone(result.replacement)


if __name__ == '__main__':
    unittest.main()
