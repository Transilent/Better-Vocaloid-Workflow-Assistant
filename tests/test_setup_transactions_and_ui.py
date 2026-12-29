"""End-to-end tests for VWA-Setup v2 Split Layout transactions, recovery, locks, uninstall, and UI."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile

from mirror_http_fixture import LoopbackServer

APP = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = APP / 'tools/build_setup.ps1'
CSC_PATH = Path(r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe')


def _ps_bin() -> str:
    ps_exe = Path(r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe')
    return str(ps_exe) if ps_exe.is_file() else 'powershell.exe'


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_core_zip(zip_path: Path, version: str = '4.3.0', *, pad_bytes: int = 32000) -> bytes:
    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_STORED) as zf:
        zf.writestr('VWA/version.json', json.dumps({
            'version': version, 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3',
        }))
        zf.writestr('VWA/VWA.exe', b'MZ-vwa-4.3.0-launcher-stub')
        zf.writestr('VWA/src/launch.py', b'print("vwa 4.3.0")\n')
        zf.writestr('VWA/src/vwa/__init__.py', b'__version__ = "4.3.0"\n')
        zf.writestr('VWA/models/weights.onnx', b'bundled')
        zf.writestr('VWA/config.json', json.dumps({
            'seed_from_app': True,
            'schema_version': 4,
            'general': {'language': 'zh_CN', 'theme': 'dark'},
            'network_storage': {'preferred_mirror': 'modelscope', 'proxy_mode': 'system'},
        }))
        zf.writestr('VWA/payload.bin', b'CORE' * (pad_bytes // 4))
    return zip_path.read_bytes()


def _start_server(files: dict[str, bytes]):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return

        def do_GET(self):
            key = self.path.lstrip('/')
            data = files.get(key)
            if data is None:
                self.send_error(404)
                return
            rng = self.headers.get('Range')
            if rng and rng.startswith('bytes='):
                s_str, e_str = rng.removeprefix('bytes=').split('-', 1)
                start = int(s_str)
                end = min(len(data) - 1, int(e_str) if e_str else len(data) - 1)
                chunk = data[start:end + 1]
                self.send_response(206)
                self.send_header('Accept-Ranges', 'bytes')
                self.send_header('Content-Range', f'bytes {start}-{end}/{len(data)}')
                self.send_header('Content-Length', str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            self.send_response(200)
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = LoopbackServer(('127.0.0.1', 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()
    return srv, f'http://127.0.0.1:{srv.server_address[1]}'


def _read_png_dimensions(png_path: Path) -> tuple[int, int]:
    raw = png_path.read_bytes()
    if not raw.startswith(b'\x89PNG\r\n\x1a\n') or len(raw) < 24:
        raise AssertionError(f'Not a valid PNG: {png_path}')
    width, height = struct.unpack('>II', raw[16:24])
    return width, height


class SetupTransactionsAndUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = None
        cls.exe_path = None
        if os.name == 'nt' and CSC_PATH.is_file():
            cls._tmpdir = tempfile.TemporaryDirectory(
                dir=APP / 'work', prefix='setup-v2-test-', ignore_cleanup_errors=True
            )
            cls.exe_path = Path(cls._tmpdir.name) / 'VWA-Setup-4.3.0-x64.exe'
            res = subprocess.run(
                [
                    _ps_bin(), '-NoProfile', '-ExecutionPolicy', 'Bypass',
                    '-File', str(BUILD_SCRIPT),
                    '-OutputPath', str(cls.exe_path),
                    '-Version', '4.3.0',
                ],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=90,
            )
            if res.returncode != 0:
                raise RuntimeError(f'build_setup.ps1 failed:\n{res.stdout}\n{res.stderr}')

    @classmethod
    def tearDownClass(cls):
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()

    def test_build_and_split_layout_v2_headless_install(self):
        if self.exe_path is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        from vwa import resolve_layout_roots

        # Verify main EXE has zero static assembly references to WebView2 and embeds expected resources
        probe_ps = (
            f"$asm = [System.Reflection.Assembly]::LoadFrom('{self.exe_path}');"
            "$refs = $asm.GetReferencedAssemblies() | ForEach-Object { $_.Name };"
            "$res = $asm.GetManifestResourceNames();"
            "Write-Output (ConvertTo-Json -Compress @{ refs = @($refs); resources = @($res) })"
        )
        probe = subprocess.run(
            [_ps_bin(), '-NoProfile', '-Command', probe_ps],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        meta = json.loads(probe.stdout)
        self.assertFalse(
            any('WebView2' in r or 'VwaSetupWebViewHost' in r for r in meta['refs']),
            f'Main VWA-Setup.exe must have zero static WebView2 refs: {meta["refs"]}',
        )
        self.assertIn('VwaSetup.PackPolicy.json', meta['resources'])
        self.assertIn('VwaSetup.Web.index.html', meta['resources'])
        self.assertIn('VwaSetup.Wv2.VwaSetupWebViewHost.dll', meta['resources'])

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            archive = 'VWA-Windows-x64-Core.zip'
            raw = _make_core_zip(base / archive, version='4.2.4')
            files = {
                'release-assets.json': json.dumps({'version': '4.2.4'}).encode('utf-8'),
                'portable-metadata-core.json': json.dumps({
                    'version': '4.2.4', 'variant': 'core',
                    'archive': {'name': archive, 'bytes': len(raw), 'sha256': _sha256(raw)},
                }).encode('utf-8'),
                archive: raw,
            }
            srv, url = _start_server(files)
            try:
                target = base / 'SplitPortable'
                res = subprocess.run(
                    [
                        str(self.exe_path), '--headless',
                        '--manifest-base', url,
                        '--version', '4.2.4',
                        '--layout', 'split',
                        '--install-mode', 'portable',
                        '--packs', 'core,pack_ai_base,pack_ja_lyrics',
                        '--variant', 'core',
                        '--target-dir', str(target),
                        '--route', 'direct',
                        '--proxy-mode', 'direct',
                        '--no-shortcuts', '--no-launch',
                    ],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
                )
                self.assertEqual(res.returncode, 0, res.stdout + '\n' + res.stderr)
                self.assertIn('layout=split', res.stdout)

                layout = json.loads((target / 'layout.json').read_text(encoding='utf-8'))
                self.assertEqual(layout['schema'], 2)
                self.assertEqual(layout['product'], 'Transilent.VWA')
                self.assertEqual(layout['mode'], 'portable')
                for k, v in (
                    ('app', 'app'), ('data', 'data'), ('components', 'components-data'),
                    ('jobs', 'jobs'), ('maintenance', '.vwa'), ('launcher', 'VWA.exe'), ('setup', 'VWA-Setup.exe'),
                ):
                    self.assertEqual(layout[k], v)

                self.assertTrue((target / 'VWA.exe').is_file())
                self.assertTrue((target / 'VWA-Setup.exe').is_file())
                self.assertTrue((target / 'app/version.json').is_file())
                self.assertTrue((target / 'app/src/launch.py').is_file())
                self.assertTrue((target / 'components-data').is_dir())
                self.assertTrue(json.loads((target / 'data/config.json').read_bytes())['seed_from_app'])
                self.assertTrue((target / 'jobs').is_dir())

                install_meta = json.loads((target / '.vwa/install.json').read_text(encoding='utf-8'))
                self.assertEqual(install_meta['version'], '4.2.4')
                # Stub archive has no bundled Python/model packs, so install.json must honestly record only ['core']
                self.assertEqual(install_meta['installed_packs'], ['core'])

                # Verify WAL tx-plan.json recorded the user's selected_packs
                tx_dirs = list((target / '.vwa/transactions').iterdir())
                self.assertEqual(len(tx_dirs), 1)
                tx_plan = json.loads((tx_dirs[0] / 'tx-plan.json').read_text(encoding='utf-8'))
                self.assertEqual(tx_plan['selected_packs'], ['core', 'pack_ai_base', 'pack_ja_lyrics'])

                # Verify Python runtime resolve_layout_roots recognizes the created Split Layout v2
                roots = resolve_layout_roots(target / 'app', env={})
                self.assertTrue(roots.is_split)
                self.assertEqual(roots.app_root.resolve(), (target / 'app').resolve())
                self.assertEqual(roots.components_root.resolve(), (target / 'components-data').resolve())
                self.assertEqual(roots.data_root.resolve(), (target / 'data').resolve())

                # Verify WAL transaction committed & backups cleaned up
                wal = json.loads((tx_dirs[0] / 'tx-wal.json').read_text(encoding='utf-8'))
                self.assertEqual(wal['phase'], 'committed')
                self.assertTrue((tx_dirs[0] / 'tx-plan.json').is_file())
                self.assertTrue((tx_dirs[0] / 'tx-events.jsonl').is_file())
                self.assertFalse((tx_dirs[0] / 'backups').exists(), 'Committed backups must be cleaned up')
            finally:
                srv.shutdown()
                srv.server_close()

    def test_wal_crash_recovery_rolls_back_and_restores_previous_app(self):
        if self.exe_path is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / 'CrashedSplit'
            tx_id = 'tx-crash-sim-001'
            tx_dir = root / '.vwa/transactions' / tx_id
            bak_app = tx_dir / 'backups/app-1'
            (bak_app / 'src').mkdir(parents=True)
            (bak_app / 'version.json').write_text(json.dumps({'version': '4.2.4'}), encoding='utf-8')
            (bak_app / 'src/launch.py').write_text('print("healthy-4.2.4")\n', encoding='utf-8')

            # Simulate half-written corrupt app/ left after mid-apply crash
            (root / 'app').mkdir(parents=True)
            (root / 'app/version.json').write_text('{"version":"CORRUPT"}', encoding='utf-8')

            (tx_dir / 'tx-plan.json').write_text(json.dumps({
                'schema': 2, 'transaction_id': tx_id, 'kind': 'split_upgrade', 'install_root': str(root),
            }), encoding='utf-8')
            (tx_dir / 'tx-wal.json').write_text(json.dumps({
                'schema': 2,
                'transaction_id': tx_id,
                'kind': 'split_upgrade',
                'phase': 'applying',
                'operations': [{
                    'id': 'op-0001',
                    'kind': 'replace',
                    'src': str(root / '.staging'),
                    'dst': str(root / 'app'),
                    'backup': str(bak_app),
                    'is_dir': True,
                    'state': 'published',
                }],
            }), encoding='utf-8')

            import ctypes
            import hashlib

            # Another process must never treat the active owner's WAL as abandoned.
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.CreateMutexW.restype = ctypes.c_void_p
            digest = hashlib.sha256(str(root.resolve()).lower().encode()).hexdigest()[:32].upper()
            handle = kernel.CreateMutexW(None, True, 'Local\\VWA-InstallLock-' + digest)
            self.assertTrue(handle)
            try:
                busy = subprocess.run(
                    [str(self.exe_path), '--recover', '--target-dir', str(root)],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=10)
                self.assertNotEqual(busy.returncode, 0)
                self.assertIn('installation_busy', busy.stdout + busy.stderr)
                self.assertTrue(bak_app.is_dir())
            finally:
                kernel.ReleaseMutex(ctypes.c_void_p(handle))
                kernel.CloseHandle(ctypes.c_void_p(handle))

            res = subprocess.run(
                [str(self.exe_path), '--recover', '--target-dir', str(root)],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + '\n' + res.stderr)
            report = json.loads(res.stdout)
            self.assertTrue(report['ok'])
            self.assertEqual(report['recovered'], 1)
            self.assertGreaterEqual(report['ops_rolled_back'], 1)
            self.assertEqual(json.loads((root / 'app/version.json').read_text(encoding='utf-8'))['version'], '4.2.4')
            self.assertEqual((root / 'app/src/launch.py').read_text(encoding='utf-8'), 'print("healthy-4.2.4")\n')
            wal_after = json.loads((tx_dir / 'tx-wal.json').read_text(encoding='utf-8'))
            self.assertEqual(wal_after['phase'], 'rolled_back')
            events = (tx_dir / 'tx-events.jsonl').read_text(encoding='utf-8')
            self.assertIn('rolled_back', events)

            # Also verify --apply-update --transaction <uuid> execution path ready for Wave 3 Protocol v2
            upd_tx = 'tx-proto-v2-apply'
            upd_dir = root / '.vwa/transactions' / upd_tx
            staged_app = upd_dir / 'staged-app'
            (staged_app / 'src').mkdir(parents=True)
            (staged_app / 'version.json').write_text(json.dumps({'version': '4.3.1'}), encoding='utf-8')
            (staged_app / 'src/launch.py').write_text('print("updated-4.3.1")\n', encoding='utf-8')
            (root / 'layout.json').write_text(json.dumps({
                'schema': 2, 'product': 'Transilent.VWA', 'install_id': 'id-1', 'mode': 'portable',
                'app': 'app', 'data': 'data', 'components': 'components-data',
                'jobs': 'jobs', 'maintenance': '.vwa', 'launcher': 'VWA.exe', 'setup': 'VWA-Setup.exe',
            }), encoding='utf-8')
            (upd_dir / 'tx-plan.json').write_text(json.dumps({
                'schema': 2, 'transaction_id': upd_tx, 'kind': 'apply_update',
                'update_kind': 'staged', 'target_version': '4.3.1', 'staged_app_dir': str(staged_app),
            }), encoding='utf-8')

            updates = root / 'data/cache/updates'
            (updates / 'last-result.json').mkdir(parents=True, exist_ok=True)
            (updates / 'pending.json').write_text('{}', encoding='utf-8')
            (staged_app / 'VWA.exe').write_bytes(b'new launcher')
            upd_res = subprocess.run(
                [str(self.exe_path), '--apply-update', '--transaction', upd_tx, '--target-dir', str(root)],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertEqual((root / 'VWA.exe').read_bytes(), b'new launcher')
            self.assertTrue((updates / 'pending.json').is_file())
            self.assertEqual(upd_res.returncode, 0, upd_res.stdout + '\n' + upd_res.stderr)
            self.assertEqual(json.loads((root / 'app/version.json').read_text(encoding='utf-8'))['version'], '4.3.1')

    def test_restart_manager_detects_live_locked_file(self):
        if self.exe_path is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            target = Path(tmp) / 'LockedTarget'
            target.mkdir()
            locked_file = target / 'VWA.exe'
            locked_file.write_bytes(b'MZ-locked-test-binary')
            ready_flag = Path(tmp) / 'holder_ready.txt'

            holder_code = (
                'import msvcrt, pathlib, sys, time\n'
                'p = pathlib.Path(sys.argv[1])\n'
                'flag = pathlib.Path(sys.argv[2])\n'
                'f = open(p, "r+b")\n'
                'msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)\n'
                'flag.write_text("ready", encoding="utf-8")\n'
                'time.sleep(20)\n'
            )
            holder = subprocess.Popen([sys.executable, '-B', '-c', holder_code, str(locked_file), str(ready_flag)])
            try:
                deadline = time.monotonic() + 8.0
                while not ready_flag.is_file() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(ready_flag.is_file(), 'Lock holder process did not become ready')

                res = subprocess.run(
                    [str(self.exe_path), '--inspect-locks', '--target-dir', str(target)],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                payload = json.loads(res.stdout)
                pids = [b['pid'] for b in payload.get('blockers', [])]
                self.assertIn(holder.pid, pids, f'Expected Restart Manager to detect PID {holder.pid}, got {payload}')
            finally:
                holder.terminate()
                try:
                    holder.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    holder.kill()

    def test_same_volume_flat_to_split_migration_preserves_data_and_models_without_duplication(self):
        if self.exe_path is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            flat_dir = base / 'LegacyFlat'
            (flat_dir / 'jobs/song_alpha').mkdir(parents=True)
            vocal_wav = flat_dir / 'jobs/song_alpha/vocal.wav'
            vocal_wav.write_bytes(b'RIFF-flat-vocal-data')
            (flat_dir / 'user-presets').mkdir(parents=True)
            (flat_dir / 'user-presets/my_preset.json').write_text('{"name":"hero"}', encoding='utf-8')
            rmvpe = flat_dir / 'dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx'
            rmvpe.parent.mkdir(parents=True)
            rmvpe.write_bytes(b'ONNX-RMVPE-WEIGHTS-ZERO-COPY')
            duality = flat_dir / 'dependencies/optional/duality-kara2-onnx/current/model.onnx'
            duality.parent.mkdir(parents=True)
            duality.write_bytes(b'ONNX-DUALITY')
            (flat_dir / 'VWA.exe').write_bytes(b'MZ-old-v42')
            (flat_dir / 'BVWA.exe').write_bytes(b'MZ-legacy-v3')
            (flat_dir / 'version.json').write_text(json.dumps({'version': '4.2.4'}), encoding='utf-8')
            (flat_dir / 'config.json').write_text(json.dumps({
                'schema_version': 4,
                'general': {'theme': 'light', 'language': 'ja'},
                'custom_keep': 42,
            }), encoding='utf-8')

            (flat_dir / 'models').mkdir()
            (flat_dir / 'models/weights.onnx').write_bytes(b'existing')
            (flat_dir / 'song.wav').write_bytes(b'RIFF')
            (flat_dir / 'my-project').mkdir()
            (flat_dir / 'my-project/score.mid').write_bytes(b'MThd')
            orig_vocal_ino = vocal_wav.stat().st_ino
            orig_rmvpe_ino = rmvpe.stat().st_ino

            archive = 'VWA-Windows-x64-Core.zip'
            raw = _make_core_zip(base / archive, version='4.2.4')
            files = {
                'release-assets.json': json.dumps({'version': '4.2.4'}).encode('utf-8'),
                'portable-metadata-core.json': json.dumps({
                    'version': '4.2.4', 'variant': 'core',
                    'archive': {'name': archive, 'bytes': len(raw), 'sha256': _sha256(raw)},
                }).encode('utf-8'),
                archive: raw,
            }
            srv, url = _start_server(files)
            try:
                res = subprocess.run(
                    [
                        str(self.exe_path), '--headless',
                        '--manifest-base', url,
                        '--version', '4.2.4',
                        '--layout', 'split',
                        '--install-mode', 'user',
                        '--packs', 'core,pack_ai_base',
                        '--variant', 'core',
                        '--target-dir', str(flat_dir),
                        '--route', 'direct',
                        '--proxy-mode', 'direct',
                        '--no-shortcuts', '--no-launch',
                    ],
                    env=dict(os.environ, VWA_TESTING='1', VWA_TEST_SKIP_REGISTRATION='1'),
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
                )
                self.assertEqual(res.returncode, 0, res.stdout + '\n' + res.stderr)
            finally:
                srv.shutdown()
                srv.server_close()

            self.assertTrue((flat_dir / 'layout.json').is_file())
            self.assertFalse((flat_dir / 'BVWA.exe').exists(), 'Legacy v3 BVWA.exe must be removed on split migration')
            self.assertEqual(json.loads((flat_dir / 'app/version.json').read_text(encoding='utf-8'))['version'], '4.2.4')

            from vwa import resolve_layout_roots
            roots = resolve_layout_roots(flat_dir, env={})
            self.assertEqual(roots.mode, 'split_installed')
            self.assertEqual(roots.default_jobs_root, flat_dir / 'jobs')
            saved = flat_dir / 'data/migrated-unclassified'
            self.assertEqual((saved / 'song.wav').read_bytes(), b'RIFF')
            self.assertEqual((saved / 'my-project/score.mid').read_bytes(), b'MThd')
            migrated_vocal = flat_dir / 'jobs/song_alpha/vocal.wav'
            migrated_rmvpe = flat_dir / 'components-data/dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx'
            migrated_duality = flat_dir / 'components-data/dependencies/optional/duality-kara2-onnx/current/model.onnx'
            self.assertEqual(migrated_vocal.read_bytes(), b'RIFF-flat-vocal-data')
            self.assertEqual(migrated_rmvpe.read_bytes(), b'ONNX-RMVPE-WEIGHTS-ZERO-COPY')
            self.assertEqual(migrated_duality.read_bytes(), b'ONNX-DUALITY')
            self.assertEqual((flat_dir / 'data/user-presets/my_preset.json').read_text(encoding='utf-8'), '{"name":"hero"}')

            # Same NTFS file index proves true zero-copy O(1) move without duplicating bytes!
            self.assertEqual(migrated_vocal.stat().st_ino, orig_vocal_ino)
            self.assertEqual(migrated_rmvpe.stat().st_ino, orig_rmvpe_ino)

            merged_cfg = json.loads((flat_dir / 'data/config.json').read_text(encoding='utf-8'))
            self.assertEqual(merged_cfg['general']['theme'], 'light')
            self.assertEqual(merged_cfg['general']['language'], 'ja')
            self.assertEqual(merged_cfg['custom_keep'], 42)
            self.assertTrue(merged_cfg['seed_from_app'])
            self.assertEqual((flat_dir / 'components-data/models/weights.onnx').read_bytes(), b'existing')
            self.assertFalse((flat_dir / 'app/models/weights.onnx').exists())
            journal = next((flat_dir / '.vwa/transactions').glob('*/tx-wal.json'))
            moves = [op['dst'] for op in json.loads(journal.read_bytes())['operations'] if op['kind'] == 'move']
            self.assertIn(str(saved / 'song.wav'), moves)
            self.assertIn(flat_dir / 'components-data/dependencies/optional/duality-kara2-onnx',
                          [Path(path) for path in moves])

    def test_headless_uninstall_preserves_user_data_and_cleans_arp(self):
        if self.exe_path is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        import winreg

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            archive = 'VWA-Windows-x64-Core.zip'
            raw = _make_core_zip(base / archive, version='4.2.4')
            files = {
                'release-assets.json': json.dumps({'version': '4.2.4'}).encode('utf-8'),
                'portable-metadata-core.json': json.dumps({
                    'version': '4.2.4', 'variant': 'core',
                    'archive': {'name': archive, 'bytes': len(raw), 'sha256': _sha256(raw)},
                }).encode('utf-8'),
                archive: raw,
            }
            import uuid
            test_id = uuid.uuid4().hex
            arp_subkey = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\VWA-Test-' + test_id
            env = dict(os.environ, VWA_TESTING='1', VWA_TEST_ARP_ID=test_id)

            srv, url = _start_server(files)
            try:
                target = base / 'UninstallSplitUser'
                inst = subprocess.run(
                    [
                        str(self.exe_path), '--headless',
                        '--manifest-base', url,
                        '--version', '4.2.4',
                        '--layout', 'split',
                        '--install-mode', 'user',
                        '--packs', 'core',
                        '--variant', 'core',
                        '--target-dir', str(target),
                        '--route', 'direct',
                        '--proxy-mode', 'direct',
                        '--no-shortcuts', '--no-launch',
                    ],
                    env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
                )
                self.assertEqual(inst.returncode, 0, inst.stdout + '\n' + inst.stderr)

                # Verify real ARP UninstallString & QuietUninstallString point to VWA-Setup.exe
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, arp_subkey, 0, winreg.KEY_READ) as k:
                    q_uninst, _ = winreg.QueryValueEx(k, 'QuietUninstallString')
                    self.assertIn('--uninstall --quiet', q_uninst)
                    self.assertIn(str(target / 'VWA-Setup.exe'), q_uninst)

                # Neither a portable copy nor a secondary user install owns this registration.
                for mode in ('portable', 'user'):
                    copy = base / ('secondary-' + mode)
                    copy.mkdir()
                    marker = json.loads((target / 'layout.json').read_bytes())
                    marker['mode'] = mode
                    (copy / 'layout.json').write_text(json.dumps(marker), encoding='utf-8')
                    other = subprocess.run(
                        [str(self.exe_path), '--uninstall', '--quiet', '--target-dir', str(copy)],
                        env=env, capture_output=True, timeout=30)
                    self.assertEqual(other.returncode, 0, other.stderr)
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, arp_subkey) as key:
                        self.assertEqual(Path(winreg.QueryValueEx(key, 'InstallLocation')[0]), target)

                # Seed user data, jobs, model, and unknown user file that MUST survive uninstall
                (target / 'jobs/my_song').mkdir(parents=True, exist_ok=True)
                (target / 'jobs/my_song/song.wav').write_bytes(b'KEEP-JOB-AUDIO')
                (target / 'components-data/models').mkdir(parents=True, exist_ok=True)
                (target / 'components-data/models/keep.onnx').write_bytes(b'KEEP-MODEL')
                (target / 'my-notes.txt').write_text('do not delete', encoding='utf-8')

                # Run self-deleting uninstaller directly from <InstallDir>\VWA-Setup.exe!
                uninst = subprocess.run(
                    [str(target / 'VWA-Setup.exe'), '--uninstall', '--quiet'],
                    env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
                )
                self.assertEqual(uninst.returncode, 0, uninst.stdout + '\n' + uninst.stderr)

                # Wait for detached maintenance engine.exe to finish removing registered files
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    if not (target / 'VWA-Setup.exe').exists() and not (target / 'app').exists():
                        break
                    time.sleep(0.15)

                self.assertFalse((target / 'app').exists(), 'app/ must be removed by uninstall')
                self.assertFalse((target / 'VWA.exe').exists(), 'VWA.exe must be removed by uninstall')
                self.assertFalse((target / 'VWA-Setup.exe').exists(), 'VWA-Setup.exe must self-delete via detached copy')
                self.assertFalse((target / 'layout.json').exists(), 'layout.json must be removed by uninstall')
                self.assertFalse((target / '.vwa').exists(), '.vwa/ must be removed by uninstall')

                # Preserved user data & models
                self.assertTrue((target / 'data/config.json').is_file())
                self.assertEqual((target / 'jobs/my_song/song.wav').read_bytes(), b'KEEP-JOB-AUDIO')
                self.assertEqual((target / 'components-data/models/keep.onnx').read_bytes(), b'KEEP-MODEL')
                self.assertEqual((target / 'my-notes.txt').read_text(encoding='utf-8'), 'do not delete')

                # ARP key for this install must be cleaned
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, arp_subkey, 0, winreg.KEY_READ) as k:
                        loc, _ = winreg.QueryValueEx(k, 'InstallLocation')
                        self.assertNotEqual(Path(loc).resolve(), target.resolve())
                except FileNotFoundError:
                    pass
            finally:
                srv.shutdown()
                srv.server_close()
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, arp_subkey)
                except FileNotFoundError:
                    pass

    def test_split_entry_points_and_pack_events(self):
        installer = APP / 'packaging/online-installer'
        wpf = (installer / 'InstallerWindow.cs').read_text(encoding='utf-8')
        headless = (installer / 'Program.cs').read_text(encoding='utf-8')
        for entry in (wpf, headless):
            self.assertIn('ReleaseCatalog.UsesSplitLayout(plan)', entry)
        self.assertIn('InstallMode = "user"', wpf)
        self.assertIn('"core", "pack_ai_base", "pack_ja_lyrics"', wpf)
        ipc = (APP / 'packaging/setup-v2/SetupIpc.cs').read_text(encoding='utf-8')
        script = (APP / 'packaging/setup-v2/web/setup.js').read_text(encoding='utf-8')
        self.assertIn('EmitNotification("pack.state"', ipc)
        self.assertIn('if (_launchAfter && Environment.GetEnvironmentVariable("VWA_TESTING") != "1")', ipc)
        self.assertIn('state.packStates[p.pack] = p.state', script)
        self.assertIn('state.packStates[id]', script)
        self.assertNotIn('4.3.0', script)

    def test_webview2_and_wpf_capture_and_ipc_security_guards(self):
        # Static security guards (run on every platform)
        html = (APP / 'packaging/setup-v2/web/index.html').read_text(encoding='utf-8')
        self.assertIn('Content-Security-Policy', html)
        self.assertIn("connect-src 'none'", html)
        self.assertIn("object-src 'none'", html)
        host_cs = (APP / 'packaging/setup-v2/WebViewHost.cs').read_text(encoding='utf-8')
        for guard in (
            'AreDevToolsEnabled = false',
            'AreDefaultContextMenusEnabled = false',
            'AreHostObjectsAllowed = false',
            'SetVirtualHostNameToFolderMapping',
            'setup.vwa.invalid',
            'CapturePreviewAsync',
        ):
            self.assertIn(guard, host_cs)

        from tools import generate_sbom
        sbom = generate_sbom.build_sbom(APP)
        lock = json.loads((APP / 'packaging/webview2-sdk.lock.json').read_text(encoding='utf-8'))
        wv2_rows = [c for c in sbom['components'] if c.get('name') == 'Microsoft.Web.WebView2']
        self.assertEqual(len(wv2_rows), 1)
        self.assertEqual(wv2_rows[0]['version'], lock['version'])

        if self.exe_path is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        # Reflection checks on SetupIpcController origin & method allowlist
        ipc_ps = (
            f"$asm = [System.Reflection.Assembly]::LoadFrom('{self.exe_path}');"
            "$t = $asm.GetType('VwaOnlineInstaller.SetupIpcController');"
            "$okOrigin = $t.GetMethod('IsAllowedOrigin').Invoke($null, @('https://setup.vwa.invalid/index.html'));"
            "$badHttp = $t.GetMethod('IsAllowedOrigin').Invoke($null, @('http://setup.vwa.invalid/index.html'));"
            "$badHost = $t.GetMethod('IsAllowedOrigin').Invoke($null, @('https://evil.example/index.html'));"
            "$badFile = $t.GetMethod('IsAllowedOrigin').Invoke($null, @('file:///C:/index.html'));"
            "$okMethod = $t.GetMethod('IsAllowedMethod').Invoke($null, @('ui.ready'));"
            "$badMethod = $t.GetMethod('IsAllowedMethod').Invoke($null, @('shell.exec'));"
            "if (-not $okOrigin -or $badHttp -or $badHost -or $badFile -or -not $okMethod -or $badMethod) { throw 'IPC guard failed' };"
            "Write-Output 'IPC_GUARDS_OK'"
        )
        ipc_res = subprocess.run(
            [_ps_bin(), '-NoProfile', '-Command', ipc_ps],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
        )
        self.assertEqual(ipc_res.returncode, 0, ipc_res.stdout + '\n' + ipc_res.stderr)
        self.assertIn('IPC_GUARDS_OK', ipc_res.stdout)

        # Real --capture-png smoke checks for BOTH webview2 and wpf backends
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            wv2_png = Path(tmp) / 'capture_wv2.png'
            wpf_png = Path(tmp) / 'capture_wpf.png'

            r_wpf = subprocess.run(
                [
                    str(self.exe_path), '--capture-png', str(wpf_png),
                    '--ui-backend', 'wpf', '--step', '1', '--theme', 'dark', '--lang', 'zh-CN',
                ],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=45,
            )
            self.assertEqual(r_wpf.returncode, 0, r_wpf.stdout + '\n' + r_wpf.stderr)
            self.assertTrue(wpf_png.is_file())
            self.assertGreater(wpf_png.stat().st_size, 15000)
            w_wpf, h_wpf = _read_png_dimensions(wpf_png)
            self.assertGreaterEqual(w_wpf, 640)
            self.assertGreaterEqual(h_wpf, 480)

            r_wv2 = subprocess.run(
                [
                    str(self.exe_path), '--capture-png', str(wv2_png),
                    '--ui-backend', 'webview2', '--step', '1', '--theme', 'dark', '--lang', 'zh-CN',
                ],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=45,
            )
            if r_wv2.returncode != 0 and 'WEBVIEW2_UNAVAILABLE' in r_wv2.stderr:
                self.skipTest('Edge WebView2 Runtime not installed on host')
            self.assertEqual(r_wv2.returncode, 0, r_wv2.stdout + '\n' + r_wv2.stderr)
            self.assertTrue(wv2_png.is_file())
            self.assertGreater(wv2_png.stat().st_size, 25000)
            w_wv2, h_wv2 = _read_png_dimensions(wv2_png)
            self.assertGreaterEqual(w_wv2, 640)
            self.assertGreaterEqual(h_wv2, 450)

    def test_long_path_threshold_crossing_move_and_replace(self):
        """Regression guard for .NET 4.8 identical-root Move failure when only one endpoint crosses 240 chars."""
        if self.exe_path is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            # Dynamically pad so deep_root stays < 230 chars while deep_backup crosses the 240-char LongPath threshold
            deep_root = base
            while len(str(deep_root)) < 185:
                deep_root = deep_root / 'seg_1234567890_abcdef'
            deep_root = deep_root / 'LegacyFlatVwa'
            deep_root.mkdir(parents=True, exist_ok=True)
            deep_backup = deep_root / '.vwa' / 'transactions' / '11111111-2222-3333-4444-555555555555' / 'backups' / 'flat-source'
            self.assertGreaterEqual(len(str(deep_backup)), 240)

            (deep_root / 'sample_dir').mkdir(parents=True, exist_ok=True)
            (deep_root / 'sample_dir' / 'voice.wav').write_bytes(b'RIFF-DEEP')
            (deep_root / 'extra.txt').write_text('keep-me', encoding='utf-8')
            os.makedirs('\\\\?\\' + str(deep_backup.resolve()), exist_ok=True)

            ps = (
                f"$asm = [System.Reflection.Assembly]::LoadFrom('{self.exe_path}');"
                "$me = $asm.GetType('VwaOnlineInstaller.MigrationEngine');"
                "$move = $me.GetMethod('MovePath');"
                f"$move.Invoke($null, @('{deep_root / 'sample_dir'}', '{deep_backup / 'sample_dir'}', $true));"
                f"$move.Invoke($null, @('{deep_root / 'extra.txt'}', '{deep_backup / 'extra.txt'}', $false));"
                f"$move.Invoke($null, @('{deep_backup / 'sample_dir'}', '{deep_root / 'restored_dir'}', $true));"
                f"$move.Invoke($null, @('{deep_backup / 'extra.txt'}', '{deep_root / 'restored.txt'}', $false));"
                "Write-Output 'LONGPATH_MOVE_OK'"
            )
            res = subprocess.run(
                [_ps_bin(), '-NoProfile', '-Command', ps],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + '\n' + res.stderr)
            self.assertIn('LONGPATH_MOVE_OK', res.stdout)
            self.assertEqual((deep_root / 'restored_dir' / 'voice.wav').read_bytes(), b'RIFF-DEEP')
            self.assertEqual((deep_root / 'restored.txt').read_text(encoding='utf-8'), 'keep-me')


if __name__ == '__main__':
    unittest.main()
