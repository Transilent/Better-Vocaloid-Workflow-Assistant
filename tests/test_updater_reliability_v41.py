"""v4.1 updater reliability closeout: post-apply health check, rollback, and decoupled error codes."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src'), str(ROOT / 'tests')]

from tools import update_apply as ua
from vwa.app import i18n, updater, updater_errors
from vwa.state import workspace_settings

IDENTITY = {'desktop_frontend': 'quick', 'qt_version': '6.10.3'}


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_valid_root(root: Path, version: str = '4.0.5', runtime_bytes: bytes = b'{"entries":[]}') -> str:
    (root / 'dependencies').mkdir(parents=True, exist_ok=True)
    (root / 'dependencies/manifest.json').write_bytes(runtime_bytes)
    for rel in ua.QUICK_PROGRAM_REQUIRED:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel == 'version.json':
            target.write_text(json.dumps({'version': version, **IDENTITY}), encoding='utf-8')
        elif rel.endswith('.py'):
            target.write_text(f'# old {rel}\nVALUE = "{version}"\n', encoding='utf-8')
        else:
            target.write_text('import QtQuick\nItem {}\n', encoding='utf-8')
    return _sha_bytes(runtime_bytes)


def _stage_program_update(root: Path, runtime_sha: str, version: str, overrides: dict[str, bytes]) -> Path:
    files = {}
    for rel in ua.QUICK_PROGRAM_REQUIRED:
        if rel == 'version.json':
            files[rel] = json.dumps({'version': version, **IDENTITY}).encode('utf-8')
        elif rel.endswith('.py'):
            files[rel] = f'# new {rel}\nVALUE = "{version}"\n'.encode('utf-8')
        else:
            files[rel] = b'import QtQuick\nApplicationWindow {}\n'
    files.update(overrides)
    buf = io.BytesIO()
    entries = [{'file': name, 'bytes': len(data), 'sha256': _sha_bytes(data)} for name, data in files.items()]
    with zipfile.ZipFile(buf, 'w') as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        zf.writestr('update-inventory.json', json.dumps({
            'version': version, 'runtime_sha256': runtime_sha, 'entries': entries, **IDENTITY,
        }))
    blob = buf.getvalue()
    release = {
        'version': version,
        'available': True,
        'update': {
            'name': updater.UPDATE_NAME,
            'bytes': len(blob),
            'sha256': _sha_bytes(blob),
            'runtime_sha256': runtime_sha,
            **IDENTITY,
        },
    }

    def fake_download(item, target, progress, check, source):
        target.mkdir(parents=True, exist_ok=True)
        out = target / item['name']
        out.write_bytes(blob)
        return out

    return updater.prepare_update(release, root=root, downloader=fake_download)


class UpdaterReliabilityV41Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='vwa-upd-v41-', ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_post_apply_health_passes_and_records_health_verified(self):
        runtime_sha = _make_valid_root(self.root, '4.0.5')
        plan = _stage_program_update(
            self.root, runtime_sha, '4.1.0',
            {'src/vwa/app/launch.py': b'def main():\n    return 410\n'},
        )
        with patch.object(ua, 'installation_busy', return_value=''):
            result = ua.apply_update(plan)
        self.assertEqual(result['state'], 'passed')
        self.assertTrue(result['health_verified'])
        self.assertIn('return 410', (self.root / 'src/vwa/app/launch.py').read_text(encoding='utf-8'))

    def test_post_apply_syntax_health_failure_rolls_back_all_files_and_writes_structured_receipt(self):
        runtime_sha = _make_valid_root(self.root, '4.0.5')
        old_launch = (self.root / 'src/vwa/app/launch.py').read_bytes()
        old_version = (self.root / 'version.json').read_bytes()
        plan = _stage_program_update(
            self.root, runtime_sha, '4.1.0',
            {
                'src/vwa/app/launch.py': b'def broken(:\n    pass\n',
                'assets/new-extra.png': b'PNGDATA',
            },
        )
        with patch.object(ua, 'installation_busy', return_value=''), \
                patch.object(sys, 'argv', ['update_apply.py', '--plan', str(plan)]):
            rc = ua.main()
        self.assertEqual(rc, 1)
        # All modified files restored and newly added files removed
        self.assertEqual((self.root / 'src/vwa/app/launch.py').read_bytes(), old_launch)
        self.assertEqual((self.root / 'version.json').read_bytes(), old_version)
        self.assertFalse((self.root / 'assets/new-extra.png').exists())
        self.assertIsNone(updater.pending_update(self.root))

        receipt = json.loads((self.root / 'cache/updates/last-result.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt['state'], 'failed')
        self.assertEqual(receipt['error_code'], 'post_apply_health_failed')
        self.assertEqual(receipt['reason'], 'post_apply_health_failed')
        self.assertTrue(receipt['rolled_back'])
        self.assertEqual(receipt['version'], '4.1.0')
        self.assertEqual(receipt['installed_version'], '4.0.5')

    def test_post_apply_hash_tamper_triggers_automatic_rollback(self):
        runtime_sha = _make_valid_root(self.root, '4.0.5')
        old_launch = (self.root / 'src/vwa/app/launch.py').read_bytes()
        plan = _stage_program_update(
            self.root, runtime_sha, '4.1.0',
            {'src/vwa/app/launch.py': b'def ok():\n    return True\n'},
        )
        orig_verify = ua.verify_installed_health

        def tamper_then_verify(root, **kwargs):
            (Path(root) / 'src/vwa/app/launch.py').write_bytes(b'corrupted-by-av\n')
            return orig_verify(root, **kwargs)

        with patch.object(ua, 'installation_busy', return_value=''), \
                patch.object(ua, 'verify_installed_health', side_effect=tamper_then_verify):
            with self.assertRaises(ua.UpdateHealthError) as ctx:
                ua.apply_update(plan)
        self.assertEqual(ctx.exception.error_code, 'post_apply_health_failed')
        self.assertTrue(getattr(ctx.exception, 'rolled_back', False))
        self.assertEqual((self.root / 'src/vwa/app/launch.py').read_bytes(), old_launch)

    def test_runtime_patch_health_failure_rolls_back(self):
        base_dep = b'old-dep-bytes'
        new_dep = b'new-dep-bytes'
        (self.root / 'dependencies/export').mkdir(parents=True, exist_ok=True)
        (self.root / 'dependencies/export/mod.py').write_bytes(base_dep)
        base_manifest = json.dumps({
            'entries': [{'file': 'dependencies/export/mod.py', 'bytes': len(base_dep), 'sha256': _sha_bytes(base_dep)}],
        }).encode('utf-8')
        target_manifest = json.dumps({
            'entries': [{'file': 'dependencies/export/mod.py', 'bytes': len(new_dep), 'sha256': _sha_bytes(new_dep)}],
        }).encode('utf-8')
        source_sha = _make_valid_root(self.root, '4.0.5', runtime_bytes=base_manifest)
        target_sha = _sha_bytes(target_manifest)
        broken_launch = b'def broken_patch(:\n    return 0\n'
        new_ver = json.dumps({'version': '4.1.0', **IDENTITY}).encode('utf-8')
        files = {
            'dependencies/export/mod.py': new_dep,
            'dependencies/manifest.json': target_manifest,
            'src/vwa/app/launch.py': broken_launch,
            'version.json': new_ver,
        }
        entries = [{'file': name, 'bytes': len(data), 'sha256': _sha_bytes(data)} for name, data in files.items()]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            for name, data in files.items():
                zf.writestr(name, data)
            zf.writestr('runtime-patch.json', json.dumps({
                'version': '4.1.0',
                'source_runtime_sha256': source_sha,
                'target_runtime_sha256': target_sha,
                'entries': entries,
                'removed': [],
                **IDENTITY,
            }))
        blob = buf.getvalue()
        item = {
            'name': 'VWA-Runtime-Patch-v4.1.0.zip',
            'bytes': len(blob),
            'sha256': _sha_bytes(blob),
            'source_runtime_sha256': source_sha,
            'target_runtime_sha256': target_sha,
            **IDENTITY,
        }

        def fake_dl(rec, folder, progress, check, source):
            folder.mkdir(parents=True, exist_ok=True)
            out = folder / rec['name']
            out.write_bytes(blob)
            return out

        plan = ua.prepare_runtime_patch('4.1.0', item, self.root, downloader=fake_dl)
        with patch.object(ua, 'installation_busy', return_value=''):
            with self.assertRaises(ua.UpdateHealthError) as ctx:
                ua.apply_runtime_patch(plan)
        self.assertTrue(getattr(ctx.exception, 'rolled_back', False))
        self.assertEqual((self.root / 'dependencies/export/mod.py').read_bytes(), base_dep)
        self.assertEqual((self.root / 'dependencies/manifest.json').read_bytes(), base_manifest)
        self.assertEqual(json.loads((self.root / 'version.json').read_text(encoding='utf-8'))['version'], '4.0.5')

    def test_decoupled_error_codes_and_ui_recovery_copy(self):
        # Raw backend/OS errors classify into stable error codes and never leak raw strings into UI copy.
        perm_err = PermissionError(13, 'WinError 32: file locked by antivirus C:\\secret\\path')
        code = updater_errors.classify_update_error(perm_err)
        self.assertEqual(code, 'permission_or_file_lock')
        ui_msg = updater_errors.format_update_error(code)
        self.assertNotIn('WinError', ui_msg)
        self.assertNotIn('secret', ui_msg)

        # Verify zh-CN, en, and ja all render localized copy cleanly
        prev = i18n.current_language()
        try:
            i18n.set_language('en')
            en_msg = updater_errors.format_update_error('post_apply_health_failed', rolled_back=True)
            self.assertIn('rolled back', en_msg.lower())
            i18n.set_language('ja')
            ja_msg = updater_errors.format_update_error('post_apply_health_failed', rolled_back=True)
            self.assertIn('ロールバック', ja_msg)
        finally:
            i18n.set_language(prev)

        # Verify load_update_recovery + restore_update_recovery decouple raw error from UI message
        cache_dir = self.root / 'cache/updates'
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / 'last-result.json').write_text(json.dumps({
            'state': 'failed',
            'error_code': 'post_apply_health_failed',
            'reason': 'post_apply_health_failed',
            'rolled_back': True,
            'version': '4.1.0',
            'error': 'RAW_INTERNAL_STACK_TOKEN_DO_NOT_SHOW',
        }), encoding='utf-8')
        rec = workspace_settings.load_update_recovery(self.root)
        self.assertEqual(rec['last_result']['error_code'], 'post_apply_health_failed')
        self.assertTrue(rec['last_result']['rolled_back'])

        state = workspace_settings.SettingsState((('自动', 'auto'),))
        state.restore_update_recovery(rec)
        self.assertEqual(state.update['update_state'], 'failed')
        self.assertEqual(state.update['error_code'], 'post_apply_health_failed')
        self.assertNotIn('RAW_INTERNAL_STACK_TOKEN_DO_NOT_SHOW', state.update['message'])
        self.assertIn('回滚', state.update['message'])
        view = state.startup_view
        self.assertEqual(view['last_update_error_code'], 'post_apply_health_failed')
        self.assertTrue(view['last_update_rolled_back'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
