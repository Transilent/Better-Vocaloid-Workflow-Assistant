"""End-to-end tests for the standalone zero-dependency VWA Cross-Version Data Migrator (.NET 4.8 WPF)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

APP = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = APP / 'tools/build_setup.ps1'
CSC_PATH = Path(r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe')


def _seed_old_install(root: Path, version: str = '2.1.0') -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / 'VWA.exe').write_bytes(b'MZ-old-vwa')
    (root / 'version.json').write_text(json.dumps({'version': version}), encoding='utf-8')
    (root / 'config.json').write_text(json.dumps({
        'python': str(root / 'dependencies/vocal2midi/python/python.exe'),
        'ffmpeg': str(root / 'dependencies/ffmpeg/ffmpeg.exe'),
        'theme': 'light',
        'ui_language': 'ja',
        'last_output_dir': str(root / 'jobs/song_alpha'),
        'custom_pref': 99,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    (root / 'cache').mkdir(exist_ok=True)
    (root / 'cache/workspace.json').write_text(json.dumps({'theme': 'light', 'scale': 1.15}), encoding='utf-8')
    (root / 'cache/recent-items.json').write_text(
        json.dumps([{'path': str(root / 'jobs/song_alpha/audio/lead.wav'), 'kind': 'audio'}]),
        encoding='utf-8',
    )
    (root / 'jobs/song_alpha/audio').mkdir(parents=True)
    (root / 'jobs/song_alpha/status.json').write_text('{"state":"done"}', encoding='utf-8')
    (root / 'jobs/song_alpha/audio/lead.wav').write_bytes(b'RIFF-fake-lead')
    (root / 'user-presets').mkdir(exist_ok=True)
    (root / 'user-presets/library.json').write_text('{"presets":["custom-1"]}', encoding='utf-8')
    (root / 'cache/accounts/bilibili').mkdir(parents=True)
    (root / 'cache/accounts/bilibili/session.json').write_text('{"logged_in":true}', encoding='utf-8')
    (root / 'publish-packages/pkg1').mkdir(parents=True)
    (root / 'publish-packages/pkg1/draft.json').write_text('{"title":"demo"}', encoding='utf-8')
    (root / 'dependencies/optional/bs-roformer/current-cuda').mkdir(parents=True)
    (root / 'dependencies/optional/bs-roformer/current-cuda/installed.json').write_text('{"tier":"cuda"}', encoding='utf-8')
    q_dir = root / 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml'
    q_dir.mkdir(parents=True, exist_ok=True)
    (q_dir / 'qwen3_asr_llm.f16.gguf').write_bytes(b'qwen-llm-bytes')
    (q_dir / 'qwen3_asr_encoder_backend.fp16.onnx').write_bytes(b'qwen-be-bytes')
    (q_dir / 'qwen3_asr_encoder_frontend.fp16.onnx').write_bytes(b'qwen-fe-bytes')


def _seed_new_install(root: Path, version: str = '4.0.0', *, preinstall_qwen_llm: bool = False) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / 'VWA.exe').write_bytes(b'MZ-new-vwa-4.0.0')
    (root / 'release-inventory.json').write_text('{"variant":"core"}', encoding='utf-8')
    (root / 'version.json').write_text(json.dumps({'version': version, 'desktop_frontend': 'quick'}), encoding='utf-8')
    (root / 'config.json').write_text(json.dumps({
        'python': '@/dependencies/vocal2midi/python/python.exe',
        'ffmpeg': '@/dependencies/ffmpeg/ffmpeg.exe',
        'theme': 'dark',
        'new_v3_default': True,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    # Existing target job file that must NEVER be overwritten
    (root / 'jobs/song_alpha').mkdir(parents=True)
    (root / 'jobs/song_alpha/status.json').write_text('{"state":"newer-target"}', encoding='utf-8')
    if preinstall_qwen_llm:
        q_dir = root / 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml'
        q_dir.mkdir(parents=True, exist_ok=True)
        (q_dir / 'qwen3_asr_llm.f16.gguf').write_bytes(b'official-new-qwen-llm')


class DataMigratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = None
        cls.exe_path = None
        if os.name == 'nt' and CSC_PATH.is_file():
            cls._tmpdir = tempfile.TemporaryDirectory(dir=APP / 'work', prefix='vwa-setup-mig-', ignore_cleanup_errors=True)
            cls.exe_path = Path(cls._tmpdir.name) / 'VWA-Setup.exe'
            ps_exe = Path(r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe')
            ps_bin = str(ps_exe) if ps_exe.is_file() else 'powershell.exe'
            res = subprocess.run(
                [ps_bin, '-NoProfile', '-ExecutionPolicy', 'Bypass',
                 '-File', str(BUILD_SCRIPT), '-OutputPath', str(cls.exe_path), '-Version', '4.0.0'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
            )
            if res.returncode != 0:
                raise RuntimeError(f'Failed to compile VWA-Setup.exe:\n{res.stdout}\n{res.stderr}')

    @classmethod
    def tearDownClass(cls):
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()

    def test_01_sources_and_build_script_exist(self):
        required = (
            'packaging/online-installer/app.manifest',
            'packaging/online-installer/I18n.cs',
            'packaging/online-installer/WindowsIntegration.cs',
            'packaging/online-installer/MigrationEngine.cs',
            'packaging/online-installer/InstallerWindow.cs',
            'packaging/online-installer/InstallerWindow.Migration.cs',
            'packaging/online-installer/Program.cs',
            'tools/build_setup.ps1',
        )
        for rel in required:
            self.assertTrue((APP / rel).is_file(), f'Missing unified setup/migrator file: {rel}')

    def test_02_safe_copy_cjk_paths_config_merge_non_destructive_and_receipt(self):
        if self.exe_path is None:
            self.skipTest('Built-in .NET 4.x csc.exe not available on this host')

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            old_dir = base / '旧版 VWA 2.1.0'
            new_dir = base / '新版 VWA 4.0.0'
            _seed_old_install(old_dir, '2.1.0')
            _seed_new_install(new_dir, '4.0.0', preinstall_qwen_llm=True)

            r = subprocess.run(
                [str(self.exe_path), '--headless', '--source', str(old_dir), '--target', str(new_dir),
                 '--mode', 'copy', '--no-launch'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
            )
            self.assertEqual(r.returncode, 0, f'Copy migration failed:\n{r.stdout}\n{r.stderr}')
            self.assertIn('HEADLESS_MIGRATE_OK', r.stdout)

            # Config smart-merge preserves target internal keys & rewrites old paths & creates backup
            cfg = json.loads((new_dir / 'config.json').read_text(encoding='utf-8'))
            self.assertEqual(cfg['python'], '@/dependencies/vocal2midi/python/python.exe')
            self.assertEqual(cfg['ffmpeg'], '@/dependencies/ffmpeg/ffmpeg.exe')
            self.assertTrue(cfg['new_v3_default'])
            self.assertEqual(cfg['theme'], 'light')
            self.assertEqual(cfg['custom_pref'], 99)
            self.assertEqual(Path(cfg['last_output_dir']).resolve(), (new_dir / 'jobs/song_alpha').resolve())
            self.assertTrue((new_dir / 'config.json.before-migrate.bak').is_file())

            # State JSONs migrated & paths rewritten
            self.assertEqual(json.loads((new_dir / 'cache/workspace.json').read_text(encoding='utf-8'))['scale'], 1.15)
            recent = json.loads((new_dir / 'cache/recent-items.json').read_text(encoding='utf-8'))
            self.assertEqual(Path(recent[0]['path']).resolve(), (new_dir / 'jobs/song_alpha/audio/lead.wav').resolve())

            # Existing target files are NOT overwritten; missing files ARE copied
            self.assertEqual((new_dir / 'jobs/song_alpha/status.json').read_text(encoding='utf-8'), '{"state":"newer-target"}')
            self.assertEqual((new_dir / 'jobs/song_alpha/audio/lead.wav').read_bytes(), b'RIFF-fake-lead')
            self.assertTrue((new_dir / 'user-presets/library.json').is_file())
            self.assertTrue((new_dir / 'cache/accounts/bilibili/session.json').is_file())
            self.assertTrue((new_dir / 'publish-packages/pkg1/draft.json').is_file())
            self.assertTrue((new_dir / 'dependencies/optional/bs-roformer/current-cuda/installed.json').is_file())

            # Qwen: preinstalled LLM untouched, missing encoder files copied
            q_dir = new_dir / 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml'
            self.assertEqual((q_dir / 'qwen3_asr_llm.f16.gguf').read_bytes(), b'official-new-qwen-llm')
            self.assertEqual((q_dir / 'qwen3_asr_encoder_backend.fp16.onnx').read_bytes(), b'qwen-be-bytes')
            self.assertEqual((q_dir / 'qwen3_asr_encoder_frontend.fp16.onnx').read_bytes(), b'qwen-fe-bytes')

            # Source remains completely intact in copy mode
            self.assertTrue((old_dir / 'jobs/song_alpha/audio/lead.wav').is_file())
            receipt = json.loads((new_dir / 'cache/updates/migration-receipt.json').read_text(encoding='utf-8'))
            self.assertEqual(receipt['source_version'], '2.1.0')
            self.assertEqual(receipt['target_version'], '4.0.0')
            expected_policy_target = json.loads(
                (APP / 'packaging/migration-rules.json').read_text(encoding='utf-8')
            )['v3_to_v4']['target_version']
            self.assertEqual(receipt['migration_policy_target'], expected_policy_target)
            self.assertEqual(receipt['target_variant'], 'core')
            self.assertEqual(receipt['mode'], 'copy')

    def test_03_same_drive_move_and_safety_guards(self):
        if self.exe_path is None:
            self.skipTest('Built-in .NET 4.x csc.exe not available on this host')

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            old_dir = base / 'OldVWA'
            new_dir = base / 'NewVWA'
            _seed_old_install(old_dir, '1.1.0')
            _seed_new_install(new_dir, '4.0.0')

            # Guard 1: same directory rejected
            r_same = subprocess.run(
                [str(self.exe_path), '--headless', '--source', str(old_dir), '--target', str(old_dir), '--no-launch'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertNotEqual(r_same.returncode, 0)

            # Guard 2: nested directory rejected
            nested = old_dir / 'sub_new'
            nested.mkdir()
            r_nest = subprocess.run(
                [str(self.exe_path), '--headless', '--source', str(old_dir), '--target', str(nested), '--no-launch'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            self.assertNotEqual(r_nest.returncode, 0)

            # Move mode: moves data files, keeps old program binaries intact
            r_move = subprocess.run(
                [str(self.exe_path), '--headless', '--source', str(old_dir), '--target', str(new_dir),
                 '--mode', 'move', '--skip-qwen', '--no-launch'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
            )
            self.assertEqual(r_move.returncode, 0, f'Move migration failed:\n{r_move.stdout}\n{r_move.stderr}')
            self.assertTrue((new_dir / 'jobs/song_alpha/audio/lead.wav').is_file())
            self.assertFalse((old_dir / 'jobs/song_alpha/audio/lead.wav').exists())
            self.assertTrue((old_dir / 'VWA.exe').is_file())
            self.assertTrue((old_dir / 'config.json').is_file())
            self.assertFalse((new_dir / 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml/qwen3_asr_llm.f16.gguf').exists())

    def test_04_core_model_weight_migration_and_v4_delta_pack(self):
        if self.exe_path is None:
            self.skipTest('Built-in .NET 4.x csc.exe not available on this host')

        import hashlib
        import sys
        import zipfile
        sys.path[:0] = [str(APP / 'src'), str(APP)]
        from tools.build_v4_delta_models import build_delta_pack, delta_model_entries

        # 1. Manifest resolves real pinned v4 delta model entries (kashi-g2p-onnx + tifa-1.0-onnx)
        real_entries = delta_model_entries(APP)
        self.assertGreaterEqual(len(real_entries), 20)
        self.assertTrue(any(e['file'].startswith('dependencies/vocal2midi2/models/kashi-g2p-onnx/') for e in real_entries))
        self.assertTrue(any(e['file'].startswith('dependencies/vocal2midi2/models/tifa-1.0-onnx/') for e in real_entries))

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            v3_dir = base / 'VWA-3.0.0'
            core_dir = base / 'VWA-4.0.0-Core'
            _seed_old_install(v3_dir, '3.0.0')
            _seed_new_install(core_dir, '4.0.0')

            # Seed v3-shared base models (all 5 non-delta groups)
            v3_models = {
                'dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx': b'mdx-inst-bytes',
                'models/UVR_MDXNET_KARA_2.onnx': b'kara2-bytes',
                'models/来源说明.md': b'old-v3-notice',
                'dependencies/vocal2midi/experiments/romajiASR/model.onnx': b'romaji-bytes',
                'dependencies/vocal2midi/experiments/GAME-1.0.3-medium-onnx/model.onnx': b'game-bytes',
                'dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx': b'rmvpe-bytes',
            }
            for rel, payload in v3_models.items():
                p = v3_dir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(payload)
            # Core already includes its own models/来源说明.md which must NEVER be overwritten
            (core_dir / 'models').mkdir(parents=True, exist_ok=True)
            (core_dir / 'models/来源说明.md').write_bytes(b'new-v4-notice')

            # Migrate v3 -> v4 Core
            r = subprocess.run(
                [str(self.exe_path), '--headless', '--source', str(v3_dir), '--target', str(core_dir),
                 '--mode', 'copy', '--no-launch'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
            )
            self.assertEqual(r.returncode, 0, f'Core model migration failed:\n{r.stdout}\n{r.stderr}')
            self.assertIn('HEADLESS_MIGRATE_OK', r.stdout)
            self.assertIn('models=5', r.stdout)
            self.assertIn('missing_delta=2', r.stdout)

            # Verify all 5 v3 base models migrated and existing target notice untouched
            self.assertEqual((core_dir / 'dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx').read_bytes(), b'mdx-inst-bytes')
            self.assertEqual((core_dir / 'models/UVR_MDXNET_KARA_2.onnx').read_bytes(), b'kara2-bytes')
            self.assertEqual((core_dir / 'models/来源说明.md').read_bytes(), b'new-v4-notice')
            self.assertEqual((core_dir / 'dependencies/vocal2midi/experiments/romajiASR/model.onnx').read_bytes(), b'romaji-bytes')
            self.assertEqual((core_dir / 'dependencies/vocal2midi/experiments/GAME-1.0.3-medium-onnx/model.onnx').read_bytes(), b'game-bytes')
            self.assertEqual((core_dir / 'dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx').read_bytes(), b'rmvpe-bytes')
            receipt = json.loads((core_dir / 'cache/updates/migration-receipt.json').read_text(encoding='utf-8'))
            self.assertEqual(receipt['summary']['base_model_files_migrated'], 5)
            self.assertEqual(receipt['summary']['missing_v4_delta_models'], [
                'dependencies/vocal2midi2/models/kashi-g2p-onnx',
                'dependencies/vocal2midi2/models/tifa-1.0-onnx',
            ])

            # 2. Build B1 v4 delta pack from synthetic verified repo + source, extract into Core, then migrate Core -> Next Core
            fake_repo = base / 'fake-repo'
            (fake_repo / 'packaging').mkdir(parents=True)
            (fake_repo / 'dependencies').mkdir(parents=True)
            (fake_repo / 'packaging/migration-rules.json').write_text(
                (APP / 'packaging/migration-rules.json').read_text(encoding='utf-8'), encoding='utf-8',
            )
            fake_src = base / 'fake-runtime'
            delta_payloads = {
                'dependencies/vocal2midi2/models/kashi-g2p-onnx/model.onnx': b'kashi-v4-model',
                'dependencies/vocal2midi2/models/tifa-1.0-onnx/tifa.onnx': b'tifa-v4-model',
            }
            manifest_entries = []
            for rel, payload in delta_payloads.items():
                fp = fake_src / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(payload)
                manifest_entries.append({
                    'file': rel, 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest(),
                })
            (fake_repo / 'dependencies/manifest.json').write_text(
                json.dumps({'entries': manifest_entries}), encoding='utf-8',
            )
            out_dir = base / 'delta-out'
            meta = build_delta_pack(fake_src, out_dir, repo_root=fake_repo)
            self.assertEqual(meta['file_count'], 2)
            delta_zip = out_dir / 'VWA-v4-Delta-Models.zip'
            self.assertTrue(delta_zip.is_file())
            with zipfile.ZipFile(delta_zip, 'r') as zf:
                zf.extractall(core_dir)

            # Now migrate 4.0-Core (with delta models installed) -> 4.0.1-Core: ALL 6 groups migrate, missing_delta=0!
            next_core = base / 'VWA-4.0.1-Core'
            _seed_new_install(next_core, '4.0.1')
            r2 = subprocess.run(
                [str(self.exe_path), '--headless', '--source', str(core_dir), '--target', str(next_core),
                 '--mode', 'copy', '--no-launch'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
            )
            self.assertEqual(r2.returncode, 0, f'v4->v4 Core migration failed:\n{r2.stdout}\n{r2.stderr}')
            self.assertIn('missing_delta=0', r2.stdout)
            self.assertEqual((next_core / 'dependencies/vocal2midi2/models/kashi-g2p-onnx/model.onnx').read_bytes(), b'kashi-v4-model')
            self.assertEqual((next_core / 'dependencies/vocal2midi2/models/tifa-1.0-onnx/tifa.onnx').read_bytes(), b'tifa-v4-model')

            # Verify --skip-models flag works cleanly
            skip_core = base / 'VWA-4.0.2-Core'
            _seed_new_install(skip_core, '4.0.2')
            r3 = subprocess.run(
                [str(self.exe_path), '--headless', '--source', str(core_dir), '--target', str(skip_core),
                 '--mode', 'copy', '--skip-models', '--skip-qwen', '--no-launch'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
            )
            self.assertEqual(r3.returncode, 0, f'Skip-models migration failed:\n{r3.stdout}\n{r3.stderr}')
            self.assertIn('models=0', r3.stdout)
            self.assertFalse((skip_core / 'dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx').exists())

    def test_05_move_with_cleanup_old_app_preserves_private_files(self):
        if os.name != 'nt' or not self.exe_path:
            self.skipTest('Windows .NET 4.8 csc.exe required')
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            old_dir = base / 'VWA-Old'
            new_dir = base / 'VWA-New'
            (old_dir / 'src').mkdir(parents=True)
            (old_dir / 'src/old_code.py').write_text('pass\n', encoding='utf-8')
            (old_dir / 'VWA.exe').write_bytes(b'old-exe')
            (old_dir / 'version.json').write_text(json.dumps({'version': '3.0.0'}), encoding='utf-8')
            (old_dir / 'jobs/s1').mkdir(parents=True)
            (old_dir / 'jobs/s1/a.wav').write_bytes(b'audio')
            (old_dir / 'my_private_notes.txt').write_text('do not delete me', encoding='utf-8')
            _seed_new_install(new_dir, '4.0.0')

            res = subprocess.run(
                [str(self.exe_path), '--headless', '--source', str(old_dir), '--target', str(new_dir),
                 '--mode', 'move', '--cleanup-old-app', '--no-launch'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
            )
            self.assertEqual(res.returncode, 0, f'Move+cleanup failed:\n{res.stdout}\n{res.stderr}')
            self.assertEqual((new_dir / 'jobs/s1/a.wav').read_bytes(), b'audio')
            self.assertFalse((old_dir / 'VWA.exe').exists())
            self.assertFalse((old_dir / 'src').exists())
            self.assertFalse((old_dir / 'jobs').exists())
            # Unrelated private file in old_dir MUST remain untouched!
            self.assertEqual((old_dir / 'my_private_notes.txt').read_text(encoding='utf-8'), 'do not delete me')


if __name__ == '__main__':
    unittest.main()
