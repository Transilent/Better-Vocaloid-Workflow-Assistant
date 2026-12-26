"""Stage 1 path-layer decoupling and non-destructive legacy migration tests."""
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

            receipt = migrate_legacy_data(legacy, data_root)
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


if __name__ == "__main__":
    unittest.main()
