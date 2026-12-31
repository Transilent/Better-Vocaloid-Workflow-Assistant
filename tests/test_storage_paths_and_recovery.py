"""Storage paths and recovery regression tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from vwa import LayoutRoots, resolve_layout_roots
from vwa.app.data_migration import RECEIPT_REL, detect_legacy_install, migrate_legacy_data


class Stage1PathLayersTests(unittest.TestCase):
    def test_resolve_layout_roots_all_four_modes(self):
        with tempfile.TemporaryDirectory(prefix="vwa-layout-", ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).resolve()
            fake_local = base / "LocalAppData"
            fake_profile = base / "UserProfile"
            clean_env = {
                "LOCALAPPDATA": str(fake_local),
                "USERPROFILE": str(fake_profile),
            }

            # 1. Flat / dev mode (no Update.exe above current/)
            flat_app = base / "dev-vwa"
            flat_app.mkdir(parents=True)
            flat = resolve_layout_roots(flat_app, env=clean_env)
            self.assertIsInstance(flat, LayoutRoots)
            self.assertEqual(flat.mode, "flat")
            self.assertEqual(flat.app_root, flat_app)
            self.assertEqual(flat.data_root, flat_app)
            self.assertEqual(flat.components_root, flat_app)
            self.assertEqual(flat.default_jobs_root, flat_app / "jobs")

            # 2. Velopack Portable mode (<parent>/Update.exe + .portable + current/)
            portable_parent = base / "portable-vwa"
            portable_app = portable_parent / "current"
            portable_app.mkdir(parents=True)
            (portable_parent / "Update.exe").write_bytes(b"stub")
            (portable_parent / ".portable").write_text("", encoding="utf-8")
            portable = resolve_layout_roots(portable_app, env=clean_env)
            self.assertEqual(portable.mode, "velopack_portable")
            self.assertEqual(portable.app_root, portable_app)
            self.assertEqual(portable.data_root, portable_parent / "data")
            self.assertEqual(portable.components_root, portable_parent / "data" / "components-data")
            self.assertEqual(portable.default_jobs_root, portable_parent / "jobs")

            # 3. Velopack Installed mode (<parent>/Update.exe without .portable)
            inst_parent = base / "installed-vwa"
            inst_app = inst_parent / "current"
            inst_app.mkdir(parents=True)
            (inst_parent / "Update.exe").write_bytes(b"stub")
            installed = resolve_layout_roots(inst_app, env=clean_env)
            self.assertEqual(installed.mode, "velopack_installed")
            self.assertEqual(installed.app_root, inst_app)
            self.assertEqual(installed.data_root, fake_local / "VWA-Data")
            self.assertEqual(installed.components_root, fake_local / "VWA-Data" / "components-data")
            self.assertEqual(installed.default_jobs_root, fake_profile / "Documents" / "VWA" / "jobs")
            # Critical Stage 0 invariant: DATA_ROOT must sit outside Velopack InstallRoot
            self.assertFalse(installed.data_root.is_relative_to(inst_parent))
            self.assertFalse(installed.components_root.is_relative_to(inst_parent))

            # 4. Explicit env overrides
            override_env = {
                **clean_env,
                "VWA_DATA_DIR": str(base / "custom-data"),
                "VWA_COMPONENTS_DIR": str(base / "custom-components"),
                "VWA_JOBS_DIR": str(base / "custom-jobs"),
            }
            split = resolve_layout_roots(flat_app, env=override_env)
            self.assertEqual(split.mode, "split")
            self.assertEqual(split.data_root, base / "custom-data")
            self.assertEqual(split.components_root, base / "custom-components")
            self.assertEqual(split.default_jobs_root, base / "custom-jobs")

    def test_split_roots_subprocess_writes_only_to_data_root(self):
        with tempfile.TemporaryDirectory(prefix="vwa-split-sub-", ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            comp_dir = data_dir / "components-data"
            jobs_dir = base / "jobs"
            data_dir.mkdir()
            comp_dir.mkdir()
            jobs_dir.mkdir()
            # Plant a component override inside COMPONENTS_ROOT
            comp_file = comp_dir / "dependencies" / "optional" / "demo-model" / "weights.bin"
            comp_file.parent.mkdir(parents=True)
            comp_file.write_bytes(b"component-bytes")

            script = f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r})\n" + r"""
import json, os
from pathlib import Path
import vwa
from vwa import APP_ROOT
from vwa.app.common import (
    ROOT, DATA_ROOT, COMPONENTS_ROOT, DEFAULT_JOBS_ROOT,
    app_path, saved_path, resolve_component_path, validate_job_root,
    load_config,
)
from vwa.app import vwa_config
from vwa.app.operation_diagnostics import journal_for, close_journal, redact_diagnostic_text
from vwa.state import ui_state, task_index, draft_recovery
from vwa.state.preset_store import PresetStore
from vwa.preparation.preparation_queue import PrepQueueStore

data_dir = Path(os.environ["VWA_DATA_DIR"]).resolve()
comp_dir = Path(os.environ["VWA_COMPONENTS_DIR"]).resolve()
jobs_dir = Path(os.environ["VWA_JOBS_DIR"]).resolve()

assert DATA_ROOT == data_dir, (DATA_ROOT, data_dir)
assert COMPONENTS_ROOT == comp_dir, (COMPONENTS_ROOT, comp_dir)
assert DEFAULT_JOBS_ROOT == jobs_dir, (DEFAULT_JOBS_ROOT, jobs_dir)
assert APP_ROOT != DATA_ROOT

# Component resolution prefers COMPONENTS_ROOT then falls back to APP_ROOT
got_comp = resolve_component_path("dependencies/optional/demo-model/weights.bin")
assert got_comp == (comp_dir / "dependencies/optional/demo-model/weights.bin").resolve(), got_comp
got_bundled = resolve_component_path("packaging/version.json")
assert got_bundled == (APP_ROOT / "packaging/version.json").resolve(), got_bundled

# @/ path round-tripping across DATA_ROOT and COMPONENTS_ROOT
assert app_path("@/cache/sample.json") == (data_dir / "cache/sample.json").resolve()
assert saved_path(data_dir / "cache/sample.json") == "@/cache/sample.json"
assert saved_path(got_comp) == "@/dependencies/optional/demo-model/weights.bin"

# validate_job_root protects APP_ROOT, DATA_ROOT, COMPONENTS_ROOT, and data subdirs
from vwa.app.vwa_paths import is_windows_system_dir
if not is_windows_system_dir(jobs_dir) and not jobs_dir.is_relative_to(APP_ROOT):
    assert validate_job_root(jobs_dir) == jobs_dir
for forbidden in (APP_ROOT, data_dir, comp_dir, data_dir / "cache"):
    try:
        validate_job_root(forbidden)
        raise AssertionError(f"Expected rejection for {forbidden}")
    except ValueError:
        pass

# Mutable writes land strictly inside DATA_ROOT
vwa_config.save_config_changes({"theme": "light"})
assert (data_dir / "config.json").is_file()
assert load_config(False)["theme"] == "light"

ui_state.save_ui_state({"last_page": "tuning"})
assert (data_dir / "cache/ui-state.json").is_file()
assert ui_state.load_last_route() == "tuning"

# Preparation draft & workflow settings must round-trip strictly via DATA_ROOT (not APP_ROOT)
from vwa.preparation import preparation_commands as prep_cmd, workflow as prep_workflow
draft = prep_cmd.PreparationDraft().edit("language", "ja").edit("project_formats", ["svp", "ustx"]).edit("expression_tier", "full_reference")
prep_cmd.save_draft_settings(draft)
restored = prep_cmd.restore_draft_settings(prep_cmd.PreparationDraft())
assert restored.view["language"] == "ja", restored.view["language"]
assert set(restored.view["project_formats"]) == {"svp", "ustx"}, restored.view["project_formats"]
assert restored.view["expression_tier"] == "full_reference", restored.view["expression_tier"]
assert not (APP_ROOT / "cache/ui-state.json").samefile(data_dir / "cache/ui-state.json") if (APP_ROOT / "cache/ui-state.json").exists() else True
prep_workflow.save_state(prep_workflow.default_graph(), {**prep_workflow.DEFAULT_OPTIONS, "language": "en"}, {}, "自定义")
assert prep_workflow.read_state()["options"]["language"] == "en"

task_index.sync_entries(entries={})
assert (data_dir / "cache/tasks-index.sqlite3").is_file()

draft_recovery.save_draft("mixdown", {"master_gain": 0.0})
assert (data_dir / "cache/recovery/mixdown.draft.json").is_file()

dummy_audio = data_dir / "sample.wav"
dummy_audio.write_bytes(b"RIFF")
queue = PrepQueueStore()
queue.enqueue(str(dummy_audio))
assert (data_dir / "cache/prep-queue.json").is_file()

store = PresetStore()
assert store.root == (data_dir / "user-presets").resolve()

journal = journal_for()
journal.event("session_start", kind="startup")
close_journal()
assert (data_dir / "cache/diagnostics/operations.jsonl").is_file()

# Diagnostic redaction masks APP_ROOT, DATA_ROOT and COMPONENTS_ROOT
redacted = redact_diagnostic_text(f"err at {data_dir}\\cfg and {comp_dir}\\mdl and {APP_ROOT}\\src")
assert str(data_dir) not in redacted and str(comp_dir) not in redacted and str(APP_ROOT) not in redacted, redacted

print("SPLIT_OK")
"""
            env = {
                **os.environ,
                "PYTHONUTF8": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": str(ROOT / "src"),
                "VWA_DATA_DIR": str(data_dir),
                "VWA_COMPONENTS_DIR": str(comp_dir),
                "VWA_JOBS_DIR": str(jobs_dir),
            }
            proc = subprocess.run(
                [sys.executable, "-B", "-c", script],
                cwd=str(base),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
            self.assertIn("SPLIT_OK", proc.stdout)

    def test_legacy_migration_non_destructive_and_idempotent(self):
        with tempfile.TemporaryDirectory(prefix="vwa-mig-", ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).resolve()
            legacy = base / "old-flat-vwa"
            data_root = base / "new-data-root"
            (legacy / "user-presets").mkdir(parents=True)
            (legacy / "cache" / "accounts").mkdir(parents=True)
            (legacy / "cache" / "tuning-sessions" / "sess1").mkdir(parents=True)
            (legacy / "config.json").write_text(json.dumps({"theme": "dark", "ui_scale": 115}), encoding="utf-8")
            (legacy / "user-presets" / "library.json").write_text('{"entries":[]}', encoding="utf-8")
            (legacy / "cache" / "accounts" / "bilibili-session.json").write_text('{"v":1}', encoding="utf-8")
            (legacy / "cache" / "tuning-sessions" / "sess1" / "state.json").write_text('{"ok":true}', encoding="utf-8")

            self.assertEqual(detect_legacy_install((base / "empty", legacy), data_root=data_root), legacy)

            tickets = legacy / "feedback-tickets.json"
            tickets.write_bytes(b'{"tickets":[{"ticket_id":"test"}]}')
            receipt = migrate_legacy_data(legacy, data_root)
            self.assertEqual((data_root / tickets.name).read_bytes(), tickets.read_bytes())
            self.assertIsNotNone(receipt)
            self.assertFalse(receipt.get("skipped", False))
            self.assertTrue((data_root / RECEIPT_REL).is_file())
            from vwa.app.vwa_config import load_validated_config
            migrated_cfg, _ = load_validated_config(data_root, persist_migration=False)
            self.assertEqual(migrated_cfg["ui_scale"], 115)
            self.assertTrue((data_root / "user-presets" / "library.json").is_file())
            self.assertTrue((data_root / "cache" / "accounts" / "bilibili-session.json").is_file())
            self.assertTrue((data_root / "cache" / "tuning-sessions" / "sess1" / "state.json").is_file())

            # Non-destructive: legacy files untouched
            self.assertTrue((legacy / "config.json").is_file())
            self.assertTrue((legacy / "user-presets" / "library.json").is_file())

            # Idempotent: second run is a no-op
            self.assertIsNone(detect_legacy_install((legacy,), data_root=data_root))
            receipt2 = migrate_legacy_data(legacy, data_root)
            self.assertTrue(receipt2.get("skipped"))

    def test_resolve_layout_roots_redirects_unsafe_default_jobs_root(self):
        fake_profile = Path(r"C:\Users\Alice")
        clean_env = {
            "USERPROFILE": str(fake_profile),
            "ProgramFiles": r"C:\Program Files",
            "ProgramData": r"C:\ProgramData",
            "SystemRoot": r"C:\Windows",
        }
        expected_docs = fake_profile / "Documents" / "VWA" / "jobs"
        for unsafe_app in (
            Path(r"C:\Program Files\VWA"),
            Path(r"C:\Users\Alice\AppData\Local\Temp\Rar$DIa0\VWA"),
            Path(r"C:\ProgramData\VWA"),
        ):
            layout = resolve_layout_roots(unsafe_app, env=clean_env)
            self.assertEqual(layout.mode, "flat")
            self.assertEqual(layout.default_jobs_root, expected_docs, unsafe_app)

        # Velopack portable inside Program Files also redirects jobs out of system dirs (cross-platform).
        with tempfile.TemporaryDirectory(prefix="vwa-unsafe-vp-", ignore_cleanup_errors=True) as tmp:
            vp_root = Path(tmp).resolve()
            vp_parent = vp_root / "VWA-Portable"
            vp_app = vp_parent / "current"
            vp_app.mkdir(parents=True, exist_ok=True)
            (vp_parent / "Update.exe").write_bytes(b"stub")
            (vp_parent / ".portable").write_text("", encoding="utf-8")
            vp_layout = resolve_layout_roots(vp_app, env={**clean_env, "ProgramFiles": str(vp_root)})
            self.assertEqual(vp_layout.mode, "velopack_portable")
            self.assertEqual(vp_layout.default_jobs_root, expected_docs)

    def test_replace_verified_tree_retries_transient_windows_permission_error(self):
        from unittest.mock import patch
        from vwa.app import optional_components

        with tempfile.TemporaryDirectory(prefix="vwa-comp-swap-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp).resolve()
            stage = root / "stage"
            dest = root / "current"
            backup = root / "previous"
            stage.mkdir()
            (stage / "ok.txt").write_text("ready", encoding="utf-8")

            real_replace = Path.replace
            calls = {"count": 0}

            def flaky_replace(self_path, target):
                if self_path == stage and calls["count"] < 2:
                    calls["count"] += 1
                    err = PermissionError(13, "Access is denied")
                    err.winerror = 5
                    raise err
                return real_replace(self_path, target)

            with patch.object(Path, "replace", flaky_replace), \
                 patch.object(optional_components.time, "sleep", lambda _s: None), \
                 patch.object(optional_components.os, "name", "nt"):
                optional_components.replace_verified_tree(
                    stage, dest, backup, root, lambda d: (d / "ok.txt").is_file(),
                )
            self.assertEqual(calls["count"], 2)
            self.assertTrue((dest / "ok.txt").is_file())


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
    (root / 'feedback-tickets.json').write_text('{"tickets":[{"ticket_id":"example"}]}', encoding='utf-8')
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
            self.assertEqual(json.loads((new_dir / 'feedback-tickets.json').read_text(encoding='utf-8')),
                             {'tickets': [{'ticket_id': 'example'}]})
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


import hashlib


import shutil


SETUP = os.environ.get('VWA_SETUP_TEST_EXE')


def native(path):
    return Path('\\\\?\\' + str(path))


@unittest.skipUnless(os.name == 'nt' and SETUP, 'requires an explicit native Setup test executable')
class NativeSetupMigrationTests(unittest.TestCase):
    def setUp(self):
        parent = Path(tempfile.gettempdir()).resolve()
        root = Path(tempfile.mkdtemp(prefix='vwa-mig-', dir=parent)).resolve()
        self.assertEqual(root.parent, parent)
        self.assertTrue(root.name.startswith('vwa-mig-'))
        self.addCleanup(shutil.rmtree, native(root))
        self.old, self.new = root / 'Old VWA', root / 'New VWA'
        for target, version in ((self.old, '3.0.0'), (self.new, '4.0.0-beta.1')):
            target.mkdir()
            (target / 'VWA.exe').write_bytes(b'fixture')
            (target / 'version.json').write_text(json.dumps({'version': version}), encoding='utf8')
        (self.old / 'config.json').write_text(json.dumps({
            'last_job': str(self.old / 'jobs' / 'normal.json'),
        }), encoding='utf8')

    def migrate(self, mode='copy', source=None, target=None):
        return subprocess.run(
            [SETUP, '--headless', '--migrate', '--source', str(source if source is not None else self.old),
             '--target', str(target if target is not None else self.new), '--mode', mode, '--lang', 'en',
             '--no-launch', '--no-shortcuts'],
            capture_output=True, timeout=60,
        )

    def source_file(self, rel, data):
        file = native(self.old / rel)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return file

    def test_copy_maximum_filename_and_deep_unicode_path_then_retry(self):
        max_name = 'x' * 250 + '.vsqx'
        self.assertEqual(255, len(max_name))
        rels = [
            Path('jobs/normal.json'),
            Path('jobs') / max_name,
            Path('jobs').joinpath(*[str(i) + 'a' * 61 for i in range(4)], '\u6b4c\u8bcd.vsqx'),
        ]
        self.assertGreater(len(str(self.new / rels[-1])), 260)
        before = {}
        for idx, rel in enumerate(rels):
            data = ('project-data-' + str(idx)).encode()
            self.source_file(rel, data)
            before[rel] = hashlib.sha256(data).hexdigest()
        first = self.migrate()
        self.assertEqual(0, first.returncode, first.stderr)
        for rel, digest in before.items():
            self.assertEqual(digest, hashlib.sha256(native(self.new / rel).read_bytes()).hexdigest())
            self.assertEqual(digest, hashlib.sha256(native(self.old / rel).read_bytes()).hexdigest())
            self.assertEqual([], list(native((self.new / rel).parent).glob('.vwa-*.tmp')))
        cfg = json.loads((self.new / 'config.json').read_text(encoding='utf8'))
        self.assertEqual(cfg['last_job'], str(self.new / rels[0]))
        changed = native(self.new / rels[0])
        changed.write_bytes(b'target edit')
        second = self.migrate()
        self.assertEqual(0, second.returncode, second.stderr)
        self.assertEqual(changed.read_bytes(), b'target edit')
        self.assertTrue((self.new / 'cache/updates/migration-receipt.json').is_file())

    def test_failed_transfer_names_the_item_and_cleans_its_stage(self):
        rel = Path('jobs/blocked.txt')
        source = self.source_file(rel, b'keep source')
        blocker = self.new / rel
        blocker.mkdir(parents=True)
        result = self.migrate()
        self.assertNotEqual(0, result.returncode)
        self.assertIn(b'blocked.txt', result.stderr)
        self.assertEqual(source.read_bytes(), b'keep source')
        self.assertTrue(blocker.is_dir())
        self.assertEqual([], list(blocker.parent.glob('.vwa-*.tmp')))
        self.assertFalse((self.new / 'cache/updates/migration-receipt.json').exists())

    def test_migrate_with_explorer_copy_as_path(self):
        rel = Path('jobs/quoted-path.json')
        source = self.source_file(rel, b'copy this project')
        result = self.migrate(source=f'  "{self.old}"  ', target=f'"{self.new}"')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(source.read_bytes(), (self.new / rel).read_bytes())

    def test_invalid_path_identifies_old_or_new_selection_before_copying(self):
        invalid = 'C:\\invalid"folder'
        rel = Path('jobs/test.json')
        source = self.source_file(rel, b'keep source only')
        for side, args in (('old', {'source': invalid}), ('new', {'target': invalid})):
            with self.subTest(side=side):
                result = self.migrate(**args)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f'The {side} VWA folder path is invalid'.encode(), result.stderr)
                self.assertEqual(source.read_bytes(), b'keep source only')
                self.assertFalse((self.new / rel).exists())

    def test_same_drive_move_keeps_maximum_name(self):
        rel = Path('jobs') / ('y' * 250 + '.vsqx')
        source = self.source_file(rel, b'move fixture')
        result = self.migrate('move')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(source.exists())
        self.assertEqual(native(self.new / rel).read_bytes(), b'move fixture')


sys.path.insert(0,str(APP))
from vwa.app import vwa_config as state


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='startup-state-',dir=APP/'work', ignore_cleanup_errors=True)
        self.root=Path(self.temp.name)
        (self.root/'config.json').write_text(json.dumps({'python':'keep.exe','theme':'dark','other':{'x':1}}),encoding='utf-8')
    def tearDown(self):self.temp.cleanup()
    def test_saved_theme_is_available_before_settings_open(self):
        self.assertEqual(state.load_appearance(self.root)['theme'], 'dark')
        state.save_config_changes({'theme': 'light'}, self.root)
        self.assertEqual(state.load_appearance(self.root)['theme'], 'light')

    def test_first_open_skip_and_completed_persist(self):
        self.assertTrue(state.tour_due(state.load_preferences(self.root)))
        state.finish_tour(self.root,'closed')
        self.assertTrue(state.tour_due(state.load_preferences(self.root)))
        state.finish_tour(self.root,'skipped')
        self.assertFalse(state.tour_due(state.load_preferences(self.root)))
        state.finish_tour(self.root,'completed')
        config=json.loads((self.root/'config.json').read_text())
        self.assertEqual(config['other'],{'x':1})
        self.assertEqual(config['python'],'keep.exe')
        self.assertEqual(config['startup_experience']['tour_outcome'],'completed')
        self.assertFalse(state.tour_due({'tour_version':state.TOUR_VERSION+1}))
    def test_delay_expiry_and_new_version(self):
        state.defer_reminder(self.root,'v1.2.0',86400,now=100)
        value=state.load_preferences(self.root)
        self.assertFalse(state.reminder_due('1.2.0',value,now=101))
        self.assertTrue(state.reminder_due('1.2.0',value,now=86500))
        self.assertTrue(state.reminder_due('1.3.0',value,now=101))
    def test_next_start_and_ignore_release(self):
        state.defer_reminder(self.root,'1.2.0',0,now=100)
        self.assertTrue(state.reminder_due('1.2.0',state.load_preferences(self.root),now=101))
        state.defer_reminder(self.root,'1.2.0',-1,now=100)
        self.assertFalse(state.reminder_due('1.2.0',state.load_preferences(self.root),now=10**12))
        self.assertTrue(state.reminder_due('1.2.1',state.load_preferences(self.root),now=101))
    def test_reset_preserves_other_preferences(self):
        state.finish_tour(self.root,'skipped');state.defer_reminder(self.root,'1.2.0',-1)
        state.reset_reminder(self.root)
        value=state.load_preferences(self.root)
        self.assertFalse(state.tour_due(value))
        self.assertTrue(state.reminder_due('1.2.0',value))
    def test_malformed_metadata_and_input(self):
        self.assertTrue(state.reminder_due('1.2.0',{'update_reminder':{'version':'1.2.0','until':'bad'}}))
        self.assertTrue(state.reminder_due('1.2.0',{'update_reminder':{'version':'1.2.0','until':float('inf')}}))
        raw=(self.root/'config.json').read_bytes()
        for bad in (True,-2,1.5,10**10):
            with self.assertRaises(ValueError):state.defer_reminder(self.root,'1.2.0',bad)
        with self.assertRaises(ValueError):state.defer_reminder(self.root,'../../bad',0)
        self.assertEqual((self.root/'config.json').read_bytes(),raw)
        (self.root/'config.json').write_text('[]',encoding='utf-8')
        self.assertEqual(state.load_preferences(self.root),{})
        with self.assertRaises(ValueError):state.finish_tour(self.root,'completed')
        self.assertEqual((self.root/'config.json').read_text(),'[]')


if __name__ == '__main__':
    unittest.main()
