"""Protocol v2 manifest signing, canonical runtime_id, delta updates, cutover compatibility & Velopack retirement guards."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_app_manifest, build_delta, build_update_catalog, release_orchestrator
from vwa.app import release_signing, updater, updater_errors

CSC_PATH = Path(r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe')
BUILD_SETUP = ROOT / 'tools/build_setup.ps1'


def _ps_bin() -> str:
    candidate = Path(r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe')
    return str(candidate) if candidate.is_file() else 'powershell.exe'


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_split_install(install_root: Path, version: str, files: dict[str, bytes]) -> tuple[Path, dict]:
    """Create a realistic Split Layout v2 installation with app-manifest.json and persistent data/models/jobs."""
    app_dir = install_root / 'app'
    for sub in ('app', 'data/cache/pycache', 'data/cache/qmlcache', 'components-data/models', 'jobs/song_01', '.vwa/transactions'):
        (install_root / sub).mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = app_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    (app_dir / 'version.json').write_text(
        json.dumps({'version': version, 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'}),
        encoding='utf-8',
        newline='\n',
    )
    manifest_path = app_dir / 'app-manifest.json'
    manifest = build_app_manifest.build_app_manifest(app_dir, version=version, output=manifest_path)

    (install_root / 'layout.json').write_text(
        json.dumps({
            'schema': 2,
            'product': 'Transilent.VWA',
            'install_id': '11111111-2222-3333-4444-555555555555',
            'mode': 'portable',
            'app': 'app',
            'data': 'data',
            'components': 'components-data',
            'jobs': 'jobs',
            'maintenance': '.vwa',
            'launcher': 'VWA.exe',
            'setup': 'VWA-Setup.exe',
        }, indent=2) + '\n',
        encoding='utf-8',
        newline='\n',
    )
    (install_root / 'VWA.exe').write_bytes(b'MZ-LAUNCHER-BASE')
    (install_root / 'data/config.json').write_text(json.dumps({'schema_version': 4, 'theme': 'dark'}), encoding='utf-8')
    (install_root / 'data/cache/pycache/stale.pyc').write_bytes(b'STALE_PYC')
    (install_root / 'data/cache/qmlcache/stale.qmlc').write_bytes(b'STALE_QMLC')
    (install_root / 'components-data/models/keep.onnx').write_bytes(b'ONNX_MODEL_KEEP')
    (install_root / 'jobs/song_01/project.vwa.json').write_text('{"song":"keep"}', encoding='utf-8')
    return manifest_path, manifest


class ProtocolV2AndSigningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = None
        cls.setup_exe = None
        if os.name == 'nt' and CSC_PATH.is_file():
            cls._tmpdir = tempfile.TemporaryDirectory(
                dir=ROOT / 'work', prefix='proto-v2-test-', ignore_cleanup_errors=True,
            )
            cls.setup_exe = Path(cls._tmpdir.name) / 'VWA-Setup-4.3.0-x64.exe'
            proc = subprocess.run(
                [
                    _ps_bin(), '-NoProfile', '-ExecutionPolicy', 'Bypass',
                    '-File', str(BUILD_SETUP),
                    '-OutputPath', str(cls.setup_exe),
                    '-Version', '4.3.0',
                    '-NoWebView2',
                ],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=90,
            )
            if proc.returncode != 0:
                raise RuntimeError(f'build_setup.ps1 failed:\n{proc.stdout}\n{proc.stderr}')

    @classmethod
    def tearDownClass(cls):
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()

    def test_cross_language_rsa_signing_and_fail_closed_tamper_rejection(self):
        if self.setup_exe is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        with tempfile.TemporaryDirectory(prefix='vwa-sign-xlang-', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            priv_xml = base / 'ephemeral-test.private.xml'
            keys_path = base / 'keys.json'
            pub = release_signing.generate_keypair_with_dotnet(priv_xml, key_id='test-key-01', key_size=2048)
            keys_json = json.dumps({'schema': 1, 'keys': [pub]}, indent=2) + '\n'
            keys_path.write_text(keys_json, encoding='utf-8', newline='\n')

            payload = json.dumps({
                'version': '4.3.1',
                'channel': 'stable',
                'full_package_required': True,
                'v2': {'schema': 2, 'product': 'Transilent.VWA', 'platform': 'windows-x64', 'layout_schema': 2},
            }, ensure_ascii=False, indent=2).encode('utf-8')
            sig_doc = release_signing.sign_bytes_with_dotnet(payload, priv_xml, key_id='test-key-01')

            # 1. Pure-Python verification passes on valid payload
            verified = release_signing.verify_signature_document(payload, sig_doc, keys_path=keys_path)
            self.assertTrue(verified['ok'])
            self.assertEqual(verified['key_id'], 'test-key-01')

            import base64
            padded = dict(pub, modulus_b64=base64.b64encode(bytes(1) + base64.b64decode(pub['modulus_b64'])).decode())
            padded_path = base / 'padded.json'
            padded_path.write_text(json.dumps({'schema': 1, 'keys': [padded]}), encoding='utf-8')
            with self.assertRaises(release_signing.SignatureVerificationError):
                release_signing.verify_signature_document(payload, sig_doc, keys_path=padded_path)

            # 2. Tampering 1 byte fails closed in Python
            tampered = bytearray(payload)
            tampered[10] ^= 0x01
            with self.assertRaises(release_signing.SignatureVerificationError) as ctx:
                release_signing.verify_signature_document(bytes(tampered), sig_doc, keys_path=keys_path)
            self.assertEqual(ctx.exception.error_code, 'signature_invalid')

            # 3. C# ManifestVerifier.VerifyReleaseAssetsSignatureFromJsonKeys agrees on valid AND tampered!
            payload_file = base / 'release-assets.json'
            tampered_file = base / 'tampered.json'
            sig_file = base / 'release-assets.json.sig'
            payload_file.write_bytes(payload)
            tampered_file.write_bytes(bytes(tampered))
            sig_file.write_text(json.dumps(sig_doc, indent=2) + '\n', encoding='utf-8', newline='\n')

            ps = (
                f"$asm = [System.Reflection.Assembly]::LoadFrom('{self.setup_exe}');"
                "$mv = $asm.GetType('VwaOnlineInstaller.ManifestVerifier');"
                "$m = $mv.GetMethod('VerifyReleaseAssetsSignatureFromJsonKeys');"
                "$utf8 = New-Object System.Text.UTF8Encoding($false);"
                f"$okBytes = [System.IO.File]::ReadAllBytes('{payload_file}');"
                f"$badBytes = [System.IO.File]::ReadAllBytes('{tampered_file}');"
                f"$sigText = [System.IO.File]::ReadAllText('{sig_file}', $utf8);"
                f"$keysText = [System.IO.File]::ReadAllText('{keys_path}', $utf8);"
                "$kid = $m.Invoke($null, [object[]]@($okBytes, $sigText, $keysText));"
                "if ($kid -ne 'test-key-01') { throw 'Unexpected key_id: ' + $kid };"
                "$failed = $false;"
                "try { $m.Invoke($null, [object[]]@($badBytes, $sigText, $keysText)) | Out-Null } catch { $failed = $true };"
                "if (-not $failed) { throw 'Tampered payload was NOT rejected by C# verifier' };"
                "Write-Output 'CS_RSA_PARITY_OK'"
            )
            res = subprocess.run(
                [_ps_bin(), '-NoProfile', '-Command', ps],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + '\n' + res.stderr)
            self.assertIn('CS_RSA_PARITY_OK', res.stdout)

            # 4. updater.check_release fails closed with signature_invalid and NEVER falls back to unsigned v1!
            split_root = base / 'SplitClient'
            _make_split_install(split_root, '4.3.0', {'src/launch.py': b'print(430)\n'})
            v1_poisoned_payload = json.dumps({
                'version': '4.3.1',
                'channel': 'stable',
                'desktop_frontend': 'quick',
                'qt_version': '6.10.3',
                'program_update': {
                    'name': 'VWA-Program-Update.zip', 'bytes': 123, 'sha256': 'a' * 64,
                    'desktop_frontend': 'quick', 'qt_version': '6.10.3', 'runtime_sha256': 'b' * 64,
                },
                'v2': {'schema': 2, 'product': 'Transilent.VWA', 'platform': 'windows-x64', 'layout_schema': 2},
            }).encode('utf-8')
            channels_payload = json.dumps({
                'schema': 1,
                'channels': {'stable': {'version': '4.3.1', 'channel': 'stable', 'notes': 'test'}},
            }).encode('utf-8')

            def bad_sig_reader(url, _source, **_kw):
                if url.endswith('channels.json'):
                    return channels_payload
                if url.endswith('release-assets.json'):
                    return v1_poisoned_payload
                if url.endswith('release-assets.json.sig'):
                    return json.dumps(sig_doc).encode('utf-8')  # signature is for different bytes -> invalid!
                raise OSError(f'404 {url}')

            with patch.object(updater, 'ROOT', split_root / 'app'), \
                 patch.dict(os.environ, {'VWA_TESTING': '1', 'VWA_TEST_SIGNING_KEYS': str(keys_path)}):
                rel = updater.check_release('auto', reader=bad_sig_reader, channel='stable')
            self.assertEqual(rel['status'], 'signature_invalid')
            self.assertIsNone(rel['update'])
            self.assertFalse(rel['full_package_required'])
            self.assertEqual(updater_errors.classify_update_error('signature_invalid'), 'signature_invalid')

    def test_cross_language_canonical_runtime_id_parity(self):
        if self.setup_exe is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        with tempfile.TemporaryDirectory(prefix='vwa-rtid-parity-', ignore_cleanup_errors=True) as tmp:
            app_dir = Path(tmp) / 'app'
            app_dir.mkdir()
            sample_files = {
                'version.json': json.dumps({'version': '4.3.0', 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'}).encode('utf-8'),
                'src/launch.py': b'print("hello")\n',
                'src/vwa/app/updater.py': b'# program file\n',
                'assets/moonlight.png': b'PNG',
                'components/native-audio/vwa_native_output.dll': b'MZ-NATIVE-DLL',
                'runtime/qt6/PySide6/Qt6Core.dll': b'MZ-QT6-CORE',
                'dependencies/vocal2midi/python/python312.dll': b'MZ-PY312',
                'dependencies/manifest.json': b'{"entries":[]}\n',
                'dependencies/vocal2midi2/resources/dictionaries/ds_cmudict-07b.txt': b'DICT\n',
                'LICENSE': b'MIT\n',
                'models/来源说明.md': '中文许可证\n'.encode('utf-8'),
            }
            for rel, content in sample_files.items():
                p = app_dir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)

            manifest_path = Path(tmp) / 'app-manifest.json'
            py_manifest = build_app_manifest.build_app_manifest(app_dir, version='4.3.0', output=manifest_path)

            # Mutating a program/resource/license file MUST NOT change runtime_id
            (app_dir / 'src/launch.py').write_bytes(b'print("updated")\n')
            py_manifest2 = build_app_manifest.build_app_manifest(app_dir, version='4.3.1')
            self.assertEqual(py_manifest['runtime_id'], py_manifest2['runtime_id'])

            # C# ManifestVerifier.ComputeRuntimeIdFromAppManifestJson MUST match Python byte-for-byte!
            ps = (
                f"$asm = [System.Reflection.Assembly]::LoadFrom('{self.setup_exe}');"
                "$mv = $asm.GetType('VwaOnlineInstaller.ManifestVerifier');"
                "$utf8 = New-Object System.Text.UTF8Encoding($false);"
                f"$txt = [System.IO.File]::ReadAllText('{manifest_path}', $utf8);"
                "$rtid = $mv.GetMethod('ComputeRuntimeIdFromAppManifestJson').Invoke($null, [object[]]@($txt));"
                "Write-Output $rtid"
            )
            res = subprocess.run(
                [_ps_bin(), '-NoProfile', '-Command', ps],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + '\n' + res.stderr)
            cs_rtid = res.stdout.strip().splitlines()[-1].strip()
            self.assertEqual(cs_rtid, py_manifest['runtime_id'])

    def test_delta_e2e_apply_self_update_and_tampered_rollback(self):
        if self.setup_exe is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        with tempfile.TemporaryDirectory(dir=ROOT / 'work', prefix='vwa-delta-e2e-', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            priv_xml = base / 'ephemeral.private.xml'
            keys_path = base / 'keys.json'
            pub = release_signing.generate_keypair_with_dotnet(priv_xml, key_id='delta-k1', key_size=2048)
            keys_path.write_text(json.dumps({'schema': 1, 'keys': [pub]}, indent=2) + '\n', encoding='utf-8', newline='\n')

            # 1. Build Split Layout v2 4.3.0 installation
            install_root = base / 'InstalledVWA'
            base_files = {
                'src/launch.py': b'print("v4.3.0")\n',
                'src/vwa/obsolete.py': b'# remove me in 4.3.1\n',
                'components/native-audio/vwa_native_output.dll': b'MZ-NATIVE-SAME',
                'LICENSE': b'MIT\n',
            }
            base_manifest_path, base_manifest = _make_split_install(install_root, '4.3.0', base_files)
            # Copy real VWA-Setup.exe into <InstallDir>\VWA-Setup.exe to exercise detached maintenance self-copy!
            import shutil
            shutil.copy2(self.setup_exe, install_root / 'VWA-Setup.exe')

            # 2. Build target 4.3.1 app/ tree & generate VWA-Delta-4.3.0-to-4.3.1.zip
            target_app = base / 'Target431App'
            target_files = {
                'version.json': json.dumps({'version': '4.3.1', 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'}).encode('utf-8'),
                'src/launch.py': b'print("v4.3.1-delta-updated")\n',
                'src/vwa/new_feature.py': b'FEATURE = 431\n',
                'components/native-audio/vwa_native_output.dll': b'MZ-NATIVE-SAME',
                'LICENSE': b'MIT\n',
            }
            for rel, content in target_files.items():
                p = target_app / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)
            target_manifest_path = base / 'target-app-manifest.json'
            target_manifest = build_app_manifest.build_app_manifest(target_app, version='4.3.1', output=target_manifest_path)
            self.assertEqual(base_manifest['runtime_id'], target_manifest['runtime_id'])

            delta_zip = base / 'VWA-Delta-4.3.0-to-4.3.1.zip'
            delta_rec = build_delta.build_delta(base_manifest_path, target_manifest_path, target_app, delta_zip)
            self.assertEqual(delta_rec['added_count'], 1)
            self.assertEqual(delta_rec['changed_count'], 2)  # version.json + src/launch.py
            self.assertEqual(delta_rec['removed_count'], 1)  # src/vwa/obsolete.py

            # 3. Signed Protocol v2 release-assets.json + .sig
            assets_doc = {
                'version': '4.3.1',
                'channel': 'stable',
                'desktop_frontend': 'quick',
                'qt_version': '6.10.3',
                'full_package_required': True,
                'full_package_notice': 'Download VWA-Setup-4.3.1-x64.exe',
                'v2': {
                    'schema': 2,
                    'product': 'Transilent.VWA',
                    'platform': 'windows-x64',
                    'layout_schema': 2,
                    'minimum_engine': '4.3.0',
                    'minimum_inplace_version': '4.3.0',
                    'deltas': [delta_rec],
                },
            }
            assets_bytes = (json.dumps(assets_doc, indent=2) + '\n').encode('utf-8')
            sig_doc = release_signing.sign_bytes_with_dotnet(assets_bytes, priv_xml, key_id='delta-k1')
            sig_bytes = (json.dumps(sig_doc, indent=2) + '\n').encode('utf-8')

            # 4. Run updater.check_release() + prepare_update() against Split Layout v2 installation
            channels_bytes = json.dumps({
                'schema': 1,
                'channels': {'stable': {'version': '4.3.1', 'channel': 'stable', 'notes': 'Delta 4.3.1'}},
            }).encode('utf-8')

            def v2_reader(url, _source, **_kw):
                if url.endswith('channels.json'):
                    return channels_bytes
                if url.endswith('release-assets.json'):
                    return assets_bytes
                if url.endswith('release-assets.json.sig'):
                    return sig_bytes
                raise OSError(f'404 {url}')

            def fake_dl(record, folder, _progress, _check, source='auto'):
                folder.mkdir(parents=True, exist_ok=True)
                dest = folder / record['name']
                shutil.copy2(delta_zip, dest)
                return dest

            with patch.object(updater, 'ROOT', install_root / 'app'), \
                 patch.dict(os.environ, {'VWA_TESTING': '1', 'VWA_TEST_SIGNING_KEYS': str(keys_path)}):
                rel = updater.check_release('auto', reader=v2_reader, channel='stable')
                self.assertEqual(rel['status'], 'downloadable')
                self.assertEqual(rel['protocol'], 2)
                self.assertEqual(rel['update']['kind'], 'v2_delta')
                self.assertTrue(rel['update']['is_delta'])

                tx_plan = updater.prepare_update(rel, root=install_root / 'app', downloader=fake_dl)
                pending = updater.pending_update(install_root / 'app')
                self.assertIsNotNone(pending)
                self.assertEqual(pending['protocol'], 2)
                self.assertEqual(Path(pending['plan']).resolve(), tx_plan.resolve())

            tx_id = pending['transaction_id']

            # 5. Execute <InstallDir>\VWA-Setup.exe --apply-update --transaction <tx_id> --no-launch
            env = dict(os.environ, VWA_TESTING='1', VWA_TEST_SIGNING_KEYS=str(keys_path), VWA_TEST_SKIP_REGISTRATION='1')
            apply_proc = subprocess.run(
                [
                    str(install_root / 'VWA-Setup.exe'),
                    '--apply-update',
                    '--transaction', tx_id,
                    '--target-dir', str(install_root),
                    '--no-launch',
                ],
                env=env,
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertEqual(apply_proc.returncode, 0, apply_proc.stdout + '\n' + apply_proc.stderr)

            # Detached worker runs asynchronously after parent exits; wait up to 15s for last-result.json
            result_path = install_root / 'data/cache/updates/last-result.json'
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and not result_path.is_file():
                time.sleep(0.15)
            self.assertTrue(result_path.is_file(), 'Detached update worker did not write last-result.json')
            result_doc = json.loads(result_path.read_text(encoding='utf-8'))
            self.assertEqual(result_doc['state'], 'passed', result_doc)
            self.assertEqual(result_doc['version'], '4.3.1')
            self.assertEqual(result_doc['protocol'], 2)

            # Verify live app/ updated, caches cleared, and persistent data/models/jobs untouched!
            self.assertEqual(json.loads((install_root / 'app/version.json').read_text(encoding='utf-8'))['version'], '4.3.1')
            self.assertEqual((install_root / 'app/src/launch.py').read_bytes(), b'print("v4.3.1-delta-updated")\n')
            self.assertEqual((install_root / 'app/src/vwa/new_feature.py').read_bytes(), b'FEATURE = 431\n')
            self.assertFalse((install_root / 'app/src/vwa/obsolete.py').exists())
            self.assertFalse((install_root / 'data/cache/pycache').exists())
            self.assertFalse((install_root / 'data/cache/qmlcache').exists())
            self.assertEqual((install_root / 'components-data/models/keep.onnx').read_bytes(), b'ONNX_MODEL_KEEP')
            self.assertEqual((install_root / 'jobs/song_01/project.vwa.json').read_text(encoding='utf-8'), '{"song":"keep"}')
            self.assertEqual(json.loads((install_root / 'data/config.json').read_text(encoding='utf-8'))['theme'], 'dark')

            # 6. Tampered delta archive MUST fail cleanly, preserve live 4.3.1 app/, and write failed receipt!
            bad_tx_id = 'tx-tampered-delta-001'
            bad_tx_dir = install_root / '.vwa/transactions' / bad_tx_id
            bad_tx_dir.mkdir(parents=True)
            tampered_zip = base / 'VWA-Delta-Tampered.zip'
            with zipfile.ZipFile(tampered_zip, 'w') as zf:
                zf.writestr('delta-manifest.json', json.dumps({
                    'schema': 2, 'product': 'Transilent.VWA', 'from_version': '4.3.1', 'to_version': '4.3.2',
                    'base_manifest_sha256': _sha256((install_root / 'app/app-manifest.json').read_bytes()),
                    'target_manifest_sha256': 'a' * 64,
                    'added': [], 'changed': [], 'removed': [],
                }))
                zf.writestr('app-manifest.json', b'{"schema":2,"corrupt":true}')
            tampered_sha = _sha256(tampered_zip.read_bytes())
            (bad_tx_dir / 'tx-plan.json').write_text(json.dumps({
                'schema': 2, 'transaction_id': bad_tx_id, 'kind': 'apply_update',
                'update_kind': 'delta', 'install_root': str(install_root),
                'target_version': '4.3.2', 'archive_path': str(tampered_zip),
                'archive_sha256': tampered_sha,
            }), encoding='utf-8')
            fail_proc = subprocess.run(
                [
                    str(self.setup_exe), '--apply-update', '--update-worker',
                    '--transaction', bad_tx_id, '--target-dir', str(install_root), '--no-launch',
                ],
                env=env,
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertNotEqual(fail_proc.returncode, 0)
            fail_res = json.loads(result_path.read_text(encoding='utf-8'))
            self.assertEqual(fail_res['state'], 'failed')
            self.assertEqual(json.loads((install_root / 'app/version.json').read_text(encoding='utf-8'))['version'], '4.3.1')

    def test_frozen_legacy_v40_to_v424_cutover_compatibility_matrix(self):
        fixtures_dir = ROOT / 'tests/fixtures/legacy-update-clients'
        index = json.loads((fixtures_dir / 'index.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(len(index['clients']), 2)

        rev_meta = 'a' * 40
        ms_base = f'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev_meta}/v4.3.0'
        channels_doc = {
            'schema': 1,
            'channels': {
                'stable': {
                    'version': '4.3.0',
                    'tag': 'v4.3.0',
                    'channel': 'stable',
                    'notes': 'VWA v4.3.0 cutover release',
                    'assets_url': 'https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/download/v4.3.0/release-assets.json',
                    'mirror_bases': [{'id': 'modelscope', 'base_url': ms_base, 'priority': 10, 'region': 'cn'}],
                },
                'beta': {
                    'version': '4.3.0-beta.1',
                    'tag': 'v4.3.0-beta.1',
                    'channel': 'beta',
                    'notes': 'VWA v4.3.0 beta',
                    'assets_url': 'https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/download/v4.3.0-beta.1/release-assets.json',
                    'mirror_bases': [{'id': 'modelscope', 'base_url': ms_base, 'priority': 10, 'region': 'cn'}],
                },
            },
        }
        build_update_catalog.verify_channels_manifest(channels_doc)
        channels_bytes = json.dumps(channels_doc).encode('utf-8')

        cutover_assets = {
            'version': '4.3.0',
            'channel': 'stable',
            'desktop_frontend': 'quick',
            'qt_version': '6.10.3',
            'min_inplace_version': '4.3.0',
            'full_package_required': True,
            'full_package_notice': '请下载 VWA-Setup-4.3.0-x64.exe 指向原目录无损升级。',
            'mirror_bases': [{'id': 'modelscope', 'base_url': ms_base, 'priority': 10, 'region': 'cn'}],
            'v2': {
                'schema': 2, 'product': 'Transilent.VWA', 'platform': 'windows-x64', 'layout_schema': 2,
                'program_update': {'name': 'VWA-Program-Update.zip', 'bytes': 1234, 'sha256': 'b' * 64, 'runtime_id': 'c' * 64},
                'deltas': [],
            },
        }
        assets_bytes = json.dumps(cutover_assets).encode('utf-8')
        unexpected_program = json.dumps({
            **cutover_assets,
            'program_update': {'name': 'VWA-Program-Update.zip', 'bytes': 1234, 'sha256': 'b' * 64},
        }).encode('utf-8')

        for row in index['clients']:
            mod = _load_module(fixtures_dir / row['contract'], f'legacy_client_{row["version"].replace(".", "_")}')
            # stable+auto -> ModelScope files page, full_package_required=True, update=None
            r_auto = mod.evaluate_cutover(channels_bytes, assets_bytes, installed=row['version'], channel='stable', source='auto')
            self.assertTrue(r_auto['available'])
            self.assertTrue(r_auto['full_package_required'])
            self.assertIsNone(r_auto['update'])
            self.assertIn('modelscope.cn', r_auto['release_url'])
            self.assertIn('VWA-Setup-4.3.0-x64.exe', r_auto['full_package_notice'])

            # stable+direct -> GitHub tag page
            r_direct = mod.evaluate_cutover(channels_bytes, assets_bytes, installed=row['version'], channel='stable', source='direct')
            self.assertIn('github.com', r_direct['release_url'])
            self.assertIsNone(r_direct['update'])

            # beta+auto -> graduates forward to 4.3.0 cleanly
            r_beta = mod.evaluate_cutover(channels_bytes, assets_bytes, installed=row['version'], channel='beta', source='auto')
            self.assertTrue(r_beta['available'])
            self.assertIsNone(r_beta['update'])

            # catalog malformed -> safe non-crash handling
            r_bad = mod.evaluate_cutover(channels_bytes, b'{not-json', installed=row['version'], channel='stable', source='auto')
            self.assertIsNone(r_bad['update'])

            # unexpected top-level program_update STILL blocked by full_package_required=True
            r_unexp = mod.evaluate_cutover(channels_bytes, unexpected_program, installed=row['version'], channel='stable', source='auto')
            self.assertTrue(r_unexp['full_package_required'])
            self.assertIsNone(r_unexp['update'])

    def test_release_orchestrator_cutover_and_native_dry_run(self):
        cutover_plan = release_orchestrator.compute_stage_plan(
            version='4.3.0', mode='cutover', channel='stable', base_version=None,
        )
        self.assertEqual(cutover_plan['protocol'], 2)
        self.assertTrue(cutover_plan['full_package_required'])
        self.assertIn('VWA-Setup-4.3.0-x64.exe', cutover_plan['stage1_fixed_payloads'])
        self.assertIn('VWA-Core-4.3.0-x64.zip', cutover_plan['stage1_fixed_payloads'])
        self.assertIn('app-manifest.json', cutover_plan['stage1_fixed_payloads'])
        self.assertIn('pack-manifest.json', cutover_plan['stage1_fixed_payloads'])
        self.assertIn('release-assets.json.sig', cutover_plan['stage2_metadata'])
        self.assertIn('sbom.cdx.json', cutover_plan['stage2_metadata'])

        native_plan = release_orchestrator.compute_stage_plan(
            version='4.3.1', mode='native', channel='stable', base_version='4.3.0',
        )
        self.assertEqual(native_plan['protocol'], 2)
        self.assertTrue(native_plan['full_package_required'])
        from tools import build_portable
        self.assertIn('VWA-Core-4.3.1-x64.zip', native_plan['stage1_fixed_payloads'])
        for filename in ('VWA-Core-4.3.0-x64.zip', 'VWA-Windows-x64-PureCore.zip'):
            build_portable._check_output_variant(Path(filename), 'pure_core')
        with self.assertRaises(ValueError):
            build_portable._check_output_variant(Path('VWA-Core-wrong-x64.zip'), 'pure_core')
        self.assertIn('VWA-Setup-4.3.1-x64.exe', native_plan['stage1_fixed_payloads'])
        self.assertIn('VWA-Program-Update.zip', native_plan['stage1_fixed_payloads'])
        self.assertIn('release-assets.json.sig', native_plan['stage2_metadata'])

        # Real CLI --dry-run invocation
        for mode, ver in (('cutover', '4.3.0'), ('native', '4.3.1')):
            proc = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'tools/release_orchestrator.py'),
                 '--version', ver, '--mode', mode, '--maint-root', str(ROOT), '--dry-run'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + '\n' + proc.stderr)
            out = json.loads(proc.stdout)
            self.assertTrue(out['dry_run'])
            self.assertEqual(out['plan']['mode'], mode)

    def test_zero_active_velopack_runtime_references_and_private_key_absent(self):
        # Retired files must not exist
        for retired in (
            'packaging/velopack-launcher',
            'tools/build_velopack.py',
            'src/vwa/app/velopack_bridge.py',
            'packaging/update-clients.json',
            'packaging/Directory.Build.props',
        ):
            self.assertFalse((ROOT / retired).exists(), f'Retired path still exists: {retired}')

        # Zero velopack_bridge / build_velopack / VwaLauncher.csproj references in src/, tools/, .github/
        forbidden_tokens = ('velopack_bridge', 'build_velopack', 'VwaLauncher.csproj', 'update-clients.json')
        for folder in ('src', 'tools', '.github'):
            for path in (ROOT / folder).rglob('*'):
                if not path.is_file() or path.suffix.lower() not in ('.py', '.yml', '.yaml', '.ps1', '.cs', '.json'):
                    continue
                text = path.read_text(encoding='utf-8', errors='replace')
                for tok in forbidden_tokens:
                    self.assertNotIn(tok, text, f'Forbidden retired token {tok!r} in {path.relative_to(ROOT)}')

        # Private signing keys must NEVER exist inside the git repository
        leaked = list(ROOT.rglob('*.private.xml')) + list(ROOT.rglob('*.private.pem'))
        self.assertEqual(leaked, [], f'Private signing key leaked into repository: {leaked}')

        # Public key registry must exist and load cleanly
        keys = release_signing.load_public_keys(root=ROOT)
        self.assertIn('vwa-release-01', keys)

    def test_vwa_setup_v2_cutover_install_signature_and_subsequent_delta(self):
        """End-to-end: VWA-Setup installs signed Protocol v2 Core (no legacy portable-metadata),
        rejects tampered release-assets.json fail-closed, preserves app/app-manifest.json + app/VWA.exe,
        and cleanly accepts a subsequent v4.3.1 delta update."""
        if self.setup_exe is None:
            self.skipTest('Windows .NET 4.8 csc.exe required')

        import functools
        import http.server
        import threading

        with tempfile.TemporaryDirectory(dir=ROOT / 'work', prefix='vwa-v2-cutover-e2e-', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            priv_xml = base / 'cutover.private.xml'
            keys_path = base / 'keys.json'
            pub = release_signing.generate_keypair_with_dotnet(priv_xml, key_id='cutover-k1', key_size=2048)
            keys_path.write_text(json.dumps({'schema': 1, 'keys': [pub]}, indent=2) + '\n', encoding='utf-8', newline='\n')

            # 1. Build Pure Core 4.3.0 archive & app-manifest.json
            stage_430 = base / 'Stage430'
            files_430 = {
                'version.json': json.dumps({'version': '4.3.0', 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'}).encode('utf-8'),
                'VWA.exe': b'MZ-LAUNCHER-430',
                'models/\u6765\u6e90\u8bf4\u660e.md': b'notice',
                'src/launch.py': b'print("v4.3.0-fresh")\n',
                'src/vwa/__init__.py': b'__version__ = "4.3.0"\n',
                'components/native-audio/vwa_native_output.dll': b'MZ-NATIVE-430',
                'LICENSE': b'MIT\n',
            }
            for rel, content in files_430.items():
                p = stage_430 / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)

            serve_dir = base / 'serve'
            serve_dir.mkdir()
            mf_430_path = serve_dir / 'app-manifest.json'
            mf_430 = build_app_manifest.build_app_manifest(stage_430, version='4.3.0', output=mf_430_path)
            core_zip = serve_dir / 'VWA-Core-4.3.0-x64.zip'
            with zipfile.ZipFile(core_zip, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
                for rel, content in files_430.items():
                    zf.writestr('VWA/' + rel, content)
                zf.write(mf_430_path, 'VWA/app-manifest.json')

            assets_doc = {
                'version': '4.3.0',
                'channel': 'stable',
                'desktop_frontend': 'quick',
                'qt_version': '6.10.3',
                'full_package_required': True,
                'full_package_notice': 'Cutover v4.3.0',
                'v2': {
                    'schema': 2,
                    'product': 'Transilent.VWA',
                    'platform': 'windows-x64',
                    'layout_schema': 2,
                    'minimum_engine': '4.3.0',
                    'minimum_inplace_version': '4.3.0',
                    'app_manifest': {'name': 'app-manifest.json', 'bytes': mf_430_path.stat().st_size, 'sha256': _sha256(mf_430_path.read_bytes())},
                    'core_archive': {'name': core_zip.name, 'bytes': core_zip.stat().st_size, 'sha256': _sha256(core_zip.read_bytes())},
                    'deltas': [],
                },
            }
            assets_path = serve_dir / 'release-assets.json'
            sig_path = serve_dir / 'release-assets.json.sig'
            assets_path.write_text(json.dumps(assets_doc, indent=2) + '\n', encoding='utf-8', newline='\n')
            release_signing.sign_file_with_dotnet(assets_path, priv_xml, key_id='cutover-k1', output_path=sig_path)

            class _QuietHandler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, format, *args):
                    return

            handler = functools.partial(_QuietHandler, directory=str(serve_dir))
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, VWA_TESTING='1', VWA_TEST_SIGNING_KEYS=str(keys_path), VWA_TEST_SKIP_REGISTRATION='1')
                install_dir = base / 'FreshVwa430'
                manifest_base = f'http://127.0.0.1:{port}'

                # 2. Tamper release-assets.json without updating .sig -> Setup MUST fail-closed!
                good_bytes = assets_path.read_bytes()
                assets_path.write_bytes(good_bytes.replace(b'Cutover v4.3.0', b'Tampered 4.3.0'))
                bad_proc = subprocess.run(
                    [
                        str(self.setup_exe), '--headless', '--layout', 'split', '--packs', 'core',
                        '--manifest-base', manifest_base, '--target-dir', str(install_dir),
                        '--no-shortcuts', '--no-launch',
                    ],
                    env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
                )
                self.assertNotEqual(bad_proc.returncode, 0, 'Tampered v2 release-assets.json should fail-closed')
                self.assertIn('signature_invalid', bad_proc.stdout + bad_proc.stderr)

                assets_path.write_text(json.dumps({'version': '4.3.0', 'portable_variants': {
                    'core': {'version': '4.3.0', 'variant': 'core', 'archive': assets_doc['v2']['core_archive']},
                }}), encoding='utf-8')
                stripped = subprocess.run(bad_proc.args, env=env, capture_output=True, timeout=30)
                self.assertNotEqual(stripped.returncode, 0)
                self.assertIn(b'signature_invalid', stripped.stderr + stripped.stdout)

                # 3. Restore signed release-assets.json -> Setup installs Split Layout v2 cleanly!
                assets_path.write_bytes(good_bytes)
                ok_proc = subprocess.run(
                    [
                        str(self.setup_exe), '--headless',
                        '--manifest-base', manifest_base, '--target-dir', str(install_dir),
                        '--no-shortcuts', '--no-launch',
                    ],
                    env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=45,
                )
                self.assertEqual(ok_proc.returncode, 0, ok_proc.stdout + '\n' + ok_proc.stderr)
                from vwa import resolve_layout_roots
                self.assertEqual(json.loads((install_dir / 'layout.json').read_bytes())['mode'], 'user')
                self.assertEqual(resolve_layout_roots(install_dir, {}).default_jobs_root, install_dir / 'jobs')
                self.assertTrue((install_dir / 'VWA.exe').is_file())
                self.assertTrue((install_dir / 'app/VWA.exe').is_file())
                self.assertTrue((install_dir / 'app/app-manifest.json').is_file())
                self.assertEqual((install_dir / 'app/app-manifest.json').read_bytes(), mf_430_path.read_bytes())

                # 4. Build v4.3.1 delta (updating VWA.exe and src/launch.py) and apply cleanly!
                stage_431 = base / 'Stage431'
                files_431 = dict(files_430)
                files_431['version.json'] = json.dumps({'version': '4.3.1', 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'}).encode('utf-8')
                files_431['VWA.exe'] = b'MZ-LAUNCHER-431'
                files_431['src/launch.py'] = b'print("v4.3.1-after-fresh-cutover")\n'
                for rel, content in files_431.items():
                    p = stage_431 / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(content)
                mf_431_path = base / 'app-manifest-431.json'
                mf_431 = build_app_manifest.build_app_manifest(stage_431, version='4.3.1', output=mf_431_path)
                self.assertEqual(mf_430['runtime_id'], mf_431['runtime_id'])
                delta_zip = base / 'VWA-Delta-4.3.0-to-4.3.1.zip'
                delta_rec = build_delta.build_delta(mf_430_path, mf_431_path, stage_431, delta_zip)

                tx_id = 'tx-fresh-cutover-delta-431'
                tx_dir = install_dir / '.vwa/transactions' / tx_id
                tx_dir.mkdir(parents=True, exist_ok=True)
                signed = tx_dir / 'release-assets.json'
                signed.write_text(json.dumps({'version': '4.3.1', 'v2': {
                    'schema': 2, 'layout_schema': 2, 'deltas': [delta_rec],
                }}), encoding='utf-8')
                release_signing.sign_file_with_dotnet(
                    signed, priv_xml, key_id='cutover-k1', output_path=tx_dir / 'release-assets.json.sig')
                (tx_dir / 'tx-plan.json').write_text(json.dumps({
                    'schema': 2, 'protocol': 2, 'transaction_id': tx_id, 'kind': 'apply_update',
                    'update_kind': 'delta', 'install_root': str(install_dir),
                    'target_version': '4.3.1', 'archive_path': str(delta_zip),
                    'archive_sha256': delta_rec['sha256'],
                }, indent=2) + '\n', encoding='utf-8', newline='\n')
                upd_proc = subprocess.run(
                    [
                        str(self.setup_exe), '--apply-update', '--update-worker',
                        '--transaction', tx_id, '--target-dir', str(install_dir), '--no-launch',
                    ],
                    env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
                )
                self.assertEqual(upd_proc.returncode, 0, upd_proc.stdout + '\n' + upd_proc.stderr)
                self.assertEqual((install_dir / 'VWA.exe').read_bytes(), b'MZ-LAUNCHER-431')
                self.assertEqual((install_dir / 'app/VWA.exe').read_bytes(), b'MZ-LAUNCHER-431')
                self.assertEqual((install_dir / 'app/src/launch.py').read_bytes(), b'print("v4.3.1-after-fresh-cutover")\n')
            finally:
                server.shutdown()
                server.server_close()

    def test_program_and_core_signed_catalog_binding(self):
        if self.setup_exe is None:
            self.skipTest('Windows Setup required')
        import shutil
        from tools import build_app_update
        from tools.update_apply import QUICK_PROGRAM_REQUIRED

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            install = base / 'install'
            files = {name: b'program' for name in QUICK_PROGRAM_REQUIRED}
            files.update({'VWA.exe': b'MZ-base', 'dependencies/manifest.json': b'{}'})
            _make_split_install(install, '4.3.0', files)
            private = base / 'test.private.xml'
            keys = base / 'keys.json'
            public = release_signing.generate_keypair_with_dotnet(private, key_id='local', key_size=2048)
            keys.write_text(json.dumps({'schema': 1, 'keys': [public]}), encoding='utf-8')
            env = dict(os.environ, VWA_TESTING='1', VWA_TEST_SIGNING_KEYS=str(keys))
            prefix = f'https://www.modelscope.cn/datasets/{release_orchestrator.MS_REPO}/resolve'
            for kind, version in [('program', '4.3.1'), ('core', '4.3.2')]:
                assets = base / version / 'assets'
                assets.mkdir(parents=True)
                stage = base / version / 'app'
                shutil.copytree(install / 'app', stage)
                (stage / 'version.json').write_text(
                    release_orchestrator._simulation_version(ROOT, version, 'stable'), encoding='utf-8')
                (stage / 'VWA.exe').write_bytes(b'MZ-' + version.encode())
                (stage / 'release-inventory.json').write_bytes(version.encode())
                mf = assets / 'app-manifest.json'
                doc = build_app_manifest.build_app_manifest(stage, version=version, output=mf)
                setup = assets / f'VWA-Setup-{version}-x64.exe'
                shutil.copyfile(self.setup_exe, setup)
                core = assets / f'VWA-Core-{version}-x64.zip'
                with zipfile.ZipFile(core, 'w') as archive:
                    for row in doc['files']:
                        archive.write(stage / row['path'], 'VWA/' + row['path'])
                    archive.write(mf, 'VWA/app-manifest.json')
                summary = release_orchestrator._asset_summary
                v2 = {'schema': 2, 'layout_schema': 2, 'minimum_engine': version,
                      'minimum_inplace_version': '4.3.0', 'setup': summary(setup),
                      'app_manifest': summary(mf), 'core_archive': summary(core)}
                if kind == 'program':
                    v2['program_update'] = build_app_update.build(
                        assets / 'VWA-Program-Update.zip', runtime_id=doc['runtime_id'], app_dir=stage)
                payload = prefix + '/' + 'a' * 40 + '/v' + version
                meta = prefix + '/' + 'b' * 40 + '/v' + version
                catalog = {'version': version, 'channel': 'stable', 'full_package_required': True,
                           'v2': v2, 'mirror_bases': [{'id': 'modelscope', 'base_url': payload, 'priority': 10}]}
                signed = assets / 'release-assets.json'
                signed.write_text(json.dumps(catalog), encoding='utf-8')
                release_signing.sign_file_with_dotnet(
                    signed, private, key_id='local', output_path=assets / 'release-assets.json.sig')
                build_update_catalog.update_channels_manifest(
                    assets.parent / 'channels.json', version=version, channel='stable',
                    mirror_bases=[{'id': 'modelscope', 'base_url': meta, 'priority': 10}])
                with patch.dict(os.environ, env):
                    self.assertTrue(release_orchestrator._verify_gate_a_v2(
                        assets, version, 'stable', 'b' * 40, 'a' * 40)['ok'])
                    import io

                    def pinned_read(request, timeout):
                        url, name = request.full_url.rsplit('/', 1)
                        self.assertEqual(url, meta if name.startswith('release-assets.') else payload)
                        return io.BytesIO((assets / name).read_bytes())

                    with patch.object(updater, 'read_small', return_value=(assets.parent / 'channels.json').read_bytes()), \
                            patch.object(release_orchestrator.urllib.request, 'urlopen', pinned_read):
                        self.assertTrue(release_orchestrator._verify_gate_a_v2(
                            assets, version, 'stable', 'b' * 40, 'a' * 40, live=True)['ok'])
                self.assertTrue(release_orchestrator._verify_gate_b_setup_routing(
                    assets_dir=assets, version=version, expected_target_base=payload,
                    expected_base_url_for_parts={}, test_keys=keys)['ok'])

                def reader(url, source, **kwargs):
                    if url.endswith('channels.json'):
                        return (assets.parent / 'channels.json').read_bytes()
                    self.assertEqual(kwargs['mirror_bases'][0]['base_url'], meta)
                    return (assets / url.rsplit('/', 1)[1]).read_bytes()

                def download(record, folder, progress, check, source):
                    self.assertEqual(record['mirrors'][0]['url'], payload + '/' + record['name'])
                    return assets / record['name']

                with patch.dict(os.environ, env), patch.object(updater, 'ROOT', install / 'app'):
                    release = updater.check_release(source='modelscope', reader=reader, channel='stable')
                    self.assertEqual(release['update']['kind'], 'v2_' + kind)
                    plan = updater.prepare_update(release, root=install / 'app', downloader=download)
                original = plan.read_bytes()
                info = json.loads(original)
                cmd = [str(self.setup_exe), '--apply-update', '--update-worker', '--transaction',
                       info['transaction_id'], '--target-dir', str(install), '--no-launch']
                if kind == 'program':
                    for key, digest in [('archive_path', 'archive_sha256'),
                                        ('staged_setup_exe', 'staged_setup_sha256'),
                                        ('target_app_manifest_path', 'target_app_manifest_sha256')]:
                        bad = dict(info, require_signature=False)
                        bad[key], bad[digest] = str(core), summary(core)['sha256']
                        plan.write_text(json.dumps(bad), encoding='utf-8')
                        failed = subprocess.run(cmd, env=env, capture_output=True, timeout=30)
                        self.assertNotEqual(failed.returncode, 0)
                        self.assertIn(b'signature_invalid', failed.stderr + failed.stdout)
                        self.assertEqual((install / 'VWA.exe').read_bytes(), b'MZ-LAUNCHER-BASE')
                    # The detached path must reject an untrusted executable before starting it.
                    shutil.copyfile(self.setup_exe, install / 'VWA-Setup.exe')
                    bad = dict(info, staged_setup_exe=str(core), staged_setup_sha256=summary(core)['sha256'])
                    plan.write_text(json.dumps(bad), encoding='utf-8')
                    detached = subprocess.run([str(install / 'VWA-Setup.exe'), '--apply-update', *cmd[3:]],
                                              env=env, capture_output=True, timeout=30)
                    self.assertNotEqual(detached.returncode, 0)
                    self.assertIn(b'signature_invalid', detached.stderr + detached.stdout)
                    plan.write_bytes(original)
                result = subprocess.run(cmd, env=env, capture_output=True, timeout=45)
                self.assertEqual(result.returncode, 0, result.stderr)
                receipt = json.loads((install / 'data/cache/updates/last-result.json').read_bytes())
                self.assertEqual(receipt['state'], 'passed')
                self.assertEqual((install / 'app/app-manifest.json').read_bytes(), mf.read_bytes())
                self.assertEqual((install / 'VWA.exe').read_bytes(), (stage / 'VWA.exe').read_bytes())

    def test_embedded_pack_proxy_and_install_root(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            _make_split_install(root, '4.3.0', {})
            env = {k: v for k, v in os.environ.items() if k not in
                   ('VWA_INSTALL_ROOT', 'VWA_DATA_DIR', 'VWA_COMPONENTS_DIR', 'VWA_DESKTOP_ROOT')}
            for mode in ('direct', 'custom', 'system'):
                result = subprocess.run([
                    sys.executable, '-B', str(ROOT / 'src/vwa/app/pack_installer.py'),
                    '--install-root', str(root), '--packs', 'core', '--proxy-mode', mode,
                    '--proxy-url', 'http://localhost:3128',
                ], env=env, capture_output=True, timeout=45)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                cfg = json.loads((root / 'data/config.json').read_bytes())
                self.assertEqual(cfg['network_storage']['proxy_mode'], mode)
                if mode == 'custom':
                    self.assertEqual(cfg['network_storage']['proxy_url'], 'http://localhost:3128')

    def test_pack_installer_unit_contract_and_setup_v2_pack_handoff(self):
        """Verify pack_installer SSOT + honest installed_packs tracking and real VWA-Setup pack handoff."""
        from vwa.app import pack_installer

        # 1. Pure unit contract: canonical order, already-ready skip, partial failure never claims failed pack
        events = []
        installed_calls = []

        installed_calls_ready = []

        def fake_catalog(check=None):
            return [{'id': cid, 'status': 'ready'} for cid in ['game', *installed_calls_ready]]

        def fake_install(cid, *, source='auto', progress=None, check=None):
            installed_calls.append((cid, source))
            if progress:
                progress(50, 100, f'installing {cid}')
            if cid == 'kashi_g2p':
                raise OSError('simulated mirror timeout')
            installed_calls_ready.append(cid)
            if progress:
                progress(100, 100, f'done {cid}')

        summary = pack_installer.install_packs(
            ['pack_ja_lyrics', 'pack_ai_base', 'core'],
            route='modelscope',
            root=ROOT,
            existing_installed=['core', 'pack_ja_lyrics', 'pack_zh_lyrics'],
            emit=events.append,
            catalog_fn=fake_catalog,
            install_fn=fake_install,
        )
        self.assertFalse(summary['ok'])
        self.assertEqual(summary['installed_packs'], ['core', 'pack_ai_base'])
        self.assertEqual(len(summary['failed_packs']), 1)
        self.assertEqual(summary['failed_packs'][0]['pack'], 'pack_ja_lyrics')
        self.assertEqual(summary['failed_packs'][0]['component'], 'kashi_g2p')
        # pack_ai_base runs before pack_ja_lyrics, 'game' skipped as ready, implicit 'ort_webgpu' filtered out
        self.assertEqual([c for c, _ in installed_calls], ['duality_kara2', 'rmvpe', 'tifa', 'romaji_asr', 'kashi_g2p'])
        self.assertTrue(all(src == 'modelscope' for _, src in installed_calls))

        if self.setup_exe is None:
            return

        # 2. Real VWA-Setup.exe --headless --layout split --packs core,pack_ai_base,pack_ja_lyrics handoff
        import functools
        import http.server
        import threading

        with tempfile.TemporaryDirectory(dir=ROOT / 'work', prefix='vwa-pack-handoff-', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            priv_xml = base / 'pack.private.xml'
            keys_path = base / 'keys.json'
            pub = release_signing.generate_keypair_with_dotnet(priv_xml, key_id='pack-k1', key_size=2048)
            keys_path.write_text(json.dumps({'schema': 1, 'keys': [pub]}, indent=2) + '\n', encoding='utf-8', newline='\n')

            # Stub pack_installer.py inside Pure Core ZIP so Setup exercises the exact real subprocess IPC
            stub_pack_py = (
                "import json, os, pathlib, sys\n"
                "args = sys.argv[1:]\n"
                "packs = []\n"
                "root = os.environ.get('VWA_INSTALL_ROOT', '')\n"
                "for i, a in enumerate(args):\n"
                "    if a == '--packs' and i + 1 < len(args):\n"
                "        packs = [x for x in args[i + 1].split(',') if x]\n"
                "comp_dir = pathlib.Path(root) / 'components-data' / 'pack-markers'\n"
                "comp_dir.mkdir(parents=True, exist_ok=True)\n"
                "installed = ['core']\n"
                "failed = []\n"
                "fail_pack = os.environ.get('VWA_TEST_FAIL_PACK', '')\n"
                "for idx, p in enumerate(packs, 1):\n"
                "    print(json.dumps({'event': 'progress', 'pack': p, 'component': p, 'percent': idx * 50, 'message': 'Installing ' + p}), flush=True)\n"
                "    if p == fail_pack:\n"
                "        failed.append({'pack': p, 'component': p, 'error': 'forced_test_error'})\n"
                "        print(json.dumps({'event': 'pack_error', 'pack': p, 'component': p, 'error': 'forced_test_error'}), flush=True)\n"
                "        continue\n"
                "    (comp_dir / (p + '.ready')).write_text('ok', encoding='utf-8')\n"
                "    installed.append(p)\n"
                "print(json.dumps({'event': 'summary', 'ok': not failed, 'installed_packs': installed, 'failed_packs': failed}), flush=True)\n"
                "raise SystemExit(0 if not failed else 1)\n"
            ).encode('utf-8')

            stage = base / 'StageCore'
            files = {
                'version.json': json.dumps({'version': '4.3.0', 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'}).encode('utf-8'),
                'VWA.exe': b'MZ-LAUNCHER-PACK',
                'src/launch.py': b'print("v4.3.0")\n',
                'src/vwa/__init__.py': b'',
                'src/vwa/app/__init__.py': b'',
                'src/vwa/app/pack_installer.py': stub_pack_py,
                'LICENSE': b'MIT\n',
            }
            for rel, content in files.items():
                p = stage / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)

            serve_dir = base / 'serve'
            serve_dir.mkdir()
            mf_path = serve_dir / 'app-manifest.json'
            build_app_manifest.build_app_manifest(stage, version='4.3.0', output=mf_path)
            core_zip = serve_dir / 'VWA-Core-4.3.0-x64.zip'
            with zipfile.ZipFile(core_zip, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
                for rel, content in files.items():
                    zf.writestr('VWA/' + rel, content)
                zf.write(mf_path, 'VWA/app-manifest.json')

            assets_doc = {
                'version': '4.3.0',
                'channel': 'stable',
                'desktop_frontend': 'quick',
                'qt_version': '6.10.3',
                'full_package_required': True,
                'full_package_notice': 'Cutover',
                'v2': {
                    'schema': 2, 'product': 'Transilent.VWA', 'platform': 'windows-x64',
                    'layout_schema': 2, 'minimum_engine': '4.3.0', 'minimum_inplace_version': '4.3.0',
                    'app_manifest': {'name': 'app-manifest.json', 'bytes': mf_path.stat().st_size, 'sha256': _sha256(mf_path.read_bytes())},
                    'core_archive': {'name': core_zip.name, 'bytes': core_zip.stat().st_size, 'sha256': _sha256(core_zip.read_bytes())},
                    'deltas': [],
                },
            }
            assets_path = serve_dir / 'release-assets.json'
            sig_path = serve_dir / 'release-assets.json.sig'
            assets_path.write_text(json.dumps(assets_doc, indent=2) + '\n', encoding='utf-8', newline='\n')
            release_signing.sign_file_with_dotnet(assets_path, priv_xml, key_id='pack-k1', output_path=sig_path)

            class _Quiet(http.server.SimpleHTTPRequestHandler):
                def log_message(self, format, *args):
                    return

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(_Quiet, directory=str(serve_dir)))
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base_env = dict(
                    os.environ,
                    VWA_TESTING='1',
                    VWA_TEST_SIGNING_KEYS=str(keys_path),
                    VWA_SETUP_PACK_PYTHON=sys.executable,
                    VWA_TEST_SKIP_REGISTRATION='1',
                )
                # 2a. Full success: both selected packs downloaded into components-data/ and recorded in install.json
                ok_dir = base / 'InstalledOk'
                proc_ok = subprocess.run(
                    [
                        str(self.setup_exe), '--headless', '--layout', 'split',
                        '--packs', 'core,pack_ai_base,pack_ja_lyrics',
                        '--manifest-base', f'http://127.0.0.1:{port}',
                        '--target-dir', str(ok_dir), '--no-shortcuts', '--no-launch',
                    ],
                    env=base_env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=45,
                )
                self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + '\n' + proc_ok.stderr)
                self.assertTrue((ok_dir / 'components-data/pack-markers/pack_ai_base.ready').is_file())
                self.assertTrue((ok_dir / 'components-data/pack-markers/pack_ja_lyrics.ready').is_file())
                self.assertFalse((ok_dir / 'app/cache/pycache').exists())
                install_meta = json.loads((ok_dir / '.vwa/install.json').read_text(encoding='utf-8'))
                self.assertEqual(install_meta['installed_packs'], ['core', 'pack_ai_base', 'pack_ja_lyrics'])

                # 2b. Partial failure: pack_ja_lyrics fails -> Setup reports non-zero, Core stays intact,
                # and install.json ONLY claims ['core', 'pack_ai_base'] (never lies about failed pack!)
                fail_dir = base / 'InstalledPartial'
                fail_env = dict(base_env, VWA_TEST_FAIL_PACK='pack_ja_lyrics')
                proc_fail = subprocess.run(
                    [
                        str(self.setup_exe), '--headless', '--layout', 'split',
                        '--packs', 'core,pack_ai_base,pack_ja_lyrics',
                        '--manifest-base', f'http://127.0.0.1:{port}',
                        '--target-dir', str(fail_dir), '--no-shortcuts', '--no-launch',
                    ],
                    env=fail_env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=45,
                )
                self.assertNotEqual(proc_fail.returncode, 0)
                self.assertTrue((fail_dir / 'layout.json').is_file())
                self.assertTrue((fail_dir / 'components-data/pack-markers/pack_ai_base.ready').is_file())
                self.assertFalse((fail_dir / 'components-data/pack-markers/pack_ja_lyrics.ready').exists())
                partial_meta = json.loads((fail_dir / '.vwa/install.json').read_text(encoding='utf-8'))
                self.assertEqual(partial_meta['installed_packs'], ['core', 'pack_ai_base'])
                core_zip.rename(serve_dir / 'offline.zip')
                retry = subprocess.run(proc_fail.args, env=base_env, capture_output=True, timeout=30)
                self.assertEqual(retry.returncode, 0, retry.stderr)
                self.assertTrue((fail_dir / 'components-data/pack-markers/pack_ja_lyrics.ready').is_file())
            finally:
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
