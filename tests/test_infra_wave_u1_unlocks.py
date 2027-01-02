"""Wave U1 L1 regression suite covering Infra/Paths/Locks/Startup/Updater/Settings/MCP unlocks (I-1..I-7)."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
for _p in (SRC, ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

try:
    import PySide6  # noqa: F401
    _HAS_PYSIDE6 = True
except ImportError:
    _HAS_PYSIDE6 = False


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TestI1SoftwareRenderTrap(unittest.TestCase):
    def test_requires_two_consecutive_crashes_within_10_min_and_version_clears_fallback(self):
        from vwa.ui import quick_app

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data_root = Path(tmp)
            with patch.dict(os.environ, {'VWA_TESTING': '0'}), \
                 patch.object(quick_app, '_current_app_version', return_value='4.3.3'):
                # Launch 1: clean start -> hardware rendering, writes crash_count=0
                sw1, fb1 = quick_app._begin_graphics_probe(data_root, appearance={'render_backend': 'auto'})
                self.assertEqual((sw1, fb1), (False, False))

                # Launch 2 after 1st crash before first frame: still hardware rendering (crash_count=1 < 2)
                sw2, fb2 = quick_app._begin_graphics_probe(data_root, appearance={'render_backend': 'auto'})
                self.assertEqual((sw2, fb2), (False, False))
                probe_data = json.loads(quick_app._startup_probe_path(data_root).read_text(encoding='utf-8'))
                self.assertEqual(probe_data['crash_count'], 1)

                # Launch 3 after 2nd consecutive crash within 10 min: triggers auto-fallback
                sw3, fb3 = quick_app._begin_graphics_probe(data_root, appearance={'render_backend': 'auto'})
                self.assertEqual((sw3, fb3), (True, True))
                self.assertEqual(os.environ.get('VWA_RENDER_FALLBACK'), '1')

                # First frame reached in fallback -> stamps fallback_confirmed with app_version
                quick_app._mark_graphics_probe_ok(data_root, auto_fallback=True)
                confirmed = json.loads(quick_app._startup_probe_path(data_root).read_text(encoding='utf-8'))
                self.assertEqual(confirmed['state'], 'fallback_confirmed')
                self.assertEqual(confirmed['app_version'], '4.3.3')

                # Same version stays in fallback
                sw4, fb4 = quick_app._begin_graphics_probe(data_root, appearance={'render_backend': 'auto'})
                self.assertEqual((sw4, fb4), (True, True))
                quick_app._mark_graphics_probe_ok(data_root, auto_fallback=True)

            # App version bump automatically clears sticky fallback_confirmed and re-probes GPU!
            with patch.dict(os.environ, {'VWA_TESTING': '0'}), \
                 patch.object(quick_app, '_current_app_version', return_value='4.3.4'):
                sw5, fb5 = quick_app._begin_graphics_probe(data_root, appearance={'render_backend': 'auto'})
                self.assertEqual((sw5, fb5), (False, False))
                self.assertNotIn('VWA_RENDER_FALLBACK', os.environ)

            # Stale crash older than 10 minutes (>600s) does not count toward fallback
            probe = quick_app._startup_probe_path(data_root)
            probe.write_text(json.dumps({
                'state': 'starting', 'crash_count': 1, 'app_version': '4.3.4',
                'pid': 1, 'ts': time.time() - 700,
            }), encoding='utf-8')
            with patch.dict(os.environ, {'VWA_TESTING': '0'}), \
                 patch.object(quick_app, '_current_app_version', return_value='4.3.4'):
                sw6, fb6 = quick_app._begin_graphics_probe(data_root, appearance={'render_backend': 'auto'})
                self.assertEqual((sw6, fb6), (False, False))
            os.environ.pop('VWA_RENDER_FALLBACK', None)


class TestI2ManifestSha256Trap(unittest.TestCase):
    def test_roformer_manifest_mirror_change_does_not_invalidate_model(self):
        from vwa.app import component_health

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            comp_dir = base / 'bs-roformer' / 'current-cuda'
            (comp_dir / 'weights').mkdir(parents=True)
            (comp_dir / 'packages/torch').mkdir(parents=True)
            w_bytes = b'roformer-weight-payload'
            c_bytes = b'torch-init-payload'
            (comp_dir / 'weights/model.ckpt').write_bytes(w_bytes)
            (comp_dir / 'packages/torch/__init__.py').write_bytes(c_bytes)
            manifest = base / 'roformer.json'
            spec = {
                'component': 'bs-roformer',
                'weights': [{
                    'name': 'weights/model.ckpt',
                    'bytes': len(w_bytes),
                    'sha256': _sha256(w_bytes),
                    'mirrors': [{'id': 'r2', 'url': 'https://old.example.com/model.ckpt', 'priority': 10}],
                }],
            }
            manifest.write_text(json.dumps(spec), encoding='utf-8')
            (comp_dir / 'installed.json').write_text(json.dumps({
                'runtime': 'cuda',
                'probe': {'torch': '2.7.1+cu128'},
                'critical_files': [{'file': 'packages/torch/__init__.py', 'bytes': len(c_bytes), 'sha256': _sha256(c_bytes)}],
                'manifest_sha256': '0' * 64,  # Stale whole-file manifest SHA
                'source_sha256': {'weights/model.ckpt': _sha256(w_bytes)},
            }), encoding='utf-8')

            # Mirror URL/priority changed -> still metadata_ready AND full verified!
            spec['weights'][0]['mirrors'][0]['url'] = 'https://new-cdn.example.com/model.ckpt'
            spec['weights'][0]['mirrors'][0]['priority'] = 1
            manifest.write_text(json.dumps(spec), encoding='utf-8')
            meta = component_health.metadata_status(comp_dir, manifest)
            self.assertTrue(meta['metadata_ready'], meta)
            full = component_health.verify_component(comp_dir, manifest)
            self.assertTrue(full['verified'], full)

            # Actual weight SHA change IS still caught!
            spec['weights'][0]['sha256'] = 'f' * 64
            manifest.write_text(json.dumps(spec), encoding='utf-8')
            changed = component_health.metadata_status(comp_dir, manifest)
            self.assertFalse(changed['metadata_ready'])
            self.assertTrue(any(e['code'] == 'asset_sha256_mismatch' for e in changed['errors']))

    def test_roformer_onnx_manifest_sibling_change_does_not_invalidate(self):
        from vwa.preparation import roformer_onnx_component as roc

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            comp_dir = base / 'current-fp16_10s'
            (comp_dir / 'packages/onnxruntime/capi').mkdir(parents=True)
            w_bytes = b'onnx-weight'
            cfg_bytes = b'yaml: 1'
            rt1 = b'init'
            rt2 = b'pyd'
            (comp_dir / 'model.onnx').write_bytes(w_bytes)
            (comp_dir / 'config.yaml').write_bytes(cfg_bytes)
            (comp_dir / 'packages/onnxruntime/__init__.py').write_bytes(rt1)
            (comp_dir / 'packages/onnxruntime/capi/onnxruntime_pybind11_state.pyd').write_bytes(rt2)
            manifest = base / 'roformer-onnx.json'
            spec = {
                'weights': {'fp16_10s': {'name': 'model.onnx', 'bytes': len(w_bytes), 'sha256': _sha256(w_bytes)}},
                'config': {'name': 'config.yaml', 'bytes': len(cfg_bytes), 'sha256': _sha256(cfg_bytes)},
                'duality_kara2': {'note': 'updated-sibling-entry'},
            }
            manifest.write_text(json.dumps(spec), encoding='utf-8')
            (comp_dir / 'installed.json').write_text(json.dumps({
                'precision': 'fp16_10s',
                'probe': {'onnxruntime': '1.27.0'},
                'shared_runtime': False,
                'manifest_sha256': '0' * 64,
                'source_sha256': {'model.onnx': _sha256(w_bytes), 'config.yaml': _sha256(cfg_bytes)},
                'critical_files': [
                    {'file': 'packages/onnxruntime/__init__.py', 'bytes': len(rt1), 'sha256': _sha256(rt1)},
                    {'file': 'packages/onnxruntime/capi/onnxruntime_pybind11_state.pyd', 'bytes': len(rt2), 'sha256': _sha256(rt2)},
                ],
            }), encoding='utf-8')
            with patch.object(roc, 'MANIFEST', manifest):
                res = roc._metadata_check_tree(comp_dir, 'fp16_10s')
                self.assertTrue(res['ready'])


class TestI3ReparseAppdataUnc(unittest.TestCase):
    def test_appdata_substring_and_unc_and_junction_validation(self):
        from vwa.app import common, vwa_paths

        self.assertFalse(vwa_paths.is_windows_system_dir(r'D:\Projects\AppData\Songs'))
        self.assertFalse(vwa_paths.is_windows_system_dir(r'E:\MyAppData\Vocals'))
        self.assertTrue(vwa_paths.is_windows_system_dir(r'C:\Windows\System32'))
        self.assertTrue(vwa_paths.is_windows_system_dir(r'C:\ProgramData\VWA'))
        self.assertTrue(vwa_paths.is_windows_system_dir(r'C:\$Recycle.Bin\item'))

        # User-selected UNC/SMB NAS path is allowed; device/drive-relative/malformed UNC still blocked.
        self.assertEqual(common.validate_job_root(r'\\nas\music\vwa-jobs'), Path(r'\\nas\music\vwa-jobs'))
        for bad in (r'\\.\PhysicalDrive0', r'\??\C:\Songs', 'C:relative', r'\\onlyhost', 'C:\\'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                common.validate_job_root(bad)

        # Junction pointing to normal user directory is allowed; junction pointing to Windows system dir blocked!
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            target = base / 'real-jobs'
            target.mkdir()
            link = base / 'linked-jobs'
            if os.name == 'nt':
                subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(link), str(target)],
                               check=True, capture_output=True)
            else:
                link.symlink_to(target, target_is_directory=True)
            unrelated = Path(r'Z:\VWA-Install-Dummy')
            with patch.object(common, 'ROOT', unrelated), \
                 patch.object(common, 'effective_data_root', return_value=unrelated / 'data'), \
                 patch.object(common, 'effective_components_root', return_value=unrelated / 'components'):
                self.assertEqual(common.validate_job_root(link), link)

                with patch.object(common.os.path, 'realpath', return_value=r'C:\Windows\System32'):
                    with self.assertRaises(ValueError):
                        common.validate_job_root(link)


class TestI4LocksMcpUpdateExit(unittest.TestCase):
    def test_mcp_vs_desktop_installation_busy_message(self):
        from tools import update_apply as ua

        with patch.object(ua, 'running_application_pids', return_value=[99901]), \
             patch.object(ua, '_is_mcp_server_pid', return_value=True):
            msg = ua.installation_busy(ROOT)
            self.assertIn('MCP', msg)
            self.assertNotIn('已经打开的助手', msg)

        with patch.object(ua, 'running_application_pids', return_value=[99902]), \
             patch.object(ua, '_is_mcp_server_pid', return_value=False):
            msg = ua.installation_busy(ROOT)
            self.assertIn('已经打开的助手', msg)

    def test_is_live_vwa_desktop_pid_rejects_foreign_host_and_dead_pid(self):
        from vwa.ui import quick_runtime

        self.assertFalse(quick_runtime._is_live_vwa_desktop_pid(0, ''))
        self.assertFalse(quick_runtime._is_live_vwa_desktop_pid(os.getpid(), ''))
        self.assertFalse(quick_runtime._is_live_vwa_desktop_pid(999999, 'DIFFERENT-HOST-XYZ'))

    def test_process_control_shortens_grace_on_app_closing(self):
        from vwa.app import process_control

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            process_control.set_app_closing(False)
            try:
                def trigger_close():
                    time.sleep(0.4)
                    process_control.set_app_closing(True)

                t = threading.Thread(target=trigger_close, daemon=True)
                t.start()
                started = time.monotonic()
                with self.assertRaises(InterruptedError):
                    process_control.run_process(
                        [sys.executable, '-c', 'import time; time.sleep(30)'],
                        job, 'test-close-grace', cooperative=True,
                    )
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 12.0, f'Closing grace took too long: {elapsed:.2f}s')
            finally:
                process_control.set_app_closing(False)

    def test_main_qml_confirm_exit_closes_auxiliary_dialogs(self):
        text = (ROOT / 'src/quick_ui/Main.qml').read_text(encoding='utf-8')
        for token in ('userManualLoader', 'shortcutSheet', 'diagnosticsLoader', 'yearRecapLoader'):
            self.assertIn(f'{token}.item.close()', text)


class TestI5ConfigCommitDownloadSidecar(unittest.TestCase):
    def test_higher_schema_config_backs_up_once_and_preserves_unknown_keys(self):
        from vwa.app import vwa_config

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.json'
            future_doc = {
                'schema_version': 99,
                'theme': 'dark',
                'future_experimental_flag': {'enabled': True, 'depth': 7},
                'general': {'theme': 'dark', 'future_nested': 'keep-me'},
            }
            cfg_path.write_text(json.dumps(future_doc), encoding='utf-8')
            vwa_config.save_config_changes({'theme': 'light'}, root)
            bak = root / 'config.json.v99.bak'
            self.assertTrue(bak.is_file())
            self.assertEqual(json.loads(bak.read_text(encoding='utf-8'))['theme'], 'dark')

            saved = json.loads(cfg_path.read_text(encoding='utf-8'))
            self.assertEqual(saved['schema_version'], 99)
            self.assertEqual(saved['general']['theme'], 'light')
            self.assertEqual(saved['future_experimental_flag'], {'enabled': True, 'depth': 7})
            self.assertEqual(saved['general']['future_nested'], 'keep-me')

            # Second write does NOT overwrite the original v99 backup
            vwa_config.save_config_changes({'theme': 'system'}, root)
            self.assertEqual(json.loads(bak.read_text(encoding='utf-8'))['theme'], 'dark')

    def test_multi_file_commit_auto_cleans_stale_previous_when_targets_intact(self):
        from vwa.app.multi_file_commit import commit_file_pair

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            d = Path(tmp)
            targets = [d / 'lead.wav', d / 'backing.wav']
            staging = [d / 'lead.pending.wav', d / 'backing.pending.wav']
            stale = d / 'lead.previous.wav'
            for p in targets:
                p.write_bytes(b'old-intact')
            stale.write_bytes(b'stale-backup')
            staging[0].write_bytes(b'new-lead')
            staging[1].write_bytes(b'new-backing')

            receipt = commit_file_pair(staging, targets)
            self.assertEqual(receipt['schema'], 1)
            self.assertEqual(targets[0].read_bytes(), b'new-lead')
            self.assertEqual(targets[1].read_bytes(), b'new-backing')
            self.assertFalse(stale.exists())

    def test_sequential_partial_keeps_longer_prefix_without_error(self):
        from vwa.app.parallel_download import sequential_partial

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp)
            item = {'name': 'model.bin', 'bytes': 100, 'sha256': 'a' * 64}
            stage = folder / 'model.bin.segments'
            stage.mkdir()
            (stage / 'segments.json').write_text(json.dumps({
                'bytes': 100, 'sha256': 'a' * 64, 'segment_bytes': 20, 'lengths': [20, 10, 0, 0, 0],
            }), encoding='utf-8')
            (stage / 'data.part').write_bytes(b'D' * 100)
            partial = folder / 'model.bin.partial'
            partial.write_bytes(b'P' * 12)  # Shorter than 30-byte data.part prefix

            sequential_partial(item, folder)
            self.assertEqual(partial.read_bytes(), b'D' * 30)
            self.assertFalse(stage.exists())

            # Now test when .partial is already longer (50 > 20)
            stage.mkdir()
            (stage / 'segments.json').write_text(json.dumps({
                'bytes': 100, 'sha256': 'a' * 64, 'segment_bytes': 20, 'lengths': [20, 0, 0, 0, 0],
            }), encoding='utf-8')
            (stage / 'data.part').write_bytes(b'X' * 100)
            partial.write_bytes(b'L' * 50)
            sequential_partial(item, folder)
            self.assertEqual(partial.read_bytes(), b'L' * 50)
            self.assertFalse(stage.exists())

    def test_exclusive_sidecar_reentrancy_and_winerror5_retry(self):
        from vwa.app import vwa_io

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            lock_path = Path(tmp) / 'test.lock'
            # Nested same-thread acquisition succeeds immediately without deadlock
            with vwa_io.exclusive_sidecar(lock_path, blocking=True, timeout=0.5):
                with vwa_io.exclusive_sidecar(lock_path, blocking=True, timeout=0.5):
                    self.assertTrue(vwa_io.locked(Path(tmp)) is False)  # locked() checks run.lock

            # Transient WinError 5 retries and succeeds
            real_open = open
            attempts = {'n': 0}

            def flaky_open(file, mode='r', *args, **kwargs):
                if str(file).endswith('retry.lock') and attempts['n'] < 2:
                    attempts['n'] += 1
                    err = PermissionError(13, 'Access denied')
                    err.winerror = 5
                    raise err
                return real_open(file, mode, *args, **kwargs)

            with patch('builtins.open', side_effect=flaky_open), \
                 patch.object(vwa_io.time, 'sleep', lambda _s: None):
                with vwa_io.exclusive_sidecar(Path(tmp) / 'retry.lock', blocking=True, timeout=1.0):
                    pass
            self.assertEqual(attempts['n'], 2)


class TestI6ScopedCleanCertifiHeadroom(unittest.TestCase):
    def test_storage_clean_scopes_locks_per_target(self):
        from vwa.state import storage
        from vwa.app import vwa_io

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job_a = root / 'jobs/a'
            job_b = root / 'jobs/b'
            for j in (job_a, job_b):
                (j / 'temp').mkdir(parents=True)
                (j / 'request.json').write_text('{}', encoding='utf-8')
                (j / 'temp/work.bin').write_bytes(b'x' * 64)

            with patch.object(storage, 'ROOT', root), \
                 patch.object(storage, 'job_directories', return_value=[job_a, job_b]):
                # Hold lock ONLY on job_a; clean both targets -> job_b cleaned, job_a skipped!
                with vwa_io.exclusive_sidecar(job_a / 'run.lock'):
                    report = {}
                    # candidates() omits locked job_a; test direct lock transition between scan & clean
                    with patch.object(storage, 'candidates', return_value=[
                        {'kind': 'temp', 'title': 'A', 'path': job_a / 'temp', 'bytes': 64},
                        {'kind': 'temp', 'title': 'B', 'path': job_b / 'temp', 'bytes': 64},
                    ]):
                        freed = storage.clean([job_a / 'temp', job_b / 'temp'], report=report)
                self.assertEqual(freed, 64)
                self.assertEqual(report['cleaned'], 1)
                self.assertEqual(report['skipped_locked'], 1)
                self.assertTrue((job_a / 'temp').exists())
                self.assertFalse((job_b / 'temp').exists())

    def test_pooled_urlopen_certifi_fallback_and_redirect_double_slash(self):
        from vwa.app import http_transfer, vwa_net

        # Benign '//' in redirect path is normalized while traversal/private hosts stay rejected.
        ok = vwa_net.validate_public_redirect('//releases/v1/file.zip', 'https://cdn.example.com//releases/v1/file.zip')
        self.assertTrue(ok.startswith('https://cdn.example.com/'))
        with self.assertRaises(OSError):
            vwa_net.validate_public_redirect('/../secret', 'https://cdn.example.com/../secret')
        with self.assertRaises(OSError):
            vwa_net.validate_public_redirect('/ok', 'https://127.0.0.1/ok')

        try:
            import requests
        except ImportError:
            # Bare CI L0 runner may not install optional requests dependency.
            return

        # pooled_urlopen falls back to certifi cafile on SSLError.
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.headers = {}
        fake_session = MagicMock()
        seen_verify = []

        def fake_request(*args, **kwargs):
            seen_verify.append(kwargs.get('verify'))
            if kwargs.get('verify') is True:
                raise requests.exceptions.SSLError('CERTIFICATE_VERIFY_FAILED')
            return fake_resp

        fake_session.request.side_effect = fake_request
        with patch.object(http_transfer, '_get_session', return_value=fake_session), \
             patch.object(vwa_net, '_proxy_preferences', return_value=('direct', '')), \
             patch.object(vwa_net, '_certifi_cafile', return_value='/fake/cacert.pem'):
            adapter = http_transfer.pooled_urlopen('https://cdn.example.com/file.bin')
            self.assertEqual(adapter.status, 200)
        self.assertEqual(seen_verify, [True, '/fake/cacert.pem'])

    def test_cached_download_bytes_and_qml_clean_filter(self):
        from vwa.app.optional_components import cached_download_bytes

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            dl = Path(tmp) / 'downloads'
            dl.mkdir()
            (dl / 'big.bin.partial').write_bytes(b'0' * 400)
            seg = dl / 'other.bin.segments'
            seg.mkdir()
            (seg / 'data.part').write_bytes(b'1' * 300)
            total = cached_download_bytes(dl, [
                {'name': 'big.bin', 'bytes': 1000},
                {'name': 'other.bin', 'bytes': 200},  # capped at item bytes!
            ])
            self.assertEqual(total, 600)

        settings_page = (ROOT / 'src/quick_ui/SettingsPage.qml').read_text(encoding='utf-8')
        self.assertIn('"component"', settings_page)
        self.assertIn('"publication"', settings_page)
        hw_tab = (ROOT / 'src/quick_ui/SettingsHardwareTab.qml').read_text(encoding='utf-8')
        self.assertNotIn('enabled: !page.controller.workBusy', hw_tab)


class TestI7DiagnosticsSettingsMcp(unittest.TestCase):
    def test_privacy_regex_allows_normal_creator_terms_and_blocks_real_leaks(self):
        from vwa.app import operation_diagnostics as diag

        for ok_text in (
            '切换 CPU/GPU 推理后正常',
            '对比 A/B 混音版本，节奏 1/16 正常',
            '使用 DirectML/WebGPU 加速',
            '曲速 BPM: 120，响度 LUFS: -14，显卡 GPU: RTX 4070',
        ):
            with self.subTest(ok_text=ok_text):
                self.assertEqual(diag.issue_note_problem(ok_text), '')

        for leak_text in (
            r'C:\Users\Alice\song.wav',
            '/Users/alice/Documents/test',
            r'\\nas\share\music',
            'Authorization: Bearer abc123456',
            'MY_API_KEY: secret123',
            'user@example.com',
        ):
            with self.subTest(leak_text=leak_text):
                self.assertTrue(diag.issue_note_problem(leak_text))

    def test_settings_caps_socks5_and_blank_custom_proxy_fallback(self):
        from vwa.app import http_transfer, vwa_config, vwa_net
        from vwa.state.workspace_settings import SettingsState

        self.assertEqual(vwa_config.normalize_appearance({'ui_scale': 150})['ui_scale'], 150)
        self.assertEqual(vwa_config.normalize_appearance({'ui_scale': 80})['ui_scale'], 80)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            with patch('vwa.state.workspace_settings.DATA_ROOT', root), \
                 patch('vwa.app.vwa_config.DATA_ROOT', root):
                st = SettingsState([('自动', 'auto')])
                self.assertTrue(st.save('ui_scale', 150))
                self.assertEqual(st.values['ui_scale'], 150)
                self.assertTrue(st.save('cpu_threads', 32))
                self.assertEqual(st.values['cpu_threads'], 32)
                self.assertTrue(st.save('proxy_url', 'socks5h://user:pass@127.0.0.1:1080'))
                self.assertTrue(st.save('proxy_url', 'socks5://127.0.0.1:1080'))

        # Blank custom proxy_url falls back to direct without raising
        with patch.object(vwa_net.urllib.request, 'build_opener') as mock_opener:
            mock_opener.return_value.open.return_value = 'ok'
            self.assertEqual(
                vwa_net._open_with_options('https://example.com', 5, mode='custom', url='', public_download=False, on_redirect=None),
                'ok',
            )
        try:
            import requests  # noqa: F401
        except ImportError:
            return
        http_transfer.close_sessions()
        sess = http_transfer._get_session('custom', '')
        self.assertEqual(sess.proxies, {})
        http_transfer.close_sessions()

    def test_preset_store_limits_and_mcp_oversize_resilience(self):
        from vwa.mcp import server
        from vwa.state import preset_store

        self.assertEqual(preset_store.MAX_LIBRARY_ENTRIES, 2048)
        self.assertEqual(preset_store.MAX_VERSION_BLOBS, 4096)
        self.assertEqual(server.MAX_REQUEST_BYTES, 16 * 1024 * 1024)

        # Oversized request returns JSON-RPC -32600 and server stays alive for next request!
        with patch.object(server, 'MAX_REQUEST_BYTES', 64):
            oversized = (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"pad":"' + b'x' * 120 + b'"}}\n')
            followup = b'{"jsonrpc":"2.0","id":2,"method":"ping","params":{}}\n'
            reader = io.BytesIO(oversized + followup)
            writer = io.StringIO()
            server.serve(MagicMock(), reader, writer)
            lines = [json.loads(line) for line in writer.getvalue().splitlines()]
            self.assertEqual(len(lines), 2)
            self.assertEqual(lines[0]['error']['code'], -32600)
            self.assertEqual(lines[1]['id'], 2)
            self.assertEqual(lines[1]['result'], {})


@unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 required for Qt lock/support tests')
class TestWaveU1QtIntegration(unittest.TestCase):
    def test_acquire_application_lock_reclaims_foreign_host_stale_lock(self):
        from vwa.ui import quick_runtime

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            cache = root / 'cache'
            cache.mkdir(parents=True)
            # Simulate a stale VWA.lock left by another machine / dead PID
            (cache / 'VWA.lock').write_text('999999\nVWA\nFOREIGN-PC-XYZ\n', encoding='utf-8')
            guard = quick_runtime.acquire_application_lock(root, is_live_peer=lambda: False)
            self.assertIsNotNone(guard)
            guard.unlock()


if __name__ == '__main__':
    unittest.main()
