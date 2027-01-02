"""Release gate and catalog regression tests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import release_gate, release_orchestrator as orchestrator, verify_qml_bindings
from vwa.app import component_catalog, component_operations
from vwa.preparation import download_sources


class ReleaseNotesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(patch.object(orchestrator, "ROOT", self.root))
        self.changelog = self.root / "CHANGELOG.md"
        self.notes = self.root / "RELEASE_NOTES.md"

    def test_stage2_metadata_and_draft_membership(self):
        import io

        names = orchestrator.compute_stage_plan(
            version='4.3.1', mode='native', channel='stable', base_version='4.3.0')['stage2_metadata']
        revisions = dict.fromkeys(names, 'a' * 40)
        for name in names:
            (self.root / name).write_bytes(name.encode())

        def read(req, timeout):
            self.assertIn('/resolve/' + 'a' * 40 + '/', req.full_url)
            return io.BytesIO(req.full_url.split('/')[-1].encode())

        verify = orchestrator._verify_metadata
        with patch.object(orchestrator.urllib.request, 'urlopen', read):
            self.assertEqual(verify(self.root, '4.3.1', names, revisions), 'a' * 40)
            for name in names:
                with self.assertRaises(RuntimeError):
                    verify(self.root, '4.3.1', names, {k: v for k, v in revisions.items() if k != name})
                with self.assertRaises(RuntimeError):
                    verify(self.root, '4.3.1', names, {**revisions, name: 'b' * 40})
            (self.root / names[-1]).write_bytes(b'tampered')
            with self.assertRaises(RuntimeError):
                verify(self.root, '4.3.1', names, revisions)
        manifest = {'assets': [{'name': 'a', 'bytes': 1}]}
        for name, size in [('b', 1), ('a', 2)]:
            with self.assertRaises(RuntimeError):
                orchestrator._verify_draft(manifest, {'assets': [{'name': name, 'size': size}]})

    def test_resume_identity_and_preserved_channels(self):
        import io

        state = orchestrator.load_state(self.root)
        identity = ['native', '4.3.1', 'stable', 'a' * 40]
        orchestrator._bind_state(state, *identity)
        orchestrator.save_state(self.root, state)
        for i, other in enumerate(['cutover', '4.3.2', 'beta', 'b' * 40]):
            changed = identity.copy()
            changed[i] = other
            with self.assertRaises(RuntimeError):
                orchestrator._bind_state(orchestrator.load_state(self.root), *changed)
        path = self.root / 'channels.json'
        path.write_bytes(b'{"schema":1,"channels":{"stable":{"version":"4.3.1"}}}')
        live = io.BytesIO(b'{"schema":1,"channels":{"stable":{"version":"4.3.0"},"beta":{"version":"4.4.0-beta.1"}}}')
        with patch.object(orchestrator.urllib.request, 'urlopen', return_value=live):
            orchestrator._merge_live_channels(path, 'stable')
        channels = json.loads(path.read_bytes())['channels']
        self.assertEqual(channels['stable']['version'], '4.3.1')
        self.assertEqual(channels['beta']['version'], '4.4.0-beta.1')

    def test_exact_version_section_preserves_nested_markdown(self):
        for heading in ("[4.2.3]", "[v4.2.3]", "4.2.3", "v4.2.3"):
            with self.subTest(heading=heading):
                self.changelog.write_text(
                    "## [Unreleased]\nDraft\n## 4.2.30\nOther\n## 4.2.3-beta\nPreview\n"
                    f"## {heading} — 2026-12-27\n\n### Fixes\n\n- Café\n\n## 4.2.2\nOlder\n",
                    encoding="utf-8-sig",
                )
                self.assertEqual(orchestrator._changelog_section(self.changelog, "4.2.3"), "### Fixes\n\n- Café")

    def test_missing_changelog_or_unreleased_only(self):
        self.assertEqual(orchestrator._changelog_section(self.changelog, "4.2.3"), "")
        self.changelog.write_text("## [Unreleased]\nDraft\n", encoding="utf-8")
        orchestrator._release_notes_file(self.root, "4.2.3", "", None, {})
        self.assertEqual(self.notes.read_text(encoding="utf-8"), "## VWA v4.2.3\n")

    def test_inline_notes_and_manual_files_take_precedence(self):
        self.changelog.write_text("## 4.2.3\nChanges\n", encoding="utf-8")
        data = {"rev_payload": "main", "stage1_payloads": ["setup.exe"]}
        orchestrator._release_notes_file(self.root, "4.2.3", "Summary", None, data)
        self.assertEqual(self.notes.read_text(encoding="utf-8"), "## VWA v4.2.3\n\nSummary\n")
        self.notes.write_bytes(b"Manual")
        orchestrator._release_notes_file(self.root, "4.2.3", "", None, {})
        self.assertEqual(self.notes.read_bytes(), b"Manual")
        with self.assertRaises(FileNotFoundError):
            orchestrator._release_notes_file(self.root, "4.2.3", "", self.root / "missing.md", {})

    def test_resumed_publish_uses_only_pinned_payloads_or_explicit_file(self):
        self.changelog.write_text("## 4.2.3\nChanges\n", encoding="utf-8")
        payloads = ["VWA-Setup-4.2.3-x64.exe", "VWA-Program-Update.zip"]
        assets = [{"name": name, "bytes": 12, "size": 12} for name in [*payloads, "release-assets.json"]]
        orchestrator._write_json(self.root / "UPLOAD_MANIFEST.json", {"assets": assets})
        data = {"commit_sha": "c" * 40, "rev_payload": "a" * 40, "rev_meta": "b" * 40, "stage1_payloads": payloads}
        custom = self.root / "custom.md"
        custom.write_bytes(b"Custom")
        for extra, expected in [([], self.notes), (["--notes-file", str(custom)], custom)]:
            orchestrator.save_state(self.root, {"completed_stages": list(orchestrator.STAGES[:5]), "data": data,
                                               "version": "4.2.3", "channel": "stable", "mode": "full",
                                               "commit_sha": data["commit_sha"]})
            with patch.object(orchestrator, "_run") as run:
                run.side_effect = lambda cmd, **kw: subprocess.CompletedProcess(
                    cmd, 0, data["commit_sha"] if "rev-parse" in cmd else json.dumps({"assets": assets}))
                orchestrator.main(["--mode", "full", "--version", "4.2.3", "--maint-root", str(self.root),
                                   "--release-dir", str(self.root), "--through", "gh_publish", *extra])
                command = run.call_args_list[1].args[0]
                self.assertEqual(command[command.index("--notes-file") + 1], str(expected))
        text = self.notes.read_text(encoding="utf-8")
        self.assertIn("Changes", text)
        for name in payloads:
            self.assertIn(f"https://www.modelscope.cn/datasets/{orchestrator.MS_REPO}/resolve/{'a' * 40}/v4.2.3/{name}", text)
        self.assertNotIn("release-assets.json", text)
        self.assertEqual(custom.read_bytes(), b"Custom")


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

        # 2. Isolated copy sync_version_metadata updates all eight version targets (incl. 4-file Winget manifest)
        with tempfile.TemporaryDirectory(prefix="vwa-stage3-sync-", ignore_cleanup_errors=True) as tmp:
            fake = Path(tmp).resolve()
            for rel in (
                *release_gate.WINGET_FILES,
                "server.json",
                "packaging/vwa-mcp/pyproject.toml",
                "src/vwa/mcp/server.py",
                "packaging/version.json",
                "packaging/migration-rules.json",
                "packaging/MigrationRules.cs",
                "pyproject.toml",
            ):
                (fake / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, fake / rel)
            winget_installer = fake / release_gate.WINGET_INSTALLER
            digest = winget_installer.read_text(encoding="utf-8").split("InstallerSha256: ")[1].splitlines()[0]
            res = release_gate.sync_version_metadata("4.0.0-beta.9", root=fake)
            self.assertEqual(res["version"], "4.0.0-beta.9")
            self.assertEqual(res["channel"], "beta")
            self.assertEqual(len(res["updated"]), 8)
            for rel in release_gate.WINGET_FILES:
                self.assertIn("PackageVersion: 4.0.0-beta.9", (fake / rel).read_text(encoding="utf-8"))
            installer_text = winget_installer.read_text(encoding="utf-8")
            self.assertNotIn("DisplayVersion:", installer_text)
            self.assertIn("/v4.0.0-beta.9/VWA-Setup-4.0.0-beta.9-x64.exe", installer_text)
            self.assertIn("InstallerSha256: " + digest, installer_text)
            for rel in (release_gate.WINGET_LOCALE_EN, release_gate.WINGET_LOCALE_ZH):
                self.assertIn("/releases/tag/v4.0.0-beta.9", (fake / rel).read_text(encoding="utf-8"))
            self.assertIn('version = "4.0.0b9"', (fake / "pyproject.toml").read_text(encoding="utf-8"))
            vs = release_gate.check_version_sync(fake)
            self.assertTrue(vs["ok"], vs)
            registry = fake / "server.json"
            registry.write_text(json.dumps({**json.loads(registry.read_text()), "version": "0.0.0"}))
            self.assertIn("vwa-mcp version mismatch", str(release_gate.check_version_sync(fake)["errors"]))
            winget_installer.write_text(
                installer_text.replace("    Publisher: Transilent", "    Publisher: Transilent\n    DisplayVersion: 4.0.0-beta.9"),
                encoding="utf-8",
            )
            self.assertIn("DisplayVersion", str(release_gate.check_version_sync(fake)["errors"]))

    def test_release_preflight_and_channel_sync(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        args = ["--mode", "full", "--version", "4.5.0", "--maint-root", str(root),
                "--release-dir", str(root), "--skip-ci-check"]
        run = self.enterContext(patch.object(orchestrator, "_run"))
        run.return_value.stdout = "a" * 40
        with patch.object(release_gate, "run_preflight", return_value={"ok": True}):
            orchestrator.main([*args, "--through", "preflight"])
        self.assertIn("verify_packaging_safety.py", [Path(c.args[0][-1]).name for c in run.call_args_list])
        channels = root / "channels.json"
        orchestrator._write_json(channels, {"channels": {"stable": {"version": "4.5.0"}}})
        plan = orchestrator.compute_stage_plan(version="4.5.0", mode="full", channel="stable", base_version=None)
        for name in plan["stage2_metadata"]:
            (root / "assets" / name).write_text("{}")
        orchestrator.save_state(root, {"mode": "full", "version": "4.5.0", "channel": "stable",
                                       "commit_sha": "a" * 40, "completed_stages": list(orchestrator.STAGES[:4]), "data": {}})
        with patch.object(orchestrator.urllib.request, "urlopen") as request:
            request.return_value.__enter__.return_value.read.return_value = b'{"Data":{"Files":[]}}'
            with self.assertRaisesRegex(RuntimeError, "rev_meta"):
                orchestrator.main([*args, "--through", "ms_stage2"])
        self.assertNotIn("ms_stage2", orchestrator.load_state(root)["completed_stages"])
        for rev in (None, "short", "x" * 40):
            with self.assertRaisesRegex(RuntimeError, "rev_meta"):
                orchestrator._require_pin(root, "stable", "4.5.0", rev)
        orchestrator.save_state(root, {"mode": "full", "version": "4.5.0", "channel": "stable",
                                       "commit_sha": "a" * 40, "completed_stages": list(orchestrator.STAGES[:6]),
                                       "data": {"rev_meta": "a" * 40}})
        run.reset_mock()
        with patch.object(orchestrator, "_sync_ms_channels"), patch.object(orchestrator, "_merge_live_channels"):
            orchestrator.main([*args, "--through", "sync_channels"])
        self.assertEqual(run.call_count, 2)
        command = run.call_args.args[0]
        self.assertEqual(command[1:4], ["release", "upload", "channels"])
        self.assertIn("--clobber", command)
        self.assertIn("a" * 40, channels.read_text())

    def test_hotfix_inventory_and_winget_finalization(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        base = root / "base"
        (base / "assets").mkdir(parents=True)
        inventory = {"entries": [{"file": "src/old.py"}]}
        summary = base / "program-update.json"
        orchestrator._write_json(summary, inventory)
        self.assertEqual(orchestrator._previous_inventory(base, root), summary)
        orchestrator._write_json(summary, {"removed_count": 0})
        with zipfile.ZipFile(base / "assets/VWA-Program-Update.zip", "w") as archive:
            archive.writestr("update-inventory.json", json.dumps(inventory))
        self.assertEqual(orchestrator._load_json(orchestrator._previous_inventory(base, root)), inventory)
        for rel in release_gate.WINGET_FILES:
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, dest)
        winget_installer = root / release_gate.WINGET_INSTALLER
        orchestrator._write_json(root / "packaging/version.json", {"version": "4.5.0", "qt_version": "6.99"})
        simulation = json.loads(orchestrator._simulation_version(root, "4.4.0", "stable"))
        self.assertEqual(simulation["qt_version"], "6.99")
        manifest = {"tag": "v4.5.0", "assets": [{"name": "VWA-Setup-4.5.0-x64.exe", "sha256": "ab" * 32}]}
        orchestrator._write_json(root / "UPLOAD_MANIFEST.json", manifest)
        orchestrator.save_state(root, {"mode": "full", "version": "4.5.0", "channel": "stable",
                                       "commit_sha": "a" * 40, "completed_stages": list(orchestrator.STAGES[:-1]), "data": {}})
        with patch.object(orchestrator, "ROOT", root), patch.object(orchestrator, "_run") as run:
            run.return_value.stdout = "a" * 40
            orchestrator.main(["--mode", "full", "--version", "4.5.0", "--maint-root", str(root),
                               "--release-dir", str(root), "--update-winget"])
        self.assertIn("InstallerSha256: " + "AB" * 32, winget_installer.read_text(encoding="utf-8"))
        for rel in release_gate.WINGET_FILES:
            self.assertIn("PackageVersion: 4.5.0", (root / rel).read_text(encoding="utf-8"))
        manifest["assets"][0]["sha256"] = "invalid"
        orchestrator._write_json(root / "UPLOAD_MANIFEST.json", manifest)
        with patch.object(orchestrator, "ROOT", root), self.assertRaises(ValueError):
            orchestrator._finalize_winget(root, "4.5.0")

    def test_release_gate_verify_artifacts_and_live_http_mirror_check(self):
        if os.name != "nt":
            self.skipTest("Windows .NET 4.8 RSA signing required")
        from vwa.app import release_signing
        with tempfile.TemporaryDirectory(prefix="vwa-stage3-rel-", ignore_cleanup_errors=True) as tmp:
            rel_dir = Path(tmp).resolve()
            priv_xml = rel_dir / "ephemeral.private.xml"
            keys_file = rel_dir / "keys.json"
            pub = release_signing.generate_keypair_with_dotnet(priv_xml, key_id="test-k1")
            keys_file.write_text(json.dumps({"schema": 1, "keys": [pub]}), encoding="utf-8")

            setup_bytes = b"MZ_SETUP_V2_" * 100
            delta_bytes = b"PK_DELTA_V2_" * 100
            setup_path = rel_dir / "VWA-Setup-4.3.1-x64.exe"
            delta_path = rel_dir / "VWA-Delta-4.3.0-to-4.3.1.zip"
            setup_path.write_bytes(setup_bytes)
            delta_path.write_bytes(delta_bytes)
            catalog_doc = {
                "version": "4.3.1",
                "channel": "stable",
                "full_package_required": True,
                "v2": {
                    "schema": 2,
                    "product": "Transilent.VWA",
                    "platform": "windows-x64",
                    "layout_schema": 2,
                    "setup": {"name": setup_path.name, "bytes": len(setup_bytes), "sha256": hashlib.sha256(setup_bytes).hexdigest()},
                    "deltas": [{
                        "name": delta_path.name,
                        "bytes": len(delta_bytes),
                        "sha256": hashlib.sha256(delta_bytes).hexdigest(),
                        "base_manifest_sha256": "a" * 64,
                    }],
                },
            }
            cat_path = rel_dir / "release-assets.json"
            cat_path.write_text(json.dumps(catalog_doc, indent=2) + "\n", encoding="utf-8")
            release_signing.sign_file_with_dotnet(cat_path, priv_xml, key_id="test-k1")

            # Reject unpinned ModelScope branch URL
            bad = release_gate.verify_release_artifacts(
                rel_dir,
                channel="stable",
                expect_delta=True,
                mirror_base="https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/master/v4.3.1",
                keys_path=keys_file,
            )
            self.assertFalse(bad["ok"])
            self.assertTrue(any("40-char commit SHA" in e for e in bad["errors"]))

            ok_local = release_gate.verify_release_artifacts(
                rel_dir, channel="stable", expect_delta=True, keys_path=keys_file,
            )
            self.assertTrue(ok_local["ok"], ok_local)
            self.assertTrue(ok_local["has_setup"] and ok_local["has_delta"])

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


import ctypes

import os


import time
import tomllib


APP = Path(__file__).resolve().parents[1]


from tools import extract_i18n
from vwa.app.process_control import Win32JobObject, _JOBOBJECT_EXTENDED_LIMIT_INFORMATION


def _pid_alive(pid: int) -> bool:
    if os.name != "nt":
        return False
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    code = ctypes.c_ulong()
    try:
        if not kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
            return False
        return code.value == 259
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


class Tier1InfraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert os.environ.get("BVWA_TESTING") == "1"

    def test_windows_job_tree(self):
        # 1. Pure-ctypes Win32JobObject kills parent + grandchild with zero pywin32 dependency
        if os.name == "nt":
            expected_size = 144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 112
            assert ctypes.sizeof(_JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == expected_size, (
                ctypes.sizeof(_JOBOBJECT_EXTENDED_LIMIT_INFORMATION),
                expected_size,
            )
            with patch.dict(sys.modules, {"win32job": None}):
                with tempfile.TemporaryDirectory(dir=APP / "work", prefix="job-obj-", ignore_cleanup_errors=True) as tmp:
                    root = Path(tmp)
                    child_pid_file = root / "grandchild.pid"
                    launcher = root / "spawn_tree.py"
                    launcher.write_text(
                        "import subprocess, sys, time\n"
                        "from pathlib import Path\n"
                        "child = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(120)'], "
                        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                        "Path(sys.argv[1]).write_text(str(child.pid), encoding='utf-8')\n"
                        "time.sleep(120)\n",
                        encoding="utf-8",
                    )
                    with Win32JobObject(kill_on_close=True) as job_obj:
                        assert job_obj.active, "Win32JobObject must initialize via ctypes without pywin32"
                        proc = subprocess.Popen(
                            [sys.executable, "-B", str(launcher), str(child_pid_file)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                        assert job_obj.assign(proc), "AssignProcessToJobObject failed"
                        assert job_obj.assigned
                        for _ in range(200):
                            if child_pid_file.is_file() and child_pid_file.read_text(encoding="utf-8").strip():
                                break
                            time.sleep(0.02)
                        assert child_pid_file.is_file(), "Grandchild PID never written"
                        grandchild_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
                        assert _pid_alive(grandchild_pid), "Grandchild should be alive before job termination"
                        assert job_obj.terminate(1), "TerminateJobObject failed"
                        proc.wait(timeout=10)
                    for _ in range(100):
                        if not _pid_alive(grandchild_pid):
                            break
                        time.sleep(0.02)
                    assert not _pid_alive(grandchild_pid), "Grandchild survived Win32JobObject termination"

    def test_project_metadata(self):
        # 2. pyproject.toml & .editorconfig
        pyproject_path = APP / "pyproject.toml"
        assert pyproject_path.is_file(), "pyproject.toml missing"
        pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        assert pyproject["project"]["name"] == "vwa"
        assert ">=3.12" in pyproject["project"]["requires-python"]
        assert "ruff" in pyproject["tool"]
        assert "pyright" in pyproject["tool"]
        assert "pytest" in pyproject["tool"]

        editorconfig_path = APP / ".editorconfig"
        assert editorconfig_path.is_file(), ".editorconfig missing"
        ec_text = editorconfig_path.read_text(encoding="utf-8")
        assert "root = true" in ec_text
        assert "[*.{ps1,bat,cmd}]" in ec_text and "end_of_line = crlf" in ec_text

    def test_ci_guardrails(self):
        # 3. GitHub Actions L0 CI workflow (delegated to single-source-of-truth guard)
        from runner_contract import assert_ci_workflow_guardrails
        assert_ci_workflow_guardrails(APP)

    def test_native_build(self):
        # 4. Native CMakeLists.txt & CMakePresets.json
        cmake_path = APP / "src/native/CMakeLists.txt"
        presets_path = APP / "CMakePresets.json"
        assert cmake_path.is_file(), "src/native/CMakeLists.txt missing"
        assert presets_path.is_file(), "CMakePresets.json missing"
        cmake_text = cmake_path.read_text(encoding="utf-8")
        for target_name in (
            "vwa_native_output",
            "vwa_chorus_pitch",
            "vwa_native_output_test",
            "6B376C7FBB1352BA1E0E432AB66069B335EA9405E45CB6C30B97EF0F3C9C3E0E",
            "FetchContent_Declare",
            "add_test(",
        ):
            assert target_name in cmake_text, f"CMakeLists.txt missing: {target_name}"
        assert "D:\\mingw64" not in cmake_text and "D:/mingw64" not in cmake_text, (
            "CMakeLists.txt must not hardcode machine-specific compiler paths"
        )
        presets = json.loads(presets_path.read_text(encoding="utf-8"))
        assert presets.get("version") == 6
        assert any(p.get("name") == "windows-mingw-release" for p in presets.get("configurePresets", []))

    def test_catalog_integrity(self):
        # 5. i18n extractor & full catalog integrity
        report = extract_i18n.audit_i18n(APP)
        assert not report["catalog_errors"], f"i18n catalog errors: {report['catalog_errors']}"
        assert report["extracted_python_files"] >= 10
        qml_strings, _ = extract_i18n.extract_qml_strings(APP / 'src')
        assert report["extracted_qml_files"] >= 13
        assert {'src/quick_ui/ProjectConvertReceiptCard.qml', 'src/quick_ui/RoformerOnnxBar.qml',
                'src/quick_ui/ShortcutSheetDialog.qml'} <= qml_strings.keys()
        assert report["missing_counts"]["en"] == 0, f"Missing EN keys: {report['missing_by_file']['en']}"
        assert report["missing_counts"]["ja"] == 0, f"Missing JA keys: {report['missing_by_file']['ja']}"

        print("PASS: Tier 1 OSS infrastructure (ctypes Win32JobObject, pyproject/CI, CMake, 100% i18n audit)")


import zipfile


from vwa.app import crash_dump
from vwa.app import operation_diagnostics
from vwa.state import task_index
from vwa.app import vwa_config


class Tier2InfraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert os.environ.get("BVWA_TESTING") == "1"

    def test_config_index_and_crash_recovery(self):
        with tempfile.TemporaryDirectory(dir=APP / "work", prefix="tier2-m2-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)

            # --- 1. vwa_config migration + self-healing + unknown field retention ---
            legacy_cfg = {
                "theme": "neon-broken",
                "download_workers": 999,
                "mdx_overlap": 1.5,
                "check_for_updates": "yes",
                "custom_user_flag": "keep-me-on-downgrade",
            }
            (root / "config.json").write_text(json.dumps(legacy_cfg, indent=2), encoding="utf-8")
            clean, warnings = vwa_config.load_validated_config(root, persist_migration=True)
            assert clean["schema_version"] == vwa_config.CONFIG_SCHEMA_VERSION
            assert clean["theme"] == "dark"
            assert clean["download_workers"] == vwa_config.CONFIG_DEFAULTS["download_workers"]
            assert clean["mdx_overlap"] == 0.5
            assert clean["check_for_updates"] is True
            assert clean["network_proxy_mode"] == "system"
            assert clean["custom_user_flag"] == "keep-me-on-downgrade", "Unknown user key lost during migration"
            assert len(warnings) >= 4
            assert (root / "config.json.v1.bak").is_file(), "v1 backup must be written before persisting migration"
            persisted = json.loads((root / "config.json").read_text(encoding="utf-8"))
            assert persisted["schema_version"] == 4 and persisted["custom_user_flag"] == "keep-me-on-downgrade"

            # Corrupt JSON config heals cleanly instead of crashing startup
            corrupt_root = root / "corrupt-cfg"
            corrupt_root.mkdir()
            (corrupt_root / "config.json").write_text("{not valid json", encoding="utf-8")
            healed, heal_warnings = vwa_config.load_validated_config(corrupt_root, persist_migration=False)
            assert healed["schema_version"] == 4 and healed["theme"] == "dark"
            assert any("config_parse_error" in w for w in heal_warnings)

            snap = vwa_config.unified_config_snapshot(root)
            assert snap["config"]["schema_version"] == 4
            assert "python" not in snap["config"], "Local executable paths must not leak into snapshot"

            # Release default config template must match dark-first invariant (ui.default_dark_theme_for_releases)
            example_cfg = json.loads((ROOT / "packaging/config.example.json").read_text(encoding="utf-8"))
            assert example_cfg.get("general", {}).get("theme") == "dark", (
                "packaging/config.example.json must default general.theme to 'dark'"
            )
            orch_src = (ROOT / "tools/release_orchestrator.py").read_text(encoding="utf-8")
            assert "build_windows_launcher.build(" in orch_src, (
                "release_orchestrator build stage must rebuild VWA.exe before packing update archives"
            )

            # --- 2. task_index SQLite3 sync + corruption self-heal ---
            sample_entries = {
                str(root / "jobs/song-a"): {
                    "stamps": {"request.json": [100, 1000], "status.json": [50, 2000]},
                    "row": {
                        "title": "Song A",
                        "request": {"language": "zh"},
                        "status": {"state": "done"},
                        "created": "2026-11-27",
                        "modified": 1700000100.0,
                    },
                },
                str(root / "jobs/song-b"): {
                    "stamps": {"request.json": [120, 1100], "status.json": [60, 2100]},
                    "row": {
                        "title": "Song B",
                        "request": {"language": "ja"},
                        "status": {"state": "ready"},
                        "created": "2026-11-27",
                        "modified": 1700000200.0,
                    },
                },
            }
            assert task_index.sync_entries(root, sample_entries) is True
            loaded, healthy = task_index.load_cached_entries(root)
            assert healthy is True
            assert set(loaded) == {task_index.path_key(path) for path in sample_entries}
            assert loaded[task_index.path_key(root / "jobs/song-b")]["row"]["title"] == "Song B"

            # Prune deleted task on next sync
            del sample_entries[str(root / "jobs/song-a")]
            assert task_index.sync_entries(root, sample_entries) is True
            loaded2, healthy2 = task_index.load_cached_entries(root)
            assert healthy2 is True and list(loaded2) == [task_index.path_key(root / "jobs/song-b")]

            # Corrupt database auto-purges and recovers cleanly
            db_file = task_index.index_path(root)
            db_file.write_bytes(b"CORRUPT-SQLITE-HEADER-BYTES-1234567890")
            loaded3, healthy3 = task_index.load_cached_entries(root)
            assert healthy3 is False and loaded3 == {}
            assert not db_file.exists(), "Corrupt SQLite index must be unlinked for transparent rebuild"
            assert task_index.sync_entries(root, sample_entries) is True
            loaded4, healthy4 = task_index.load_cached_entries(root)
            assert healthy4 is True and len(loaded4) == 1

            # --- 3. crash_dump: faulthandler + MiniDumpNormal + diagnostic bundle inclusion ---
            dump_dir = root / crash_dump.DUMP_DIR_REL
            dump_dir.mkdir(parents=True, exist_ok=True)
            for idx in range(5):
                p = dump_dir / f"vwa-crash-20261127-00000{idx}.dmp"
                p.write_bytes(b"MDMP" + bytes([idx]) * 32)
                os.utime(p, (1700000000 + idx, 1700000000 + idx))
            removed = crash_dump.prune_old_dumps(dump_dir, keep=3)
            assert removed == 2
            assert len(list(dump_dir.glob("vwa-crash-*.dmp"))) == 3

            if os.name == "nt":
                real_dmp = dump_dir / "vwa-crash-live-check.dmp"
                assert crash_dump.write_minidump(real_dmp) is True
                header = real_dmp.read_bytes()[:4]
                assert header == b"MDMP", f"Expected valid Windows MiniDump header 'MDMP', got {header!r}"

            tb_file = root / crash_dump.TRACEBACK_FILE_REL
            tb_file.parent.mkdir(parents=True, exist_ok=True)
            tb_file.write_text(f"Fatal Python error at {root}\\src\\launch.py\n", encoding="utf-8")

            bundle_zip = root / "diag-m2.zip"
            receipt = operation_diagnostics.export_diagnostic_bundle(bundle_zip, "summary ok", root=root)
            assert "config-snapshot.json" in receipt["files"]
            assert "crash-traceback.txt" in receipt["files"]
            assert "crash-dumps.json" in receipt["files"]
            with zipfile.ZipFile(bundle_zip, "r") as zf:
                tb_redacted = zf.read("crash-traceback.txt").decode("utf-8")
                assert "<VWA_ROOT>" in tb_redacted and str(root) not in tb_redacted
                cfg_json = json.loads(zf.read("config-snapshot.json").decode("utf-8"))
                assert cfg_json["config"]["schema_version"] == 4
                dumps_json = json.loads(zf.read("crash-dumps.json").decode("utf-8"))
                assert len(dumps_json["dumps"]) >= 1

    def test_incremental_updates_and_views(self):
        # --- 4. M3: list_diff incremental engine, pure ViewModels, & QML split size verification ---
        from vwa.chorus import chorus_viewmodel
        from vwa.app import list_diff
        from vwa.tuning import style_catalog
        from vwa.tuning import tuning_viewmodel

        # Incremental update only (no reset)
        old_rows = [{"id": "a", "v": 1}, {"id": "b", "v": 2}, {"id": "c", "v": 3}]
        new_rows = [{"id": "a", "v": 1}, {"id": "b", "v": 20}, {"id": "c", "v": 3}]
        ops = list_diff.compute_list_diff(old_rows, new_rows, lambda r: r["id"])
        assert ops == [list_diff.DiffOp("update", 1, 1)], ops

        # Remove + insert without reordering emits targeted remove + insert
        ops2 = list_diff.compute_list_diff(
            [{"id": "a", "v": 1}, {"id": "b", "v": 2}, {"id": "c", "v": 3}],
            [{"id": "a", "v": 1}, {"id": "c", "v": 3}, {"id": "d", "v": 4}],
            lambda r: r["id"],
        )
        assert [o.kind for o in ops2] == ["remove", "insert"], ops2

        # Reordering falls back cleanly to reset
        ops3 = list_diff.compute_list_diff(
            [{"id": "a"}, {"id": "b"}],
            [{"id": "b"}, {"id": "a"}],
            lambda r: r["id"],
        )
        assert ops3 == [list_diff.DiffOp("reset", 0, 1)], ops3

        # Pure-Python ViewModel helpers (zero Qt)
        assert chorus_viewmodel.resolve_timing_ref_mode("midi", has_score=False) == "lead"
        assert chorus_viewmodel.resolve_timing_ref_mode("midi", has_score=True) == "midi"
        assert chorus_viewmodel.resolve_timing_ref_mode("", has_score=True) == "midi"
        styles = tuning_viewmodel.build_style_catalog_rows(style_catalog, lambda s: s)
        assert len(styles) == len(style_catalog.VISIBLE_STYLES) and all("id" in r and "color" in r for r in styles)

        # QML size bounds are centralized in test_architecture_guards.py; keep quick smoke verification here.
        assert (APP / "src/quick_ui/SettingsPage.qml").is_file()
        assert (APP / "src/quick_ui/TuningPage.qml").is_file()

    def test_worker_cancellation_and_timeout(self):
        # --- 5. M4: Unified WorkerRunner, SBOM/SHA256SUMS, Inno Setup/winget & pytest conftest ---
        import threading
        from vwa.app import worker_runner

        events = []
        res = worker_runner.run_worker_process(
            [sys.executable, "-B", "-c", 'import json; print(json.dumps({"step": 1, "ok": True}), flush=True)'],
            on_json_event=events.append,
            timeout=15.0,
        )
        assert res.returncode == 0
        assert events == [{"step": 1, "ok": True}], events

        # Cooperative cancellation via WorkerRunner
        stop_flag = threading.Event()
        threading.Timer(0.15, stop_flag.set).start()
        try:
            worker_runner.run_worker_process(
                [sys.executable, "-B", "-c", "import time; time.sleep(30)"],
                cancel=stop_flag.is_set,
                timeout=15.0,
            )
            raise AssertionError("WorkerRunner did not honor cancellation")
        except InterruptedError:
            pass

        # Timeout hard-kill via WorkerRunner
        try:
            worker_runner.run_worker_process(
                [sys.executable, "-B", "-c", "import time; time.sleep(30)"],
                timeout=0.25,
            )
            raise AssertionError("WorkerRunner did not enforce timeout")
        except TimeoutError:
            pass

    def test_sbom_and_release_files(self):
        from tools import generate_sbom
        # CycloneDX 1.5 SBOM + SHA256SUMS.txt generation
        with tempfile.TemporaryDirectory(dir=APP / "work", prefix="tier2-m4-sbom-", ignore_cleanup_errors=True) as sbom_tmp:
            rel_dir = Path(sbom_tmp)
            (rel_dir / "VWA-Windows-x64.zip").write_bytes(b"fake-portable-archive-payload")
            out_paths = generate_sbom.write_release_supply_chain(APP, rel_dir)
            sbom_doc = json.loads(Path(out_paths["sbom"]).read_text(encoding="utf-8"))
            assert sbom_doc["bomFormat"] == "CycloneDX" and sbom_doc["specVersion"] == "1.5"
            comp_names = {c["name"] for c in sbom_doc["components"]}
            assert {"miniaudio", "signalsmith-stretch", "signalsmith-linear", "ffmpeg-alimiter"} <= comp_names
            sums_text = Path(out_paths["sha256sums"]).read_text(encoding="ascii")
            assert "VWA-Windows-x64.zip" in sums_text and "sbom.cdx.json" in sums_text

        # Native launcher, release signing public keys, 4-file winget manifest, signing docs & pytest conftest presence
        assert (APP / "tools/windows/Launcher.cs").is_file()
        assert (APP / "packaging/release-signing-keys.json").is_file()
        for rel in release_gate.WINGET_FILES:
            assert (APP / rel).is_file(), f"Missing {rel}"
        assert (APP / "docs/RELEASE_SIGNING.md").is_file()
        assert (APP / "tests/conftest.py").is_file()

        print("PASS: Tier 2 M2+M3+M4 (vwa_config, SQLite task_index, MiniDump, list_diff, ViewModels, QML split, WorkerRunner, SBOM/OSS release)")


import types


for _entry in (str(APP), str(APP / 'src')):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)


class WaveAGABlockersTests(unittest.TestCase):
    def test_v2m_runtime_pitch_only_skips_qwen_dll_and_exports_env(self):
        from vwa.app import v2m_runtime

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / 'v2m'
            root.mkdir()
            with patch.object(v2m_runtime, 'load_config', return_value={'ffmpeg': str(root / 'ffmpeg.exe')}), \
                 patch.object(v2m_runtime, 'DATA_ROOT', Path(tmp)), \
                 patch.object(v2m_runtime, 'ROOT', Path(tmp)):
                ctx = v2m_runtime.configure_stage_context(root, pitch_only=True)
                self.assertTrue(ctx.pitch_only)
                self.assertIsNone(ctx.qwen_bin_dir)
                self.assertEqual(os.environ.get('VOCALFLOW_V2M_PITCH_ONLY'), '1')
                os.environ.pop('VOCALFLOW_V2M_ROOT', None)
                os.environ.pop('VOCALFLOW_V2M_PITCH_ONLY', None)

    def test_feature_components_tracks_and_installs_qwen_runtime_files(self):
        from vwa.app import feature_components as features

        rev = 'b' * 40
        weight_payload = b'qwen-weight-fixture'
        dll_payload = b'llama-dll-fixture'
        weight_rel = 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml/w.onnx'
        dll_rel = 'dependencies/vocal2midi/inference/qwen3asr_dml/bin/llama.dll'

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            archive_src = root / 'qwen-rt.zip'
            with zipfile.ZipFile(archive_src, 'w') as zf:
                zf.writestr('VWA/' + dll_rel, dll_payload)
            archive_bytes = archive_src.read_bytes()
            archive_sha = hashlib.sha256(archive_bytes).hexdigest()

            rt_entry = {
                'file': dll_rel,
                'bytes': len(dll_payload),
                'sha256': hashlib.sha256(dll_payload).hexdigest(),
            }
            w_entry = {
                'file': weight_rel,
                'bytes': len(weight_payload),
                'sha256': hashlib.sha256(weight_payload).hexdigest(),
                'url': f'https://huggingface.co/fixture/Qwen3/resolve/{rev}/w.onnx',
            }
            rt_inv_sha = hashlib.sha256(
                json.dumps([rt_entry], sort_keys=True, separators=(',', ':')).encode('utf-8')
            ).hexdigest()
            manifest_doc = {
                'format': 1,
                'features': {
                    'chinese': {
                        'name': 'Qwen3 fixture',
                        'files': [w_entry],
                        'bytes': len(weight_payload),
                        'revision': rev,
                        'runtime_files': [rt_entry],
                        'runtime_bytes': len(dll_payload),
                    },
                },
                'core_repair_packs': {
                    'qwen_runtime': {
                        'inventory_sha256': rt_inv_sha,
                        'asset': {
                            'name': 'VWA-Repair-qwen_runtime.zip',
                            'bytes': len(archive_bytes),
                            'sha256': archive_sha,
                            'url': f'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev}/qwen_runtime.zip',
                        },
                    },
                },
            }
            (root / 'components').mkdir(parents=True)
            (root / 'components/runtime-features.json').write_text(json.dumps(manifest_doc), encoding='utf-8')
            # Place weight file ONLY (simulate Core user who downloaded 4.71 GB weights without DLLs)
            w_target = root / weight_rel
            w_target.parent.mkdir(parents=True)
            w_target.write_bytes(weight_payload)

            dep_entries = [
                {'file': weight_rel, 'bytes': len(weight_payload), 'sha256': w_entry['sha256']},
                {'file': dll_rel, 'bytes': len(dll_payload), 'sha256': rt_entry['sha256']},
            ]

            def fake_download(item, folder, progress, check=None, source='auto'):
                dst = Path(folder) / item['name']
                dst.write_bytes(archive_bytes)
                return dst

            with patch.object(features, 'ROOT', root), \
                 patch.object(features, 'effective_data_root', return_value=root), \
                 patch.object(features, 'effective_components_root', return_value=root), \
                 patch.object(features, 'dependency_manifest', return_value={'entries': dep_entries}), \
                 patch('vwa.app.optional_components.download', side_effect=fake_download):
                before = features.status('chinese')
                self.assertFalse(before['ready'])
                self.assertFalse(before['runtime_ready'])
                self.assertEqual(before['runtime_missing'], [dll_rel])

                res = features.install('chinese', lambda *a: None, source='auto')
                self.assertTrue(res['ready'])
                after = features.status('chinese')
                self.assertTrue(after['ready'])
                self.assertTrue(after['runtime_ready'])
                self.assertEqual((root / dll_rel).read_bytes(), dll_payload)

    def test_runtime_devices_webgpu_auto_falls_back_to_cpu(self):
        from vwa.app import runtime_devices

        created = []

        class FakeSessionOptions:
            pass

        class FakeSession:
            def __init__(self, path, sess_options=None, providers=None):
                created.append((path, sess_options, list(providers or ())))
                self._providers = list(providers or ())

            def get_providers(self):
                return self._providers

        fake_ort = types.SimpleNamespace(
            SessionOptions=FakeSessionOptions,
            InferenceSession=FakeSession,
        )

        fake_mod = types.SimpleNamespace(
            select_preferred_gpu_adapter=types.SimpleNamespace(
                __call__=lambda: types.SimpleNamespace(name='NVIDIA RTX 4060'),
                cache_clear=lambda: None,
            ),
            _enumerate_dxgi_adapters=lambda: [types.SimpleNamespace(name='NVIDIA RTX 4060', is_software=False)],
            create_onnx_session=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('Dawn init failed')),
        )
        # Callable object with cache_clear
        class _AdapterFn:
            def __call__(self):
                return types.SimpleNamespace(name='NVIDIA RTX 4060')
            def cache_clear(self):
                pass
        fake_mod.select_preferred_gpu_adapter = _AdapterFn()

        opts_built = []
        def factory():
            o = FakeSessionOptions()
            opts_built.append(o)
            return o

        with patch.object(runtime_devices, 'device_module', return_value=fake_mod), \
             patch.dict(sys.modules, {'onnxruntime': fake_ort}):
            provider, sess = runtime_devices.create_session(
                'model.onnx', factory(), {}, 'webgpu',
                label='Test', allow_cpu_fallback=True, options_factory=factory,
            )
            self.assertEqual(provider, 'cpu')
            self.assertEqual(sess.get_providers(), ['CPUExecutionProvider'])
            # Must have built a fresh SessionOptions for the CPU fallback
            self.assertEqual(len(opts_built), 2)
            self.assertIs(created[-1][1], opts_built[-1])

            # Explicit webgpu (allow_cpu_fallback=False) still raises
            with self.assertRaises(RuntimeError):
                runtime_devices.create_session(
                    'model.onnx', factory(), {}, 'webgpu',
                    label='Test', allow_cpu_fallback=False, options_factory=factory,
                )

    def test_split_root_does_not_shadow_vocal2midi_code_dir(self):
        from vwa.app import common

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app_root = Path(tmp) / 'app'
            comp_root = Path(tmp) / 'comp'
            (app_root / 'dependencies/vocal2midi2/application').mkdir(parents=True)
            (comp_root / 'dependencies/vocal2midi2/models/tifa-1.0-onnx').mkdir(parents=True)

            def fake_resolve(rel):
                cand = comp_root / rel
                return cand if cand.exists() else (app_root / rel)

            with patch.object(common, 'ROOT', app_root), \
                 patch.object(common, 'resolve_component_path', side_effect=fake_resolve):
                tools = common.resolve_tools({'vocal2midi': 'dependencies/vocal2midi2'})
                self.assertEqual(Path(tools['vocal2midi']).resolve(), (app_root / 'dependencies/vocal2midi2').resolve())

    def test_diagnostic_redaction_strips_forward_slash_users_drives_and_secrets(self):
        from vwa.app.operation_diagnostics import redact_diagnostic_text

        sample = (
            'warn file:///C:/Users/Alice/Desktop/song.wav\n'
            'path C:/Users/Alice/AppData/Local/VWA\n'
            'song D:\\PrivateSongs\\secret_track.wav\n'
            'proxy http://alice:supersecret@proxy.example.com:8080\n'
            'Cookie: SESSDATA=abc123456; bili_jct=def789012\n'
            'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig12345\n'
            'token=ghp_1234567890abcdef123456\n'
            'sys C:\\Windows\\System32\\ntdll.dll\n'
        )
        redacted = redact_diagnostic_text(sample)
        self.assertNotIn('Alice', redacted)
        self.assertNotIn('PrivateSongs', redacted)
        self.assertNotIn('supersecret', redacted)
        self.assertNotIn('abc123456', redacted)
        self.assertNotIn('def789012', redacted)
        self.assertNotIn('sig12345', redacted)
        self.assertNotIn('ghp_1234567890abcdef123456', redacted)
        self.assertIn('C:\\Windows\\System32\\ntdll.dll', redacted)

    def test_ipc_name_normalizes_extended_prefix_and_fallback_probe_persists(self):
        from vwa.ui import quick_app

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            normal = Path(tmp)
            extended = Path('\\\\?\\' + str(normal.resolve())) if os.name == 'nt' else normal
            self.assertEqual(quick_app._ipc_server_name(normal), quick_app._ipc_server_name(extended))

            # Fallback confirmation persists across launches (no alternating crash loop)
            quick_app._mark_graphics_probe_ok(normal, auto_fallback=True)
            with patch.dict(os.environ, {'VWA_TESTING': '0'}):
                use_sw, auto_fb = quick_app._begin_graphics_probe(
                    normal, requested_software=False, check_mode=False,
                    appearance={'render_backend': 'auto'},
                )
                self.assertTrue(use_sw)
                self.assertTrue(auto_fb)
                # Explicit d3d11 clears fallback_confirmed
                use_sw2, auto_fb2 = quick_app._begin_graphics_probe(
                    normal, requested_software=False, check_mode=False,
                    appearance={'render_backend': 'd3d11'},
                )
                self.assertFalse(use_sw2)
                self.assertFalse(auto_fb2)

    def test_build_update_catalog_omits_portable_variants_while_stamping_standalone_metadata(self):
        from tools import build_update_catalog as cat

        rev = 'c' * 40
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp)
            manifest = folder / 'manifest.json'
            manifest.write_text('{"entries":[]}', encoding='utf-8')
            rt_sha = cat.digest(manifest)
            core_zip = folder / 'VWA-Windows-x64-Core.zip'
            core_zip.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
            core_meta = {
                'version': '4.0.0',
                'variant': 'core',
                'archive': {
                    'name': core_zip.name,
                    'bytes': core_zip.stat().st_size,
                    'sha256': cat.digest(core_zip),
                },
                'parts': [],
                'layout_root': 'VWA',
                'runtime_sha256': rt_sha,
            }
            (folder / 'portable-metadata-core.json').write_text(json.dumps(core_meta), encoding='utf-8')
            built = cat.build(
                folder, '4.0.0',
                portable_variants=None,
                target_manifest=manifest,
                channel='stable',
                full_package_required=True,
                full_package_notice='Use VWA-Setup-4.0.0-x64.exe',
            )
            self.assertNotIn('portable_variants', built)
            self.assertNotIn('portable_downloads', built)
            self.assertTrue(built['full_package_required'])
            mirrors = [{
                'id': 'modelscope',
                'base_url': f'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev}/v4.0.0',
                'priority': 10,
                'region': 'cn',
            }]
            stamped = cat.stamp_mirrors(
                folder, '4.0.0', mirrors,
                channel='stable',
                target_manifest=manifest,
            )
            self.assertNotIn('portable_variants', stamped)
            self.assertNotIn('portable_downloads', stamped)
            stamped_core = json.loads((folder / 'portable-metadata-core.json').read_text(encoding='utf-8'))
            self.assertEqual(stamped_core['mirror_bases'][0]['id'], 'modelscope')


if __name__ == '__main__':
    unittest.main()
