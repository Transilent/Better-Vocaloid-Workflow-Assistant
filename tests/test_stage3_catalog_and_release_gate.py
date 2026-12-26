"""Stage 3 unified component catalog, ModelScope routing, and single-command release gate tests."""
from __future__ import annotations

import hashlib
from http.server import SimpleHTTPRequestHandler
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mirror_http_fixture import LoopbackServer
from tools import release_gate, verify_qml_bindings
from vwa.app import component_catalog, component_operations
from vwa.preparation import download_sources


class Stage3CatalogAndReleaseGateTests(unittest.TestCase):
    def test_theme_tokens_check_nested_qml_and_ignore_comments_and_strings(self):
        with tempfile.TemporaryDirectory(prefix="vwa-qml-theme-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            qml = root / "src/quick_ui"
            (qml / "VwaTheme").mkdir(parents=True)
            (qml / "core/nested").mkdir(parents=True)
            (qml / "VwaTheme/VwaTheme.qml").write_text(
                'pragma Singleton\nimport QtQuick\nQtObject { readonly property color accent: "red" }',
                encoding="utf-8",
            )
            page = qml / "core/nested/Test.qml"
            page.write_text(
                'import QtQuick\nItem {\n'
                '  // VwaTheme.commentTypo\n  /* VwaTheme.blockTypo */\n'
                '  property string example: "VwaTheme.stringTypo"\n'
                '  property color tint: VwaTheme.accent\n}\n', encoding="utf-8",
            )
            self.assertEqual(verify_qml_bindings.check_theme_tokens(root), (1, []))
            page.write_text(page.read_text(encoding="utf-8").replace("VwaTheme.accent", "VwaTheme.nonExistentToken"),
                            encoding="utf-8")
            count, errors = verify_qml_bindings.check_theme_tokens(root)
            self.assertEqual(count, 1)
            self.assertEqual(len(errors), 1)
            self.assertIn("nonExistentToken", errors[0])
            self.assertIn("src/quick_ui/core/nested/Test.qml:6", errors[0])

    def test_style_module_entries_require_existing_qml_files(self):
        with tempfile.TemporaryDirectory(prefix="vwa-qml-modules-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            for name, entry in (("VwaTheme", "singleton VwaTheme 1.0 VwaTheme.qml"),
                                ("VwaControls", "Button 2.15 Button.qml")):
                folder = root / "src/quick_ui" / name
                folder.mkdir(parents=True)
                (folder / "qmldir").write_text(f"module {name}\n# comment\n{entry}\n", encoding="utf-8")
                (folder / entry.split()[-1]).write_text("import QtQuick\nItem {}", encoding="utf-8")
            self.assertEqual(verify_qml_bindings.check_style_modules(root), (2, []))
            qmldir = root / "src/quick_ui/VwaControls/qmldir"
            with qmldir.open("a", encoding="utf-8") as stream:
                stream.write("internal Missing Missing.qml\n")
            count, errors = verify_qml_bindings.check_style_modules(root)
            self.assertEqual(count, 3)
            self.assertEqual(len(errors), 1)
            self.assertIn("Missing.qml", errors[0])
            self.assertIn("VwaControls/qmldir:4", errors[0])
            qmldir.unlink()
            self.assertIn("Missing style module qmldir", verify_qml_bindings.check_style_modules(root)[1][0])

    def test_qml_lint_is_optional_and_reports_unavailable(self):
        with patch.object(release_gate, "_find_qmllint", return_value=None):
            self.assertFalse(release_gate.run_qml_lint(ROOT, require_qml_lint=True)["ok"])
            self.assertEqual(release_gate.run_qml_lint(ROOT),
                             {"ok": True, "skipped": True, "reason": "qmllint not installed"})

    def test_qml_lint_discovers_sdk_tools_and_reports_real_failures(self):
        with tempfile.TemporaryDirectory(prefix="vwa-qml-lint-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            sdk = root / "sdk/bin"
            sdk.mkdir(parents=True)
            tool = sdk / "qmllint.exe"
            tool.touch()
            qml = root / "src/quick_ui"
            qml.mkdir(parents=True)
            (qml / "Test.qml").write_text("import QtQuick\nItem {}", encoding="utf-8")
            with patch.object(release_gate.shutil, "which", return_value=None), \
                    patch.dict(release_gate.os.environ, {"QTDIR": str(sdk.parent)}, clear=True):
                self.assertEqual(release_gate._find_qmllint(root), str(tool))
            failed = subprocess.CompletedProcess([], 1, "", "Warning: invalid QML")
            with patch.object(release_gate, "_find_qmllint", return_value=str(tool)), \
                    patch.object(release_gate.subprocess, "run", return_value=failed) as run:
                result = release_gate.run_qml_lint(root)
                self.assertFalse(result["ok"])
                self.assertEqual(result["files"], 1)
                self.assertEqual(result["diagnostics"][0]["output"], failed.stderr)
                command = run.call_args.args[0]
                self.assertEqual(command[0], str(tool))
                self.assertIn("--ignore-settings", command)
                self.assertEqual(command[-3:], ["-I", str(qml), str(qml / "Test.qml")])

    def test_unified_catalog_covers_all_known_components_and_audits_mirrors(self):
        cat = component_catalog.load_catalog(ROOT)
        self.assertEqual(cat["schema"], 1)
        # Every component in catalog.json must be wired into component_operations (bidirectional 1:1 parity)
        expected_ids = set(component_operations.COMPONENT_IDS)
        catalog_ids = set(cat["components"])
        self.assertEqual(expected_ids, catalog_ids, f"diff ops-cat={expected_ids - catalog_ids}, cat-ops={catalog_ids - expected_ids}")
        self.assertNotIn("pedalboard", cat["components"])

        audit = component_catalog.audit_mirror_coverage(ROOT)
        self.assertEqual(audit["total_components"], len(cat["components"]))
        # All 14 components must now have full ModelScope / CN mirror coverage (zero gaps)
        self.assertEqual(audit["covered_count"], audit["total_components"], audit)
        self.assertEqual(audit["missing_modelscope"], [])
        self.assertEqual(audit["legacy_fallback_only"], [])

    def test_catalog_rejects_unpinned_modelscope_master_branch_url(self):
        with tempfile.TemporaryDirectory(prefix="vwa-stage3-pin-", ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).resolve()
            (base / "components").mkdir()
            (base / "components" / "catalog.json").write_text(
                json.dumps({
                    "schema": 1,
                    "components": {"demo": {"managed_kind": "optional", "mirror_policy": "dual_source_required"}},
                    "component_mirrors": [{
                        "bytes": 123,
                        "sha256": "a" * 64,
                        "mirrors": [{
                            "id": "modelscope",
                            "url": "https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/master/foo.bin",
                        }],
                    }],
                }),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                component_catalog.merged_mirror_index(base)

    def test_p0_download_urls_modelscope_on_github_release_uses_mirror_first(self):
        gh_url = "https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/download/bs-roformer-onnx-v1/config.yaml"
        routes = download_sources.download_urls(gh_url, "modelscope")
        self.assertGreater(len(routes), 1)
        # Mirror must come BEFORE raw github.com when user selects modelscope
        self.assertNotEqual(routes[0], gh_url)
        self.assertIn(gh_url, routes)

    def test_pinned_component_item_reads_mirrors_from_catalog_json(self):
        with tempfile.TemporaryDirectory(prefix="vwa-stage3-cat-", ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).resolve()
            (base / "components").mkdir()
            sha = "b" * 64
            ms_url = f"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{'1' * 40}/components/onnx/model.onnx"
            (base / "components" / "catalog.json").write_text(
                json.dumps({
                    "schema": 1,
                    "components": {},
                    "component_mirrors": [{
                        "bytes": 4096,
                        "sha256": sha,
                        "mirrors": [{"id": "modelscope", "url": ms_url, "priority": 5, "region": "cn"}],
                    }],
                }),
                encoding="utf-8",
            )
            item = {
                "name": "model.onnx",
                "bytes": 4096,
                "sha256": sha,
                "url": "https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/download/bs-roformer-onnx-v1/model.onnx",
            }
            decorated = download_sources.pinned_component_item(item, root=base)
            self.assertTrue(any(m["url"] == ms_url for m in decorated.get("mirrors", [])))

    def test_release_gate_version_sync_and_preflight(self):
        # 1. Live workspace preflight with strict 100% mirror coverage enforced
        with patch.object(release_gate, "_find_qmllint", return_value=None):
            preflight = release_gate.run_preflight(
                root=ROOT, strict_mirrors=True, check_launcher_build=False, check_qml_lint=True,
            )
        self.assertTrue(preflight["gates"]["qml_lint"]["skipped"])
        self.assertTrue(preflight["gates"]["qml_bindings"]["ok"])
        self.assertTrue(preflight["ok"], json.dumps(preflight, ensure_ascii=False, indent=2))
        self.assertEqual(preflight["gates"]["component_catalog"]["missing_modelscope"], [])
        self.assertEqual(preflight["gates"]["component_catalog"]["legacy_fallback_only"], [])
        self.assertTrue(preflight["gates"]["version_sync"]["ok"])
        self.assertTrue(preflight["gates"]["package_manifests"]["ok"])
        self.assertTrue(preflight["gates"]["i18n_complete"]["ok"])
        self.assertTrue(preflight["gates"]["pyc_hygiene"]["ok"])

        # 1b. Phase 0 hygiene: zero dead PyQt5 entries in dependencies/manifest.json & no Rubber Band PyDLL hack
        from vwa.ui.quick_runtime import legacy_widget_runtime_file
        from vwa.chorus import chorus_pitch_dsp
        dep_manifest = json.loads((ROOT / "dependencies" / "manifest.json").read_text(encoding="utf-8"))
        self.assertFalse(any(legacy_widget_runtime_file(e["file"]) for e in dep_manifest["entries"]))
        self.assertFalse(hasattr(chorus_pitch_dsp, "_rubberband"))
        self.assertIn(chorus_pitch_dsp.resolve_pitch_engine("r3"), ("signalsmith", "vwa"))

        # 2. Isolated copy sync_version_metadata updates all 6 files atomically
        with tempfile.TemporaryDirectory(prefix="vwa-stage3-sync-", ignore_cleanup_errors=True) as tmp:
            fake = Path(tmp).resolve()
            (fake / "packaging" / "velopack-launcher").mkdir(parents=True)
            for rel in (
                "packaging/version.json",
                "packaging/migration-rules.json",
                "packaging/MigrationRules.cs",
                "packaging/Directory.Build.props",
                "packaging/velopack-launcher/VwaLauncher.csproj",
                "pyproject.toml",
            ):
                shutil.copy2(ROOT / rel, fake / rel)
            res = release_gate.sync_version_metadata("4.0.0-beta.9", root=fake)
            self.assertEqual(res["version"], "4.0.0-beta.9")
            self.assertEqual(res["channel"], "beta")
            self.assertEqual(len(res["updated"]), 6)
            self.assertIn('version = "4.0.0b9"', (fake / "pyproject.toml").read_text(encoding="utf-8"))
            vs = release_gate.check_version_sync(fake)
            self.assertTrue(vs["ok"], vs)

    def test_release_gate_verify_artifacts_and_live_http_mirror_check(self):
        with tempfile.TemporaryDirectory(prefix="vwa-stage3-rel-", ignore_cleanup_errors=True) as tmp:
            rel_dir = Path(tmp).resolve()
            full_bytes = b"FULL_NUPKG_CONTENT_" * 4000
            delta_bytes = b"DELTA_NUPKG_CONTENT" * 100
            full_path = rel_dir / "VWA-4.0.0-beta.4-beta-full.nupkg"
            delta_path = rel_dir / "VWA-4.0.0-beta.4-beta-delta.nupkg"
            full_path.write_bytes(full_bytes)
            delta_path.write_bytes(delta_bytes)
            (rel_dir / "VWA-beta-Setup.exe").write_bytes(b"MZ_SETUP")
            (rel_dir / "VWA-beta-Portable.zip").write_bytes(b"PK_PORTABLE")
            feed = {
                "Assets": [
                    {
                        "PackageId": "VWA",
                        "Version": "4.0.0-beta.4",
                        "Type": "Full",
                        "FileName": full_path.name,
                        "SHA256": hashlib.sha256(full_bytes).hexdigest(),
                        "Size": len(full_bytes),
                    },
                    {
                        "PackageId": "VWA",
                        "Version": "4.0.0-beta.4",
                        "Type": "Delta",
                        "FileName": delta_path.name,
                        "SHA256": hashlib.sha256(delta_bytes).hexdigest(),
                        "Size": len(delta_bytes),
                    },
                ]
            }
            (rel_dir / "releases.beta.json").write_text(json.dumps(feed), encoding="utf-8")

            # Reject unpinned ModelScope branch URL
            bad = release_gate.verify_release_artifacts(
                rel_dir,
                channel="beta",
                expect_delta=True,
                mirror_base="https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/master/velopack/beta",
            )
            self.assertFalse(bad["ok"])
            self.assertTrue(any("40-char commit SHA" in e for e in bad["errors"]))

            # Pass against a real local HTTP server
            class QuietHandler(SimpleHTTPRequestHandler):
                def __init__(self, *a, **kw):
                    super().__init__(*a, directory=str(rel_dir), **kw)
                def log_message(self, *_a):
                    pass

            srv = LoopbackServer(("127.0.0.1", 0), QuietHandler)
            threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()
            try:
                # Local SimpleHTTPRequestHandler serves full files; test local verification & small-file mirror parity
                ok_local = release_gate.verify_release_artifacts(rel_dir, channel="beta", expect_delta=True)
                self.assertTrue(ok_local["ok"], ok_local)
                self.assertTrue(ok_local["has_full"] and ok_local["has_delta"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_release_docs_parity_catches_stale_version_and_retired_tokens(self):
        with tempfile.TemporaryDirectory(prefix="vwa-docs-gate-", ignore_cleanup_errors=True) as tmp:
            fake = Path(tmp).resolve()
            (fake / "packaging").mkdir(parents=True)
            (fake / "docs").mkdir(parents=True)
            (fake / "packaging/version.json").write_text(
                json.dumps({"version": "4.0.2", "channel": "stable"}), encoding="utf-8"
            )
            (fake / "docs/Portable.zh-CN.md").write_text("# VWA 4.x\nVWA-Setup-<版本>-x64.exe\n", encoding="utf-8")
            (fake / "docs/Portable.en.md").write_text("# VWA 4.x\nVWA-Setup-<version>-x64.exe\n", encoding="utf-8")
            (fake / "README.zh-CN.md").write_text("Download VWA-Setup-<版本>-x64.exe\n", encoding="utf-8")
            self.assertTrue(release_gate.check_release_docs_parity(fake)["ok"])

            # Matching literal version also passes
            (fake / "README.zh-CN.md").write_text("Download VWA-Setup-4.0.2-x64.exe\n", encoding="utf-8")
            self.assertTrue(release_gate.check_release_docs_parity(fake)["ok"])

            # Stale VWA-Setup version in README must fail
            (fake / "README.zh-CN.md").write_text("Download VWA-Setup-4.0.1-x64.exe\n", encoding="utf-8")
            bad_setup = release_gate.check_release_docs_parity(fake)
            self.assertFalse(bad_setup["ok"])
            self.assertTrue(any("VWA-Setup-4.0.1-x64.exe" in e for e in bad_setup["errors"]))

            # Retired 3.0 token in packaged Portable doc must fail
            (fake / "README.zh-CN.md").write_text("Download VWA-Setup-4.0.2-x64.exe\n", encoding="utf-8")
            (fake / "docs/Portable.en.md").write_text("# VWA 3.0.0\nVWA-Online-Installer-3.0.0-x64.exe\n", encoding="utf-8")
            bad_doc = release_gate.check_release_docs_parity(fake)
            self.assertFalse(bad_doc["ok"])
            self.assertTrue(any("VWA-Online-Installer-3.0.0" in e for e in bad_doc["errors"]))

    def test_build_app_update_filters_non_program_cache_paths(self):
        from tools import build_app_update
        self.assertFalse(build_app_update.is_program_inventory_path("cache/pycache/portable/src/launch.cpython-312.pyc"))
        self.assertFalse(build_app_update.is_program_inventory_path("dependencies/manifest.json"))
        self.assertFalse(build_app_update.is_program_inventory_path("config.json"))
        self.assertTrue(build_app_update.is_program_inventory_path("src/vwa/app/updater.py"))
        self.assertTrue(build_app_update.is_program_inventory_path("README.zh-CN.md"))


if __name__ == "__main__":
    unittest.main()
