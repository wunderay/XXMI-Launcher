import json
import os
import tempfile
import threading
import unittest

from pathlib import Path
from unittest import mock

from core import mod_hash_updater as updater_module
from core.mod_hash_updater import (
    BackgroundModHashUpdate, CatalogError, ModHashUpdater, UpdaterLock,
    find_hashes, parse_catalog, rewrite_hashes, version_covers,
    format_notice, mark_notice_shown, notice_details, pending_notice,
)

REPO = Path(__file__).resolve().parent.parent


def catalog(*patches, importer='ZZMI'):
    return json.dumps({'format': 1, 'importer': importer, 'patches': list(patches)}).encode()


def patch(version, rules=(), manual=()):
    return {
        'game_version': version,
        'rules': [dict(zip(('old', 'new'), rule)) if isinstance(rule, tuple) else rule for rule in rules],
        'manual': [{'hash': value, 'reason': reason} for value, reason in manual],
    }


INI = (
    b'; Agent mod\r\n'
    b'[Constants]\r\nglobal persist $outfit = 1\r\n\r\n'
    b'[TextureOverrideBody]\r\nhash = 496a781d\r\nmatch_first_index = 0\r\n\r\n'
    b'[TextureOverrideHair]\r\nhash=AABBCCDD ; hair\r\nib = ResourceHairIB\r\n'
)


class Clock:
    def __init__(self, value=1_000_000.0):
        self.value = value

    def __call__(self):
        return self.value


class UpdaterCase(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.mods = self.root / 'Mods'
        self.state = self.root / 'State'
        self.mods.mkdir()
        self.version = '3.4.0.100'
        self.catalog_bytes = catalog()
        self.fetches = 0
        self.clock = Clock()

    def tearDown(self):
        self.temp.cleanup()

    def fetch(self):
        self.fetches += 1
        if isinstance(self.catalog_bytes, Exception):
            raise self.catalog_bytes
        return self.catalog_bytes

    def mod(self, name, files):
        for relative, data in files.items():
            path = self.mods / name / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def run_updater(self, **kwargs):
        return ModHashUpdater('ZZMI', self.mods, self.state, lambda: self.version, self.fetch,
                              now=self.clock, sleep=lambda _: None, **kwargs).run()


class CatalogTests(unittest.TestCase):

    def test_shipped_catalog_is_valid(self):
        data = (REPO / 'Catalogs' / 'ZZMI' / 'mod-hash-catalog.json').read_bytes()
        parsed = parse_catalog(data, 'ZZMI')
        self.assertEqual(parsed.importer, 'ZZMI')

    def test_invalid_catalogs_are_rejected_whole(self):
        bad = [
            b'not json',
            b'[]',
            json.dumps({'format': 2, 'importer': 'ZZMI', 'patches': []}).encode(),
            catalog(importer='GIMI'),
            catalog(patch('3.4', [('496a781d', 'zzzzzzzz')])),
            catalog(patch('3.4', [('496a781d', '496A781D')])),
            catalog(patch('3.4', [('496a781d', '39538886'), ('496a781d', '11111111')])),
            catalog(patch('3.4', [('496a781d', '39538886')], [('496a781d', 'bones')])),
            catalog(patch('3.4'), patch('3.4.0')),
            catalog(patch('3.x')),
            # A chain or swap inside one patch is not idempotent, so it must go under manual
            catalog(patch('3.4', [('aaaaaaaa', 'bbbbbbbb'), ('cccccccc', 'aaaaaaaa')])),
            catalog(patch('3.4', [('aaaaaaaa', 'bbbbbbbb'), ('bbbbbbbb', 'aaaaaaaa')])),
            # Misspelled keys are not ignored
            catalog(patch('3.4', [{'old': '11111111', 'new': '22222222', 'requires-any': ['deadbeef']}])),
            json.dumps({'format': 1, 'importer': 'ZZMI', 'patchez': [], 'patches': []}).encode(),
            b' ' * (updater_module.MAX_CATALOG_BYTES + 1),
        ]
        for data in bad:
            with self.subTest(data=data[:60]):
                with self.assertRaises(CatalogError):
                    parse_catalog(data, 'ZZMI')

    def test_versions_cover_by_prefix(self):
        self.assertTrue(version_covers('3.4', '3.4.0.12345'))
        self.assertTrue(version_covers('3.4.0', '3.4.0.12345'))
        self.assertFalse(version_covers('3.4', '3.40.0.1'))
        self.assertFalse(version_covers('3.4.1', '3.4.0.1'))

    def test_steps_from_baseline_and_first_run(self):
        parsed = parse_catalog(catalog(patch('3.2', [('aaaaaaaa', 'bbbbbbbb')]), patch('3.3'),
                                       patch('3.4', [('bbbbbbbb', 'aaaaaaaa')])), 'ZZMI')
        target = parsed.covering_patch('3.4.0.1')
        self.assertEqual([p.game_version for p in parsed.steps(target, None)], ['3.4'])
        self.assertEqual([p.game_version for p in parsed.steps(target, '3.1')], ['3.2', '3.3', '3.4'])
        self.assertEqual([p.game_version for p in parsed.steps(target, '3.4')], [])
        self.assertEqual([p.game_version for p in parsed.steps(target, '3.4.0')], [])
        self.assertIsNone(parsed.covering_patch('3.5.0.1'))


class RewriteTests(unittest.TestCase):

    def test_only_hash_values_change(self):
        new, count = rewrite_hashes(INI, {'496a781d': '39538886', 'aabbccdd': '0f0f0f0f'})
        self.assertEqual(count, 2)
        self.assertEqual(new, INI.replace(b'496a781d', b'39538886').replace(b'AABBCCDD', b'0F0F0F0F'))

    def test_other_keys_and_comments_are_not_hash_lines(self):
        data = (b'[TextureOverrideX]\n; hash = 496a781d\nvb_hash = 496a781d\nhash = 496a781d1\n'
                b'match_hash = 496a781d\nhash = 496a781d')
        self.assertEqual([value for _, _, value in find_hashes(data)], ['496a781d'])
        new, count = rewrite_hashes(data, {'496a781d': '39538886'})
        self.assertEqual(count, 1)
        self.assertTrue(new.endswith(b'hash = 39538886'))
        self.assertIn(b'vb_hash = 496a781d', new)

    def test_lone_cr_line_endings(self):
        data = b'[A]\rhash = 11111111\r[B]\rhash = 11111111\r'
        new, count = rewrite_hashes(data, {'11111111': '22222222'})
        self.assertEqual((count, new), (2, data.replace(b'11111111', b'22222222')))

    def test_swap_inside_one_patch_is_simultaneous(self):
        data = b'hash = 11111111\nhash = 22222222\n'
        new, _ = rewrite_hashes(data, {'11111111': '22222222', '22222222': '11111111'})
        self.assertEqual(new, b'hash = 22222222\nhash = 11111111\n')


class RunTests(UpdaterCase):

    def test_updates_mod_and_latches_until_next_game_version(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        report = self.run_updater()
        self.assertEqual(report.status, 'updated')
        self.assertEqual(report.updated_files, ['Anby/Anby.ini'])
        self.assertEqual((self.mods / 'Anby' / 'Anby.ini').read_bytes(), INI.replace(b'496a781d', b'39538886'))

        # Days later, same game version: no request and no scan
        self.clock.value += 10 * 24 * 3600
        report = self.run_updater()
        self.assertEqual((report.status, self.fetches), ('up-to-date', 1))

        # Next patch: checked again (daily limit already passed)
        self.version = '3.5.0.1'
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]), patch('3.5', [('39538886', '12121212')]))
        report = self.run_updater()
        self.assertEqual(report.status, 'updated')
        self.assertIn(b'hash = 12121212', (self.mods / 'Anby' / 'Anby.ini').read_bytes())

    def test_at_most_one_catalog_request_per_day_including_failures(self):
        self.catalog_bytes = OSError('offline')
        self.assertEqual(self.run_updater().status, 'failed')
        self.clock.value += 3600
        report = self.run_updater()
        self.assertEqual((report.status, self.fetches), ('skipped', 1))
        self.clock.value += 24 * 3600
        self.catalog_bytes = catalog(patch('3.4'))
        self.assertEqual(self.run_updater().status, 'up-to-date')
        self.assertEqual(self.fetches, 2)

    def test_attempt_is_recorded_before_the_request(self):
        seen = []

        def crash():
            seen.append(json.loads((self.state / 'state.json').read_text()).get('last_catalog_attempt'))
            raise RuntimeError('crash')
        report = ModHashUpdater('ZZMI', self.mods, self.state, lambda: self.version, crash, now=self.clock).run()
        self.assertEqual(report.status, 'failed')
        self.assertEqual(seen, [self.clock.value])

    def test_missing_catalog_entry_waits_without_latching(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.3', [('496a781d', '39538886')]))
        report = self.run_updater()
        self.assertEqual(report.status, 'waiting')
        self.assertEqual((self.mods / 'Anby' / 'Anby.ini').read_bytes(), INI)
        self.clock.value += 25 * 3600
        self.catalog_bytes = catalog(patch('3.3', [('496a781d', '39538886')]), patch('3.4'))
        self.assertEqual(self.run_updater().status, 'up-to-date')

    def test_first_run_applies_only_the_installed_patch(self):
        self.mod('Anby', {'Anby.ini': b'[TextureOverrideA]\nhash = 11111111\n'})
        self.catalog_bytes = catalog(patch('3.3', [('11111111', '22222222')]), patch('3.4', [('22222222', '11111111')]))
        self.run_updater()
        self.assertEqual((self.mods / 'Anby' / 'Anby.ini').read_bytes(), b'[TextureOverrideA]\nhash = 11111111\n')

    def test_reversal_across_patches_from_baseline(self):
        # Mods were updated for 3.2; 3.3 changed A->B, 3.4 changed it back: the mod ends at A
        self.mod('A', {'a.ini': b'hash = aaaaaaaa\n'})
        self.mod('B', {'b.ini': b'hash = bbbbbbbb\n'})
        self.catalog_bytes = catalog(patch('3.2'))
        self.version = '3.2.0.1'
        self.run_updater()
        self.version = '3.4.0.1'
        self.clock.value += 25 * 3600
        self.catalog_bytes = catalog(patch('3.2'), patch('3.3', [('aaaaaaaa', 'bbbbbbbb')]),
                                     patch('3.4', [('bbbbbbbb', 'aaaaaaaa')]))
        self.run_updater()
        self.assertEqual((self.mods / 'A' / 'a.ini').read_bytes(), b'hash = aaaaaaaa\n')
        self.assertEqual((self.mods / 'B' / 'b.ini').read_bytes(), b'hash = aaaaaaaa\n')

    def test_manual_fix_leaves_whole_mod_unchanged_and_reports_it(self):
        self.mod('Remielle', {'main.ini': b'hash = 496a781d\n', 'parts/body.ini': b'hash = 13572468\n'})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')], [('13572468', 'needs bone repair')]))
        report = self.run_updater()
        self.assertEqual(report.manual_mods, {'Remielle': ['13572468: needs bone repair']})
        self.assertEqual((self.mods / 'Remielle' / 'main.ini').read_bytes(), b'hash = 496a781d\n')

    def test_requires_any_limits_shared_values_to_matching_mods(self):
        self.mod('Anby', {'a.ini': b'hash = 11111111\nhash = deadbeef\n'})
        self.mod('Other', {'o.ini': b'hash = 11111111\n'})
        self.catalog_bytes = catalog(patch('3.4', [{'old': '11111111', 'new': '22222222', 'requires_any': ['deadbeef']}]))
        self.run_updater()
        self.assertEqual((self.mods / 'Anby' / 'a.ini').read_bytes(), b'hash = 22222222\nhash = deadbeef\n')
        self.assertEqual((self.mods / 'Other' / 'o.ini').read_bytes(), b'hash = 11111111\n')

    def test_skips_utf16_and_generated_lod_sidecars(self):
        utf16 = '\ufeffhash = 496a781d\n'.encode('utf-16')
        self.mod('Anby', {'u.ini': utf16, 'xxmi-generated-lods.ini': b'hash = 496a781d\n'})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        report = self.run_updater()
        self.assertEqual((self.mods / 'Anby' / 'u.ini').read_bytes(), utf16)
        self.assertEqual((self.mods / 'Anby' / 'xxmi-generated-lods.ini').read_bytes(), b'hash = 496a781d\n')
        self.assertIn('Anby/u.ini', report.skipped_files)

    # 3.4 maps A->B and 3.5 maps C->A: applying 3.4 again to an updated file would turn its A into B
    TWO_PATCHES = staticmethod(lambda: catalog(patch('3.3'), patch('3.4', [('aaaaaaaa', 'bbbbbbbb')]),
                                               patch('3.5', [('cccccccc', 'aaaaaaaa')])))
    OLD = b'hash = aaaaaaaa\nhash = cccccccc\n'
    NEW = b'hash = bbbbbbbb\nhash = aaaaaaaa\n'

    def updated_for_3_3(self):
        self.version, self.catalog_bytes = '3.3.0.1', catalog(patch('3.3'))
        self.assertEqual(self.run_updater().status, 'up-to-date')
        self.version, self.catalog_bytes = '3.5.0.1', self.TWO_PATCHES()
        self.clock.value += 25 * 3600

    def interrupt_after_writes(self, count, action):
        """Run with `action(stop)` called after the given number of mod file writes."""
        stop = threading.Event()
        original = updater_module.write_atomic
        writes = []

        def write(path, data):
            original(path, data)
            if path.suffix == '.ini' and self.mods in path.parents:
                writes.append(path)
                if len(writes) == count:
                    action(stop)

        with mock.patch.object(updater_module, 'write_atomic', write):
            report = self.run_updater(stop=stop)
        return report, writes

    def test_kill_right_after_a_write_does_not_apply_a_patch_twice(self):
        self.mod('One', {'1.ini': self.OLD})
        self.updated_for_3_3()

        class Killed(BaseException):
            pass

        def kill(_):
            raise Killed()
        with self.assertRaises(Killed):
            self.interrupt_after_writes(1, kill)
        self.assertEqual((self.mods / 'One' / '1.ini').read_bytes(), self.NEW)
        self.clock.value += 25 * 3600
        self.assertEqual(self.run_updater().status, 'up-to-date')
        self.assertEqual((self.mods / 'One' / '1.ini').read_bytes(), self.NEW)

    def test_stopped_run_resumes_each_file_from_its_own_patch(self):
        self.mod('One', {'1.ini': self.OLD})
        self.mod('Two', {'2.ini': self.OLD})
        self.mod('Three', {'a.ini': self.OLD, 'b.ini': self.OLD})
        self.updated_for_3_3()
        report, writes = self.interrupt_after_writes(2, lambda stop: stop.set())
        self.assertEqual((report.status, len(writes)), ('stopped', 2))
        self.clock.value += 25 * 3600
        self.assertEqual(self.run_updater().status, 'updated')
        for path in ('One/1.ini', 'Two/2.ini', 'Three/a.ini', 'Three/b.ini'):
            self.assertEqual((self.mods / path).read_bytes(), self.NEW, path)

    def test_stopped_run_then_new_game_version_keeps_per_file_progress(self):
        self.mod('One', {'1.ini': self.OLD})
        self.mod('Two', {'2.ini': self.OLD})
        self.updated_for_3_3()
        self.interrupt_after_writes(1, lambda stop: stop.set())
        # 3.6 arrives before the 3.5 update finished: One goes 3.5 -> 3.6, Two goes 3.3 -> 3.6
        self.version = '3.6.0.1'
        self.catalog_bytes = catalog(patch('3.3'), patch('3.4', [('aaaaaaaa', 'bbbbbbbb')]),
                                     patch('3.5', [('cccccccc', 'aaaaaaaa')]), patch('3.6', [('aaaaaaaa', 'dddddddd')]))
        self.clock.value += 25 * 3600
        self.assertEqual(self.run_updater().status, 'updated')
        for path in ('One/1.ini', 'Two/2.ini'):
            self.assertEqual((self.mods / path).read_bytes(), b'hash = bbbbbbbb\nhash = dddddddd\n', path)

    def test_requires_any_sees_files_that_are_already_up_to_date(self):
        self.mod('Anby', {'a.ini': b'hash = deadbeef\n', 'b.ini': b'hash = 11111111\n'})
        self.state.mkdir()
        record = {'sha256': updater_module._sha256(b'hash = deadbeef\n'), 'patch': '3.4',
                  'prev_sha256': 'x', 'prev_patch': None}
        (self.state / 'state.json').write_text(json.dumps({'files': {'Anby/a.ini': record}}))
        self.catalog_bytes = catalog(patch('3.4', [{'old': '11111111', 'new': '22222222', 'requires_any': ['deadbeef']}]))
        self.assertEqual(self.run_updater().status, 'updated')
        self.assertEqual((self.mods / 'Anby' / 'b.ini').read_bytes(), b'hash = 22222222\n')

    def test_nested_group_folders_are_separate_mods(self):
        self.mod('Agents/Anby', {'Anby.ini': b'hash = 496a781d\n'})
        self.mod('Agents/Ellen', {'Ellen.ini': b'hash = 13572468\n', 'Parts/p.ini': b'hash = 496a781d\n'})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')], [('13572468', 'bones')]))
        report = self.run_updater()
        self.assertEqual(report.manual_mods, {'Agents/Ellen': ['13572468: bones']})
        self.assertEqual((self.mods / 'Agents/Anby/Anby.ini').read_bytes(), b'hash = 39538886\n')
        self.assertEqual((self.mods / 'Agents/Ellen/Parts/p.ini').read_bytes(), b'hash = 496a781d\n')

    def test_unreadable_file_blocks_the_latch(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        original = Path.read_bytes

        def read_bytes(path):
            if path.name == 'Anby.ini':
                raise PermissionError(13, 'denied')
            return original(path)
        with mock.patch.object(Path, 'read_bytes', read_bytes):
            self.assertEqual(self.run_updater().status, 'partial')
        self.assertNotIn('updated_for_game_version', json.loads((self.state / 'state.json').read_text()))

    def test_unlistable_folder_blocks_the_latch(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        original = os.scandir

        def scandir(path):
            if str(path).endswith('Anby'):
                raise PermissionError(13, 'denied', str(path))
            return original(path)
        with mock.patch.object(updater_module.os, 'scandir', scandir):
            report = self.run_updater()
        self.assertEqual(report.status, 'partial')
        self.assertTrue(report.errors)

    @unittest.skipIf(os.name == 'nt', 'needs symlink rights on Windows')
    def test_linked_files_and_folders_are_not_edited(self):
        library = self.root / 'Library'
        library.mkdir()
        (library / 'shared.ini').write_bytes(b'hash = 496a781d\n')
        (library / 'hard.ini').write_bytes(b'hash = 496a781d\n')
        self.mod('Anby', {'own.ini': b'hash = 496a781d\n'})
        os.symlink(library / 'shared.ini', self.mods / 'Anby' / 'shared.ini')
        os.link(library / 'hard.ini', self.mods / 'Anby' / 'hard.ini')
        os.symlink(library, self.mods / 'Linked', target_is_directory=True)
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        report = self.run_updater()
        self.assertEqual(report.updated_files, ['Anby/own.ini'])
        self.assertTrue((self.mods / 'Anby' / 'shared.ini').is_symlink())
        self.assertEqual((library / 'shared.ini').read_bytes(), b'hash = 496a781d\n')
        self.assertEqual((library / 'hard.ini').read_bytes(), b'hash = 496a781d\n')
        self.assertEqual(os.stat(self.mods / 'Anby' / 'hard.ini').st_nlink, 2)

    def test_state_that_cannot_be_saved_stops_before_mods_are_written(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        with mock.patch.object(updater_module, '_save_json', side_effect=OSError(28, 'disk full')):
            report = self.run_updater()
        self.assertIn(report.status, ('stopped', 'failed'))
        self.assertEqual((self.mods / 'Anby' / 'Anby.ini').read_bytes(), INI)

    def test_damaged_state_values_are_ignored(self):
        self.state.mkdir()
        (self.state / 'state.json').write_text(json.dumps(
            {'last_catalog_attempt': 'yesterday', 'files': ['x'], 'updated_for_patch': 7, 'staged': {'a': 1}}))
        self.catalog_bytes = catalog(patch('3.4'))
        self.assertEqual(self.run_updater().status, 'up-to-date')

    def test_locked_file_is_staged_and_written_on_the_next_run(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        original = updater_module.write_atomic

        def busy(path, data):
            if path.name == 'Anby.ini':
                raise PermissionError(13, 'in use')
            original(path, data)

        with mock.patch.object(updater_module, 'write_atomic', busy):
            report = self.run_updater()
        self.assertEqual((report.status, report.staged_files), ('partial', ['Anby/Anby.ini']))
        self.assertEqual((self.mods / 'Anby' / 'Anby.ini').read_bytes(), INI)

        # Next launch (within the daily limit): the staged file is written without a new request
        report = self.run_updater()
        self.assertEqual(report.applied_staged_files, ['Anby/Anby.ini'])
        self.assertEqual(self.fetches, 1)
        self.assertIn(b'hash = 39538886', (self.mods / 'Anby' / 'Anby.ini').read_bytes())
        # A later check completes the latch without editing the file again
        self.clock.value += 25 * 3600
        self.assertEqual(self.run_updater().status, 'up-to-date')
        self.assertEqual((self.mods / 'Anby' / 'Anby.ini').read_bytes().count(b'39538886'), 1)

    def test_staged_file_is_dropped_if_the_mod_changed_meanwhile(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        original = updater_module.write_atomic
        with mock.patch.object(updater_module, 'write_atomic',
                               lambda path, data: (_ for _ in ()).throw(PermissionError(13, 'busy'))
                               if path.name == 'Anby.ini' else original(path, data)):
            self.run_updater()
        (self.mods / 'Anby' / 'Anby.ini').write_bytes(b'hash = 12345678\n')
        report = self.run_updater()
        self.assertEqual(report.applied_staged_files, [])
        self.assertEqual((self.mods / 'Anby' / 'Anby.ini').read_bytes(), b'hash = 12345678\n')

    def test_file_changed_between_plan_and_write_is_left_alone(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        original_plan = ModHashUpdater._plan_mod

        def plan_then_edit(files, parsed, target):
            result = original_plan(files, parsed, target)
            (self.mods / 'Anby' / 'Anby.ini').write_bytes(b'user edit\n')
            return result

        with mock.patch.object(ModHashUpdater, '_plan_mod', staticmethod(plan_then_edit)):
            report = self.run_updater()
        self.assertEqual(report.status, 'partial')
        self.assertEqual((self.mods / 'Anby' / 'Anby.ini').read_bytes(), b'user edit\n')

    def test_unknown_game_version_does_nothing(self):
        self.version = None
        self.assertEqual(self.run_updater().status, 'skipped')
        self.assertEqual(self.fetches, 0)

    def test_report_is_written(self):
        self.catalog_bytes = catalog(patch('3.4'))
        self.run_updater()
        report = json.loads((self.state / 'last-run.json').read_text())
        self.assertEqual(report['status'], 'up-to-date')


class NoticeTests(UpdaterCase):

    def test_updated_run_leaves_a_notice_with_counts_and_patch(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.mod('Ellen', {'Ellen.ini': b'hash = 496a781d\nhash = 496a781d\n'})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        self.assertEqual(self.run_updater().status, 'updated')
        notice = pending_notice(self.state)
        self.assertIsNotNone(notice)
        self.assertEqual(notice.details['updated_files'], ['Anby/Anby.ini', 'Ellen/Ellen.ini'])
        message = notice.message()
        self.assertIn('game patch 3.4: **2** (3 hash changes)', message)
        self.assertIn('last\\-run.json', message)
        self.assertNotIn('manual fix', message)

    def test_notice_is_shown_once(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        self.run_updater()
        notice = pending_notice(self.state)
        self.assertTrue(mark_notice_shown(self.state, notice.key))
        self.assertIsNone(pending_notice(self.state))
        # The same outcome written again (other timing) is not shown again
        report = json.loads((self.state / 'notice.json').read_text())
        report['seconds'] = 99.0
        (self.state / 'notice.json').write_text(json.dumps(report))
        self.assertIsNone(pending_notice(self.state))
        # A new outcome is shown
        report['updated_files'].append('Ellen/Ellen.ini')
        (self.state / 'notice.json').write_text(json.dumps(report))
        self.assertIsNotNone(pending_notice(self.state))

    def test_later_quiet_runs_keep_an_unshown_notice(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        self.run_updater()
        # Quick launches after the update: up to date, nothing to tell, the notice stays
        self.assertEqual(self.run_updater().status, 'up-to-date')
        self.assertEqual(json.loads((self.state / 'last-run.json').read_text())['status'], 'up-to-date')
        self.assertEqual(pending_notice(self.state).details['updated_files'], ['Anby/Anby.ini'])

    def test_report_written_before_notices_existed_is_shown(self):
        self.state.mkdir()
        (self.state / 'last-run.json').write_text(json.dumps(
            {'status': 'updated', 'catalog_patch': '3.4', 'updated_files': ['A/a.ini'], 'hash_changes': 1}))
        self.assertIn('**1** (1 hash changes)', pending_notice(self.state).message())

    def test_manual_mods_are_listed_and_capped(self):
        manual = {f'Mod{index}': [f'0000000{index}: needs a remap'] for index in range(5)}
        details = notice_details({'status': 'up-to-date', 'manual_mods': manual})
        message = format_notice(details, limit=3)
        self.assertIn('left unchanged: **5**', message)
        self.assertIn('- **Mod0**: 00000000: needs a remap', message)
        self.assertIn('- **Mod2**', message)
        self.assertNotIn('Mod3', message)
        self.assertIn('- and 2 more', message)

    def test_manual_fix_from_a_run_is_reported(self):
        self.mod('Remielle', {'main.ini': b'hash = 13572468\n'})
        self.catalog_bytes = catalog(patch('3.4', [], [('13572468', 'needs bone repair')]))
        self.assertEqual(self.run_updater().status, 'up-to-date')
        self.assertIn('**Remielle**: 13572468: needs bone repair', pending_notice(self.state).message())

    def test_locked_and_staged_files_are_reported(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        original = updater_module.write_atomic

        def busy(path, data):
            if path.name == 'Anby.ini':
                raise PermissionError(13, 'in use')
            original(path, data)

        with mock.patch.object(updater_module, 'write_atomic', busy):
            self.assertEqual(self.run_updater().status, 'partial')
        notice = pending_notice(self.state)
        self.assertEqual(notice.details['waiting_files'], ['Anby/Anby.ini'])
        self.assertIn('in use or changed during the update: **1**', notice.message())

    def test_unreadable_file_is_reported_as_waiting(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        original = Path.read_bytes

        def read_bytes(path):
            if path.name == 'Anby.ini':
                raise PermissionError(13, 'denied')
            return original(path)
        with mock.patch.object(Path, 'read_bytes', read_bytes):
            self.run_updater()
        self.assertEqual(pending_notice(self.state).details['waiting_files'], ['Anby/Anby.ini'])

    def test_nothing_to_say(self):
        for report in (
            {'status': 'up-to-date'},
            {'status': 'skipped', 'reason': 'catalog was checked less than 24 hours ago'},
            {'status': 'waiting', 'updated_files': ['A/a.ini']},
            {'status': 'not-run'},
            {'status': 'failed', 'reason': 'catalog unavailable'},
            {'status': 'updated', 'skipped_files': {'A/a.ini': 'UTF-16 files are not edited'}},
            {'status': 'partial', 'updated_files': 'A/a.ini', 'manual_mods': ['x'], 'staged_files': {}},
            ['not', 'a', 'report'],
            None,
        ):
            with self.subTest(report=report):
                self.assertIsNone(notice_details(report))

    def test_quiet_runs_write_no_notice(self):
        self.catalog_bytes = catalog(patch('3.4'))
        self.run_updater()
        self.version = None
        self.run_updater()
        self.assertFalse((self.state / 'notice.json').exists())
        self.assertIsNone(pending_notice(self.state))

    def test_damaged_files_never_raise(self):
        self.state.mkdir()
        for data in (b'{not json', b'\xff\xfe\x00', b'[]', json.dumps({'status': 'updated', 'updated_files': [1, None],
                                                                        'hash_changes': 'many'}).encode()):
            with self.subTest(data=data):
                (self.state / 'notice.json').write_bytes(data)
                self.assertIsNone(pending_notice(self.state))
        (self.state / 'notice.json').write_text(json.dumps({'status': 'updated', 'updated_files': ['A/a.ini'],
                                                            'hash_changes': True}))
        (self.state / 'notified.json').write_bytes(b'garbage')
        self.assertIn('(0 hash changes)', pending_notice(self.state).message())
        self.assertIsNone(pending_notice(self.root / 'missing'))

    def test_notice_save_failure_does_not_break_the_run(self):
        self.mod('Anby', {'Anby.ini': INI})
        self.catalog_bytes = catalog(patch('3.4', [('496a781d', '39538886')]))
        with mock.patch.object(updater_module, 'notice_details', side_effect=RuntimeError('boom')):
            self.assertEqual(self.run_updater().status, 'updated')
        self.assertFalse((self.state / 'notice.json').exists())

    def test_markup_in_names_is_shown_as_text(self):
        details = notice_details({'status': 'updated', 'catalog_patch': '3.4', 'updated_files': ['x'],
                                  'manual_mods': {'<b>Evil</b> {title} **x**': ['1234abcd: [link](http://x)']}})
        message = format_notice(details)
        self.assertNotIn('<b>', message)
        self.assertNotIn('{title}', message)
        self.assertNotIn('](', message)
        self.assertIn('&lt;b&gt;Evil&lt;/b&gt; \\{title\\} \\*\\*x\\*\\*', message)


class LockTests(unittest.TestCase):

    def test_second_run_is_skipped_while_locked(self):
        with tempfile.TemporaryDirectory() as temp:
            lock = UpdaterLock(Path(temp) / 'lock')
            self.assertTrue(lock.acquire())
            self.assertFalse(UpdaterLock(Path(temp) / 'lock').acquire())
            lock.release()
            self.assertTrue(UpdaterLock(Path(temp) / 'lock').acquire())

    def test_lock_of_dead_process_is_taken_over(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'lock'
            path.write_text('999999999')
            with mock.patch.object(updater_module, '_pid_alive', return_value=False):
                self.assertTrue(UpdaterLock(path).acquire())

    def test_young_lock_without_owner_is_held(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'lock'
            path.write_text('')
            self.assertFalse(UpdaterLock(path).acquire())
            self.assertTrue(path.exists())

    def test_permission_error_means_not_acquired(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(updater_module.os, 'open', side_effect=PermissionError(13, 'pending delete')):
                self.assertFalse(UpdaterLock(Path(temp) / 'lock').acquire())


class BackgroundTests(UpdaterCase):

    def test_background_run_never_raises_into_caller(self):
        broken = mock.Mock(run=mock.Mock(side_effect=RuntimeError('boom')))
        with self.assertLogs('core.mod_hash_updater', 'ERROR'):
            job = BackgroundModHashUpdate.start(broken)
            job.join(5)
        self.assertFalse(job.thread.is_alive())
        self.assertIsNone(job.report)

    def test_background_run_reports(self):
        self.catalog_bytes = catalog(patch('3.4'))
        finished = []
        job = BackgroundModHashUpdate.start(
            ModHashUpdater('ZZMI', self.mods, self.state, lambda: self.version, self.fetch, now=self.clock),
            on_finish=finished.append)
        job.join(5)
        self.assertEqual(finished[0].status, 'up-to-date')
        self.assertTrue(job.thread.daemon)


    def test_exit_grace_period_stops_a_slow_run_between_files(self):
        release = threading.Event()

        class Slow:
            stop = threading.Event()

            def run(self):
                while not self.stop.is_set() and not release.is_set():
                    self.stop.wait(0.01)
                return updater_module.RunReport(status='stopped')

        slow = Slow()
        BackgroundModHashUpdate.start(slow)
        self.assertTrue(BackgroundModHashUpdate.finish_running(timeout=0.05))
        self.assertTrue(slow.stop.is_set())
        self.assertEqual(BackgroundModHashUpdate.running, set())


class LauncherWiringTests(unittest.TestCase):

    def test_launch_starts_update_after_mod_optimization_without_waiting(self):
        source = (REPO / 'src' / 'xxmi_launcher' / 'core' / 'game_launcher.py').read_text(encoding='utf-8')
        launch = source[source.index('    def launch('):source.index('    def start_mod_hash_update(')]
        optimize = launch.index('Events.Fire(Events.ModelImporter.OptimizeMods())')
        start = launch.index('self.start_mod_hash_update(game_exe_path)')
        injector = launch.index('MigotoInjector(injector_context)')
        self.assertLess(optimize, start)
        self.assertLess(start, injector)
        self.assertNotIn('.join(', launch)

    def test_fetch_url_reads_local_catalog_and_caps_size(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'catalog.json'
            path.write_bytes(b'x' * (updater_module.MAX_CATALOG_BYTES + 10))
            self.assertEqual(len(updater_module.fetch_url(str(path))), updater_module.MAX_CATALOG_BYTES + 1)

    def test_fetch_url_refuses_plain_http(self):
        with self.assertRaises(ValueError):
            updater_module.fetch_url('http://example.invalid/catalog.json')

    def test_notice_waits_for_idle_launcher_is_non_modal_and_skips_quick_launch(self):
        source = (REPO / 'src' / 'xxmi_launcher' / 'core' / 'application.py').read_text(encoding='utf-8')
        init = source[source.index('    def __init__('):source.index('    def initialize_gui(')]
        # Quick launch returns before the GUI (and so the notice) is set up
        quick = init.index('if self.args.nogui:')
        self.assertLess(quick, init.index('self.launch()'))
        self.assertLess(init.index('self.launch()'), init.index('self.initialize_gui()'))

        gui = source[source.index('    def initialize_gui('):source.index('    def _check_zzmi_downloads(')]
        schedule = gui.index('self.gui.after(3000, self._show_mod_hash_notice)')
        self.assertIn('if not self.args.nogui', gui[gui.rindex('\n\n', 0, schedule):schedule])
        self.assertLess(schedule, gui.index('self.gui.open()'))

        notice = source[source.index('    def _show_mod_hash_notice('):source.index('    def _import_zzmi_downloads(')]
        self.assertIn('modal=False', notice)
        self.assertNotIn('modal=True', notice)
        self.assertNotIn('wait_window', notice)
        self.assertNotIn('run_as_thread', notice)
        for busy in ('self.is_locked', 'update_running', 'message_frame is not None', 'SettingsFrame',
                     'BackgroundModHashUpdate.running', 'thread.is_alive()'):
            self.assertIn(busy, notice)
        self.assertLess(notice.index('if busy:'), notice.index('show_messagebox('))
        self.assertLess(notice.index('show_messagebox('), notice.index('mark_notice_shown('))
        self.assertIn('except Exception:', notice)

    def test_launcher_and_notice_share_the_state_folder(self):
        source = (REPO / 'src' / 'xxmi_launcher' / 'core' / 'game_launcher.py').read_text(encoding='utf-8')
        self.assertIn('state_path=state_path_for(Paths.App.Root, importer)', source)
        self.assertEqual(updater_module.state_path_for(Path('root'), 'ZZMI'), Path('root') / 'Mod Hash Updates' / 'ZZMI')


if __name__ == '__main__':
    unittest.main()
