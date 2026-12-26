"""Wave 3A-1 & 3A-3 verification: Velopack SSRF/immutable hardening, first-run migration, bytecode prewarm, and Pydantic v2 runtime bridge."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_velopack
from vwa.app import data_migration, runtime_deps


class Wave3AVelopackSecurityAndToolingTest(unittest.TestCase):
    def test_modelscope_update_source_has_ssrf_and_immutable_guards(self):
        src = (ROOT / "packaging/velopack-launcher/ModelScopeMirrorUpdateSource.cs").read_text(encoding="utf-8")
        self.assertIn("AllowAutoRedirect = false", src)
        self.assertIn("ValidateRedirectTarget", src)
        self.assertIn("IsBlockedIpAddress", src)
        self.assertIn("IsImmutableModelScopeUrl", src)
        self.assertIn("VWA_MODELSCOPE_VELOPACK_COMMIT", src)
        self.assertIn("MaxRedirects = 8", src)

    def test_program_supports_require_immutable_modelscope_flag(self):
        src = (ROOT / "packaging/velopack-launcher/Program.cs").read_text(encoding="utf-8")
        self.assertIn("--require-immutable-modelscope", src)
        self.assertIn("requireImmutableModelScopeAssets", src)

    def test_online_installer_has_bytecode_prewarm(self):
        src = (ROOT / "packaging/online-installer/DownloadEngine.cs").read_text(encoding="utf-8")
        self.assertIn("PrewarmBytecodeBestEffort", src)
        self.assertIn("PYTHONPYCACHEPREFIX", src)
        self.assertIn("compileall.compile_dir", src)

    def test_build_velopack_has_no_hardcoded_poc_path_and_builds_immutable_feed(self):
        src = (ROOT / "tools/build_velopack.py").read_text(encoding="utf-8")
        self.assertNotIn("velopack-poc-20261206", src)
        commit = "a" * 40
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            feed = Path(tmp) / "releases.beta.json"
            feed.write_text(
                json.dumps({
                    "Assets": [
                        {
                            "FileName": "VWA-4.0.0-beta.5-full.nupkg",
                            "SHA256": "deadbeef",
                            "Size": 12345,
                            "Type": "Full",
                            "Version": "4.0.0-beta.5",
                        }
                    ]
                }),
                encoding="utf-8",
            )
            meta = build_velopack.build_immutable_feed_metadata(
                feed,
                commit_sha=commit,
                channel="beta",
            )
            self.assertEqual(meta["modelscope_commit"], commit)
            self.assertEqual(meta["channel"], "beta")
            self.assertIn(f"/resolve/{commit}/velopack/beta", meta["feed_bases"][0])
            self.assertEqual(len(meta["assets"]), 1)
            with self.assertRaises(ValueError):
                build_velopack.build_immutable_feed_metadata(
                    feed,
                    commit_sha="master",
                    channel="beta",
                )


class Wave3AFirstRunMigrationTest(unittest.TestCase):
    def test_auto_migrate_skips_flat_and_testing_modes(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            flat_root = Path(tmp) / "flat"
            flat_root.mkdir()
            with mock.patch.dict(os.environ, {"VWA_TESTING": "0"}):
                res_flat = data_migration.auto_migrate_on_first_run(flat_root, flat_root)
                self.assertIsNone(res_flat)

            app_root = Path(tmp) / "install" / "current"
            data_root = Path(tmp) / "data"
            app_root.mkdir(parents=True)
            data_root.mkdir(parents=True)
            with mock.patch.dict(os.environ, {"VWA_TESTING": "1"}):
                res_test = data_migration.auto_migrate_on_first_run(
                    app_root, data_root, layout_mode="velopack_portable",
                )
                self.assertIsNone(res_test)

    def test_auto_migrate_runs_once_in_velopack_mode_with_schema_v2_receipt(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            legacy = root / "old-vwa"
            (legacy / "cache").mkdir(parents=True)
            (legacy / "user-presets").mkdir(parents=True)
            (legacy / "config.json").write_text(
                json.dumps({"language": "ja", "ui_theme": "dark"}),
                encoding="utf-8",
            )
            (legacy / "cache/workspace.json").write_text(
                json.dumps({"recent_song": "demo"}),
                encoding="utf-8",
            )
            (legacy / "user-presets/custom.json").write_text(
                json.dumps({"name": "custom"}),
                encoding="utf-8",
            )

            install_root = root / "vwa-velopack"
            app_root = install_root / "current"
            app_root.mkdir(parents=True)
            (install_root / "Update.exe").write_bytes(b"stub")
            (install_root / ".portable").write_text("", encoding="utf-8")
            data_root = install_root / "data"

            with mock.patch.dict(os.environ, {"VWA_TESTING": "0"}):
                first = data_migration.auto_migrate_on_first_run(
                    app_root, data_root, candidates=[legacy],
                )
                self.assertIsNotNone(first)
                self.assertFalse(first["skipped"])
                self.assertEqual(first["schema_version"], 2)
                self.assertTrue(first["install_id"])
                self.assertTrue((data_root / "config.json").is_file())
                self.assertTrue((data_root / "cache/workspace.json").is_file())
                self.assertTrue((data_root / "user-presets/custom.json").is_file())
                self.assertEqual(
                    json.loads((legacy / "config.json").read_text(encoding="utf-8"))["language"],
                    "ja",
                )

                # Second launch must be idempotent (already migrated)
                second = data_migration.auto_migrate_on_first_run(
                    app_root, data_root, candidates=[legacy],
                )
                self.assertIsNone(second)


class Wave3ARuntimeDepsBridgeTest(unittest.TestCase):
    def test_runtime_dependency_report_and_pydantic_v2(self):
        report = runtime_deps.runtime_dependency_report(root=ROOT)
        self.assertTrue(report["xml"]["stdlib_etree_available"])
        self.assertIsInstance(report["native_mixdown_core_available"], bool)
        if report["pydantic_v2_available"]:
            pyd = runtime_deps.import_pydantic(root=ROOT)
            self.assertTrue(pyd.__version__.startswith("2."))

            class SampleModel(pyd.BaseModel):
                schema_version: int = 2
                label: str

            obj = SampleModel(label="wave3a")
            self.assertEqual(json.loads(obj.model_dump_json())["label"], "wave3a")


if __name__ == "__main__":
    unittest.main()
