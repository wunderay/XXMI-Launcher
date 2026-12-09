import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from core.zzmi_mod_inbox import ZZMIInbox


class ZZMIInboxTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.inbox = root / 'Downloads'
        self.mods = root / 'Custom ZZMI' / 'Mods'
        self.inbox.mkdir()
        self.mods.mkdir(parents=True)
        self.watcher = ZZMIInbox(self.inbox, self.mods.parent)

    def archive(self, name, entries):
        path = self.inbox / name
        with ZipFile(path, 'w') as archive:
            for entry, value in entries.items():
                archive.writestr(entry, value)
        return path

    def scan_twice(self):
        self.watcher.poll(lambda: True)
        self.watcher.poll(lambda: True)

    def test_stable_zip_is_installed_once_and_original_remains(self):
        archive = self.archive('skin.ZIP', {'Mesh/mod.ini': '[ResourceMesh]\nfilename = draw.buf',
                                           'Mesh/draw.buf': b'test data'})
        self.watcher.poll(lambda: True)
        self.assertEqual(list(self.mods.iterdir()), [])
        self.watcher.poll(lambda: True)
        installed = self.mods / 'skin' / 'Mesh' / 'draw.buf'
        self.assertEqual(installed.read_bytes(), b'test data')
        self.assertTrue(archive.is_file())
        installed.write_bytes(b'user edit')
        self.watcher = ZZMIInbox(self.inbox, self.mods.parent)
        self.scan_twice()
        self.assertEqual(installed.read_bytes(), b'user edit')

    def test_changed_download_must_settle_again(self):
        original = self.archive('skin.zip', {'mod.ini': '[TextureOverrideBody]'})
        before = original.stat()
        self.watcher.poll(lambda: True)
        self.archive('skin.zip', {'mod.ini': '[TextureOverrideBody]\nhash = 12345678'})
        os.utime(original, ns=(before.st_atime_ns, before.st_mtime_ns + 10**9))
        self.watcher.poll(lambda: True)
        self.assertFalse((self.mods / 'skin').exists())
        self.watcher.poll(lambda: True)
        self.assertTrue((self.mods / 'skin' / 'mod.ini').is_file())

    def test_existing_override_keeps_download_disabled(self):
        (self.mods / 'original.ini').write_text('[TextureOverrideBody]\nhash = 0xAABBCCDD\n')
        self.archive('outfit.zip', {'mod.ini': '[TextureOverrideOtherName]\nhash = aabbccdd ; component\n'})
        self.scan_twice()
        self.assertTrue((self.mods / 'DISABLED_outfit' / 'mod.ini').exists())
        self.assertFalse((self.mods / 'outfit').exists())
        self.assertEqual(len(list(self.mods.iterdir())), 2)

    def test_untrusted_archive_entries_never_reach_mods(self):
        link = ZipInfo('link.dds')
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for index, entries in enumerate(({'../escaped.ini': 'text'}, {'d3dx.ini': 'text'},
                                         {'mod.ini': 'text', 'tool.exe': 'binary'},
                                         {'mod.ini': 'text', link: 'outside'},
                                         {'A/mod.ini': 'text', 'a/file.dds': 'data'})):
            self.archive(f'bad-{index}.zip', entries)
        self.scan_twice()
        self.assertEqual(list(self.mods.iterdir()), [])
        self.assertEqual(list(self.mods.parent.iterdir()), [self.mods])

    def test_cancel_before_publish_leaves_mods_and_zip_intact(self):
        archive = self.archive('skin.zip', {'mod.ini': '[ResourceModel]'})
        self.watcher.poll(lambda: True)
        with patch('core.zzmi_mod_inbox.override_hashes', side_effect=lambda *_: iter(())) as scan:
            self.watcher.poll(lambda: not scan.called)
        self.assertEqual(list(self.mods.iterdir()), [])
        self.assertTrue(archive.is_file())
        self.watcher.poll(lambda: True)
        self.assertTrue((self.mods / 'skin' / 'mod.ini').exists())

    def test_lod_generation_stays_inside_the_stage(self):
        self.archive('skin.zip', {'nested/mod.ini': '[ResourceModel]', 'nested/xxmi-zzmi-lod.json': '{}'})
        with patch('core.zzmi_lod.prepare_archive_lods') as prepare:
            def generate(root, version):
                self.assertEqual(version, '1.2.3.4')
                self.assertEqual(list(self.mods.iterdir()), [])
                (root / 'generated.ini').write_text('[TextureOverrideGenerated]')
            prepare.side_effect = generate
            self.watcher.poll(lambda: True, lambda: '1.2.3.4')
            self.watcher.poll(lambda: True, lambda: '1.2.3.4')
        self.assertTrue((self.mods / 'skin' / 'nested' / 'generated.ini').exists())

    def test_generated_sidecar_follows_game_version_at_launch(self):
        import hashlib
        import json

        from core.zzmi_lod import LOD_SIDECAR_NAME
        from core.zzmi_mod_inbox import sync_installed_lods

        source = b'namespace = Demo\n[TextureOverrideBody]\nhash = 12345678\nrun = CommandListBody\n'
        mapping = {'schema': 1, 'source_ini': 'mod.ini', 'game_version': '1.2.3.4',
                   'source_sha256': hashlib.sha256(source).hexdigest(),
                   'aliases': [{'lod': 1, 'section': 'TextureOverrideBody', 'target': {'hash': 'aabbccdd'}}]}
        self.archive('skin.zip', {'mod.ini': source, 'xxmi-zzmi-lod.json': json.dumps(mapping)})
        self.scan_twice()
        mod = self.mods / 'skin'
        generated = mod / LOD_SIDECAR_NAME
        self.assertFalse(generated.exists())
        sync_installed_lods(self.mods.parent, lambda: '1.2.3.4')
        self.assertIn(b'hash = aabbccdd', generated.read_bytes())
        previous = generated.read_bytes()
        sync_installed_lods(self.mods.parent, lambda: '1.2.3.5')
        self.assertFalse(generated.exists())
        self.assertEqual(next(mod.glob('DISABLED_*')).read_bytes(), previous)
        self.assertEqual((mod / 'mod.ini').read_bytes(), source)
        sync_installed_lods(self.mods.parent, lambda: '1.2.3.4')
        self.assertEqual(generated.read_bytes(), previous)
