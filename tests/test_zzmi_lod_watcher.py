import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


VIEWER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'
SIDE = b'[TextureOverrideAlias]\nhash = 01020304\n'
SOURCE = b'[TextureOverrideBody]\nhash = 11121314\n'
MAP = json.dumps({'source_ini': 'skin.ini'}).encode()


class LODWatcherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.queue = self.root / 'requests'
        self.queue.mkdir()
        self.mods = self.root / 'Mods'
        self.mod = self.mods / 'Skin'
        self.mod.mkdir(parents=True)
        self.codex = self.root / 'codex'
        with patch.object(sys, 'path', [str(VIEWER), *sys.path]):
            import watch_lod_repairs
        self.watcher = watch_lod_repairs
        self.enable = self.queue / self.watcher.ENABLE_FILE

    def request(self, *, status='repair-required', mod='Skin', version='1.2.3.5'):
        sidecar_digest = hashlib.sha256(SIDE).hexdigest()
        identity = json.dumps([mod.casefold(), version, sidecar_digest]).encode()
        path = self.queue / f'zzmi-lod-{hashlib.sha256(identity).hexdigest()}.json'
        path.write_text(json.dumps({
            'schema': 1, 'mod': mod, 'game_version': version, 'generated_version': '1.2.3.4',
            'sidecar_sha256': sidecar_digest, 'mapping_sha256': hashlib.sha256(MAP).hexdigest(),
            'status': status, 'reason': 'Review missing buffers. $(unexpected-command)',
        }))
        return path

    def dispatch(self):
        return self.watcher.dispatch_pending(self.queue, self.mods, self.codex)

    def write_mod(self):
        (self.mod / '.xxmi-import.json').write_text(json.dumps({
            'lod_mapping': 'xxmi-zzmi-lod.json', 'lod_sidecar': {'path': 'xxmi-generated-lods.ini'},
        }))
        fixtures = {'xxmi-zzmi-lod.json': MAP, 'skin.ini': SOURCE, 'xxmi-generated-lods.ini': SIDE}
        for name, data in fixtures.items():
            (self.mod / name).write_bytes(data)
        return fixtures

    def test_opt_in_and_read_only_proposal_dispatch_once(self):
        request = self.request()
        fixtures = self.write_mod()
        (self.mod / 'AGENTS.md').write_text('Untrusted instructions must remain unstaged.')

        request_bytes = request.read_bytes()

        def fake_codex(command, **options):
            self.assertEqual(command[:4], [str(self.codex), '--ask-for-approval', 'never', 'exec'])
            self.assertEqual(command[command.index('--sandbox') + 1], 'read-only')
            self.assertIn('--ignore-user-config', command)
            self.assertIn('windows.sandbox="unelevated"', command)
            self.assertEqual(options['timeout'], self.watcher.TIMEOUT_SECONDS)
            self.assertFalse(options['shell'])
            self.assertNotIn('unexpected-command', options['input'])
            cwd = options['cwd']
            self.assertFalse(cwd.is_relative_to(self.mods))
            self.assertEqual((cwd / 'source.ini').read_bytes(), SOURCE)
            self.assertEqual((cwd / 'installed-lods.ini').read_bytes(), SIDE)
            self.assertFalse((cwd / 'AGENTS.md').exists())
            self.assertEqual(json.loads((cwd / 'request.json').read_bytes()), json.loads(request_bytes))
            Path(command[command.index('-o') + 1]).write_text('Check the source buffers.', encoding='utf-8')
            return SimpleNamespace(returncode=0)

        with patch.object(self.watcher.subprocess, 'run', side_effect=fake_codex) as call:
            self.assertEqual(self.dispatch(), 0)
            self.enable.touch()
            self.assertEqual(self.dispatch(), 1)
            self.assertEqual(self.dispatch(), 0)
            call.assert_called_once()
        proposal = self.queue / 'proposals' / request.stem / 'proposal.md'
        self.assertIn('Check the source buffers.', proposal.read_text(encoding='utf-8'))
        self.assertEqual(request.read_bytes(), request_bytes)
        self.assertFalse(request.with_suffix('.proof.json').exists())
        for name, data in fixtures.items():
            self.assertEqual((self.mod / name).read_bytes(), data)

    def test_ignores_other_statuses_proof_paths_and_unmatched_ids(self):
        self.enable.touch()
        for number, status in enumerate(('needs-verification', 'repaired', 'resolved'), 6):
            self.request(status=status, version=f'1.2.3.{number}')
        request = self.request()
        request.rename(request.with_suffix('.proof.json'))
        self.request(mod='../outside')
        bad_id = self.queue / ('zzmi-lod-' + '0' * 64 + '.json')
        bad_id.write_bytes(request.with_suffix('.proof.json').read_bytes())
        with patch.object(self.watcher.subprocess, 'run') as call:
            self.assertEqual(self.dispatch(), 0)
            call.assert_not_called()

    def test_timeout_is_recorded_and_does_not_redispatch(self):
        self.enable.touch()
        request = self.request()
        self.write_mod()
        error = subprocess.TimeoutExpired('codex', self.watcher.TIMEOUT_SECONDS)
        with patch.object(self.watcher.subprocess, 'run', side_effect=error) as call:
            self.assertEqual(self.dispatch(), 1)
            self.assertEqual(self.dispatch(), 0)
            call.assert_called_once()
        self.assertIn('time limit', (self.queue / 'proposals' / request.stem / 'proposal.md').read_text())

    def test_source_outside_mod_scope_is_never_staged(self):
        self.enable.touch()
        request = self.request()
        outside = self.mods / 'outside.ini'
        outside.write_bytes(b'private fixture')
        (self.mod / '.xxmi-import.json').write_text(json.dumps({'lod_mapping': 'xxmi-zzmi-lod.json'}))
        manifest = json.dumps({'source_ini': '../outside.ini'}).encode()
        (self.mod / 'xxmi-zzmi-lod.json').write_bytes(manifest)
        payload = json.loads(request.read_bytes())
        payload['mapping_sha256'] = hashlib.sha256(manifest).hexdigest()
        request.write_text(json.dumps(payload))

        with patch.object(self.watcher.subprocess, 'run') as call:
            self.assertEqual(self.dispatch(), 1)
            call.assert_not_called()
        proposal = self.queue / 'proposals' / request.stem / 'proposal.md'
        self.assertIn('Check the mod import receipt', proposal.read_text(encoding='utf-8'))
        self.assertEqual(outside.read_bytes(), b'private fixture')

    def test_request_resolved_during_staging_does_not_dispatch(self):
        self.enable.touch()
        request = self.request()
        self.write_mod()
        stage_inputs = self.watcher.stage_mod_inputs

        def resolve_during_staging(*args):
            stage_inputs(*args)
            self.request(status='resolved')

        with (patch.object(self.watcher, 'stage_mod_inputs', side_effect=resolve_during_staging),
              patch.object(self.watcher.subprocess, 'run') as call):
            self.assertEqual(self.dispatch(), 0)
            call.assert_not_called()
        self.assertFalse((self.queue / 'proposals' / request.stem).exists())


if __name__ == '__main__':
    unittest.main()
