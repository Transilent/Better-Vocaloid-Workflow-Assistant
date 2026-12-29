"""Updater velopack and hotfix regression tests."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vwa.app import operation_diagnostics, updater, velopack_bridge
from vwa.state.workspace_settings import SettingsState


class Stage2VelopackAndUpdaterRegressionTests(unittest.TestCase):
    def test_p0_beta_fresh_install_defaults_to_beta_channel_and_respects_override(self):
        with tempfile.TemporaryDirectory(prefix="vwa-stage2-ch-", ignore_cleanup_errors=True) as tmp:
            data_dir = Path(tmp).resolve()
            with patch("vwa.state.workspace_settings.DATA_ROOT", data_dir), \
                 patch.object(updater, "current_channel", return_value="beta"):
                # Fresh install with no config.json -> beta channel
                state = SettingsState([("自动", "auto")])
                self.assertEqual(state.values["update_channel"], "beta")

                # Explicit user override in config.json -> respected
                (data_dir / "config.json").write_text(
                    json.dumps({"updates": {"channel": "stable"}}),
                    encoding="utf-8",
                )
                state2 = SettingsState([("自动", "auto")])
                self.assertEqual(state2.values["update_channel"], "stable")

    def test_p1_min_inplace_version_compares_full_prerelease_semver(self):
        with tempfile.TemporaryDirectory(prefix="vwa-stage2-min-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp).resolve()
            (root / "version.json").write_text(
                json.dumps({
                    "version": "4.0.0-beta.3",
                    "channel": "beta",
                    "desktop_frontend": "quick",
                    "qt_version": "6.10.3",
                }),
                encoding="utf-8",
            )
            (root / "dependencies").mkdir()
            (root / "dependencies" / "manifest.json").write_text("{}", encoding="utf-8")
            manifest_sha = updater.file_hash(root / "dependencies" / "manifest.json")
            inventory = {
                "version": "4.0.0-beta.5",
                "min_inplace_version": "4.0.0-beta.4",
                "program_update": {
                    "name": "VWA-Program-Update.zip",
                    "bytes": 1024,
                    "sha256": "a" * 64,
                    "desktop_frontend": "quick",
                    "qt_version": "6.10.3",
                    "runtime_sha256": manifest_sha,
                },
            }
            # 4.0.0-beta.3 < 4.0.0-beta.4 MUST be rejected (not truncated to [:3])
            self.assertIsNone(updater.compatible_update(inventory, root=root))

            # 4.0.0-beta.4 >= 4.0.0-beta.4 MUST be accepted (invalidate _VERSION_CACHE to avoid
            # Windows 15.6ms same-mtime + same-size StatCache hit on immediate in-place overwrite).
            from vwa.app import vwa_io
            (root / "version.json").write_text(
                json.dumps({
                    "version": "4.0.0-beta.4",
                    "channel": "beta",
                    "desktop_frontend": "quick",
                    "qt_version": "6.10.3",
                }),
                encoding="utf-8",
            )
            vwa_io._VERSION_CACHE.invalidate((root / "version.json").resolve())
            self.assertIsNotNone(updater.compatible_update(inventory, root=root))

    def test_p1_public_file_regex_covers_onnx_uvr_and_velopack_assets(self):
        valid_names = (
            "bs_roformer_karaoke_frazer_becruily.fp16.onnx",
            "bs_roformer_karaoke_frazer_becruily.fp16_10s.onnx",
            "UVR-MDX-NET-Inst_HQ_3.onnx",
            "UVR_MDXNET_KARA_2.onnx",
            "VWA-4.0.0-beta.4-full.nupkg",
            "VWA-4.0.0-beta.5-delta.nupkg",
            "VWA-win-Setup.exe",
            "VWA-win-Portable.zip",
            "releases.stable.json",
            "releases.beta.json",
        )
        for name in valid_names:
            self.assertIsNotNone(
                operation_diagnostics._PUBLIC_FILE.fullmatch(name),
                f"Expected _PUBLIC_FILE to accept {name!r}",
            )

    def test_p0_quick_support_reader_lambda_accepts_mirror_bases(self):
        # Wave 0: GUI check_release must route auto+stable to ModelScope channels.json first
        # even when a wrapped/custom reader or timeout/check kwargs are supplied.
        seen_urls = []
        channels_payload = json.dumps({
            "schema": 1,
            "channels": {
                "stable": {
                    "version": "9.9.9",
                    "channel": "stable",
                    "notes": "mirror-first",
                    "mirror_bases": [{
                        "id": "modelscope",
                        "base_url": "https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/" + ("a" * 40) + "/v9.9.9",
                        "priority": 5,
                        "region": "cn",
                    }],
                }
            },
        })
        assets_payload = json.dumps({"version": "9.9.9", "channel": "stable", "full_package_required": True})

        def wrapped_reader(url, route, **kwargs):
            seen_urls.append((url, route, bool(kwargs.get("mirror_bases"))))
            if url == updater.MODELSCOPE_CHANNELS_URL:
                return channels_payload
            if url.endswith("release-assets.json"):
                return assets_payload
            raise AssertionError(f"Unexpected fallback URL before ModelScope: {url}")

        with patch.object(updater, "current_version", return_value="4.2.4"), \
             patch.object(updater, "current_channel", return_value="stable"):
            rel = updater.check_release("auto", reader=wrapped_reader, channel="stable")
        self.assertEqual(seen_urls[0][0], updater.MODELSCOPE_CHANNELS_URL)
        self.assertTrue(seen_urls[1][2], "release-assets.json request must receive mirror_bases")
        self.assertEqual(rel["version"], "9.9.9")
        self.assertEqual(rel["status"], "setup_required")

    def test_velopack_bridge_check_download_pending_apply_contract(self):
        with tempfile.TemporaryDirectory(prefix="vwa-stage2-bridge-", ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).resolve()
            # Build a portable Velopack layout stub
            (base / "Update.exe").write_bytes(b"stub")
            (base / ".portable").write_text("", encoding="utf-8")
            current = base / "current"
            current.mkdir()
            (current / "VWA.exe").write_bytes(b"stub")
            self.assertTrue(velopack_bridge.is_velopack_install(current))
            self.assertFalse(velopack_bridge.is_velopack_install(base))

            # Mock VWA.exe JSON CLI responses to validate full Python bridge flow
            check_stdout = json.dumps({
                "ok": True,
                "available": True,
                "currentVersion": "4.0.0-beta.4",
                "targetVersion": "4.0.0-beta.5",
                "channel": "beta",
                "isDelta": True,
                "deltaCount": 1,
                "downloadBytes": 8791,
                "fullBytes": 22400000,
                "notes": "Bug fixes",
                "sourceBase": "https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/master/velopack/beta",
                "routeTrace": ["FEED OK"],
            })

            class FakeCheckProc:
                returncode = 0
                def poll(self): return 0
                def communicate(self, timeout=None): return check_stdout, ""
                def terminate(self): pass
                def kill(self): pass

            with patch("subprocess.Popen", return_value=FakeCheckProc()), \
                 patch.object(velopack_bridge, "_current_channel", return_value="beta"):
                rel = velopack_bridge.check_update("auto", channel="beta", root=current)
            self.assertTrue(rel["available"])
            self.assertTrue(rel["velopack"])
            self.assertEqual(rel["version"], "4.0.0-beta.5")
            self.assertTrue(rel["update"]["is_delta"])
            self.assertEqual(rel["update"]["download_bytes"], 8791)

            # Download streaming progress + pending receipt
            dl_lines = [
                json.dumps({"event": "progress", "percent": 50, "done": 4395, "total": 8791}) + "\n",
                json.dumps({"event": "ready", "ok": True, "version": "4.0.0-beta.5", "isDelta": True, "downloadedBytes": 8791}) + "\n",
            ]

            class FakeDownloadProc:
                returncode = 0
                stdout = iter(dl_lines)
                stderr = type("S", (), {"read": lambda self: ""})()
                def poll(self): return 0
                def wait(self, timeout=None): return 0
                def terminate(self): pass
                def kill(self): pass

            seen_progress = []
            data_dir = base / "data"
            with patch("subprocess.Popen", return_value=FakeDownloadProc()):
                marker = velopack_bridge.download_update(
                    rel,
                    "auto",
                    progress=lambda done, total, msg: seen_progress.append((done, total, msg)),
                    root=current,
                    data_root=data_dir,
                )
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.name, "velopack-pending.json")
            self.assertTrue(any("增量更新" in m for _, _, m in seen_progress))

            # pending_update discovers Velopack receipt
            pending = updater.pending_update(data_dir)
            self.assertIsNotNone(pending)
            self.assertEqual(pending["version"], "4.0.0-beta.5")
            self.assertEqual(pending["kind"], "velopack")

            # apply_update invokes --vwa-update-apply and clears marker
            class FakeApplyResult:
                returncode = 0
                stdout = json.dumps({"event": "applying", "ok": True, "version": "4.0.0-beta.5", "restart": True})
                stderr = ""

            with patch("subprocess.run", return_value=FakeApplyResult()) as run_mock:
                res = velopack_bridge.apply_update(marker, root=current, data_root=data_dir)
            self.assertTrue(res["ok"])
            self.assertIn("--vwa-update-apply", run_mock.call_args.args[0])
            self.assertIsNone(velopack_bridge.pending_velopack_update(data_dir))


import hashlib


import zipfile

from tools import build_portable, build_update_catalog as catalog, update_apply as update
from vwa.app import updater


IDENTITY = {'desktop_frontend': 'quick', 'qt_version': '6.10.3'}


def record(name, data):
    return {'file': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


class V4UpdateTests(unittest.TestCase):
    def test_core_full_metadata_and_v4_floor(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            folder = Path(temp)
            runtime = folder / 'manifest.json'
            runtime.write_text('{"entries":[]}', encoding='utf-8')
            variants = {}
            for variant in ('core', 'jpn', 'full'):
                name = build_portable.portable_archive_name(variant)
                content = variant.encode()
                (folder / name).write_bytes(content)
                item = record(name, content)
                item['name'] = item.pop('file')
                variants[variant] = {'variant': variant, 'archive': item, 'layout_root': 'VWA'}
            result = catalog.build(folder, '4.0.0', portable_variants=variants, target_manifest=runtime)
            self.assertEqual(set(result['portable_variants']), {'core', 'jpn', 'full'})
            catalog.verify_catalog_assets(result, folder, target_manifest=runtime)
            with self.assertRaises(ValueError):
                catalog.verify_catalog_assets({**result, 'updates': []}, folder, target_manifest=runtime)
            with self.assertRaises(ValueError):
                catalog.build(folder, '3.0.0', target_manifest=runtime)

    def test_program_update_stages_and_preserves_user_state(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            home = Path(temp)
            install = home / 'installed'
            install.mkdir()
            base = install / 'dependencies/manifest.json'
            base.parent.mkdir()
            base.write_text('{"entries":[]}', encoding='utf-8')
            runtime_sha = update.sha(base)
            version_path = install / 'version.json'
            version_path.write_text(json.dumps({'version': '3.0.0', **IDENTITY}), encoding='utf-8')
            (install / 'config.json').write_bytes(b'user settings')
            job = install / 'jobs' / 'song'
            job.mkdir(parents=True)
            (job / 'project.vwa.json').write_bytes(b'project')
            bytecode = install / 'cache/pycache'
            bytecode.mkdir(parents=True)
            (bytecode / 'old.pyc').write_bytes(b'cached bytecode')
            archive = home / 'VWA-Program-Update.zip'
            files = {name: b'canonical fixture' for name in update.QUICK_PROGRAM_REQUIRED}
            files['version.json'] = json.dumps({'version': '4.0.1', **IDENTITY}).encode()
            with zipfile.ZipFile(archive, 'w') as zipped:
                for name, content in files.items():
                    zipped.writestr(name, content)
                zipped.writestr('update-inventory.json', json.dumps(
                    {'version': '4.0.1', 'runtime_sha256': runtime_sha, **IDENTITY,
                     'entries': [record(name, data) for name, data in files.items()]}))
            info = {'name': archive.name, 'bytes': archive.stat().st_size,
                    'sha256': update.sha(archive), 'runtime_sha256': runtime_sha, **IDENTITY}
            catalog.build(home, '4.0.1', program_update=info, target_manifest=base)
            release = {'version': '4.0.1', 'program_update': info}
            self.assertIsNone(updater.compatible_update(release, root=install))
            with self.assertRaisesRegex(ValueError, '在线安装器'):
                update.prepare_program_update('4.0.1', info, install,
                                              downloader=lambda *_: self.fail('download started for legacy source'))
            version_path.write_text(json.dumps({'version': '4.0.0-beta.1', **IDENTITY}), encoding='utf-8')
            self.assertIsNone(updater.compatible_update({**release, 'min_inplace_version': '4.0.0'}, root=install))
            self.assertEqual(updater.compatible_update({**release, 'min_inplace_version': '4.0.0-beta.1'}, root=install), info)
            plan = update.prepare_program_update('4.0.1', info, install, downloader=lambda *_: archive)
            with patch.object(update, 'installation_busy', return_value=False):
                result = update.apply_update(plan)
            self.assertEqual(result['state'], 'passed')
            self.assertFalse(bytecode.exists())
            self.assertEqual(json.loads(version_path.read_text())['version'], '4.0.1')
            self.assertEqual((install / 'src/vwa/app/launch.py').read_bytes(), b'canonical fixture')
            self.assertEqual((install / 'config.json').read_bytes(), b'user settings')
            self.assertEqual((job / 'project.vwa.json').read_bytes(), b'project')
            with self.assertRaises(ValueError):
                update.validate_file(record('launch.py', b'legacy program'))

    def test_portable_plan_keeps_full_weights_and_omits_core_weights(self):
        _full_sources, full, full_omitted = build_portable.package_selection('full')
        _jpn_sources, jpn, jpn_omitted = build_portable.package_selection('jpn')
        _core_sources, core, core_omitted = build_portable.package_selection('core')
        self.assertEqual(full_omitted, [])
        self.assertEqual(len(jpn_omitted), 22)
        self.assertTrue(set(core) < set(jpn) < set(full))
        self.assertEqual({entry['file'] for entry in core_omitted}, set(full) - set(core))
        self.assertEqual(build_portable.portable_archive_name('core'), 'VWA-Windows-x64-Core.zip')


import io

import os

import subprocess


from tools import build_update_catalog, release_orchestrator
from tools.update_apply import QUICK_PROGRAM_REQUIRED


def _powershell_exe() -> str:
    sysroot = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    candidate = sysroot / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.is_file() else "powershell"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_fake_program_zip(path: Path, *, version: str, runtime_sha: str, files: dict[str, bytes], removed: list[dict] | None = None) -> dict:
    entries = []
    for rel, content in sorted(files.items()):
        entries.append({"file": rel, "bytes": len(content), "sha256": _sha256(content)})
    inv = {
        "version": version,
        "runtime_sha256": runtime_sha,
        "desktop_frontend": "quick",
        "qt_version": "6.10.3",
        "entries": entries,
    }
    if removed:
        inv["removed"] = removed
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in sorted(files.items()):
            zf.writestr(rel, content)
        zf.writestr("update-inventory.json", json.dumps(inv, indent=2))
    raw = path.read_bytes()
    return {
        "name": path.name,
        "bytes": len(raw),
        "sha256": _sha256(raw),
        "runtime_sha256": runtime_sha,
        "removed_count": len(removed or ()),
        "desktop_frontend": "quick",
        "qt_version": "6.10.3",
    }


class Wave2HotfixOverlayTests(unittest.TestCase):
    def test_modelscope_channels_upload_both_paths_from_root(self):
        manifest = b'{"channels": {}}\r\n'

        def inspect_upload(args, *, env):
            stage_index = args.index(release_orchestrator.MS_REPO) + 1
            self.assertEqual(args[stage_index + 1], "--repo-type")
            stage = Path(args[stage_index])
            files = {p.relative_to(stage).as_posix(): p.read_bytes()
                     for p in stage.rglob("*") if p.is_file()}
            self.assertEqual(files, {"channels.json": manifest, "channels/channels.json": manifest})

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            source = Path(tmp) / "channels.json"
            source.write_bytes(manifest)
            with patch.object(release_orchestrator, "_run", side_effect=inspect_upload) as run:
                release_orchestrator._sync_ms_channels(source, "packages", {}, "sync")
                run.assert_called_once()

    def test_live_channels_reject_drift_at_each_endpoint(self):
        base = "https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/master/"
        urls = {base + "channels.json", base + "channels/channels.json",
                f"https://github.com/{release_orchestrator.REPO}/releases/download/channels/channels.json"}
        for stale in [None, *urls]:
            def fetch(request, timeout):
                self.assertIn(request.full_url, urls)
                return io.BytesIO(b"old" if request.full_url == stale else b"new")

            with self.subTest(stale=stale), patch("urllib.request.urlopen", side_effect=fetch) as get:
                if stale:
                    with self.assertRaises(RuntimeError) as error:
                        release_orchestrator._verify_live_channels(b"new")
                    self.assertIn(stale, str(error.exception))
                else:
                    release_orchestrator._verify_live_channels(b"new")
                    self.assertEqual(get.call_count, 3)

    def test_derive_overlay_and_stamp_mirrors_preserves_base_mirror_bases(self):
        rev_401 = "a" * 40
        rev_402 = "b" * 40
        base_ms = f"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev_401}/v4.0.1"
        target_ms = f"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev_402}/v4.0.2"

        with tempfile.TemporaryDirectory(prefix="vwa-w2-cat-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            assets = root / "assets"
            assets.mkdir()
            manifest_path = root / "manifest.json"
            manifest_bytes = b'{"format":1,"entries":[]}'
            manifest_path.write_bytes(manifest_bytes)
            rt_sha = _sha256(manifest_bytes)

            prog_files = {name: b"placeholder\n" for name in QUICK_PROGRAM_REQUIRED}
            prog_files.update({
                "VWA.exe": b"MZ_VWA_402",
                "version.json": json.dumps({"version": "4.0.2", "channel": "stable", "desktop_frontend": "quick", "qt_version": "6.10.3"}).encode(),
                "src/launch.py": b"print('402')\n",
                "src/vwa/__init__.py": b"",
                "src/vwa/app/common.py": b"V = '4.0.2'\n",
            })
            prog_record = _make_fake_program_zip(
                assets / "VWA-Program-Update.zip",
                version="4.0.2",
                runtime_sha=rt_sha,
                files=prog_files,
            )

            base_full_meta = {
                "version": "4.0.1",
                "variant": "full",
                "archive": {"name": "VWA-Windows-x64.zip", "bytes": 300, "sha256": "1" * 64},
                "parts": [
                    {"name": "VWA-Windows-x64.zip.001", "bytes": 200, "sha256": "2" * 64},
                    {"name": "VWA-Windows-x64.zip.002", "bytes": 100, "sha256": "3" * 64},
                ],
                "portable_release": {"variant": "full", "layout_root": "VWA"},
                "layout_root": "VWA",
                "runtime_sha256": rt_sha,
                "mirror_bases": [{"id": "modelscope", "base_url": base_ms, "priority": 10, "region": "cn"}],
            }

            derived = build_update_catalog.derive_overlay_portable_metadata(
                base_full_meta,
                target_version="4.0.2",
                base_version="4.0.1",
                program_update=prog_record,
                variant="full",
            )
            (assets / "portable-metadata-full.json").write_text(json.dumps(derived, indent=2), encoding="utf-8")

            channels_path = root / "channels.json"
            target_mirrors = [{"id": "modelscope", "base_url": target_ms, "priority": 10, "region": "cn"}]

            build_update_catalog.build(
                assets,
                "4.0.2",
                program_update=prog_record,
                notes="Hotfix 4.0.2",
                mirror_bases=target_mirrors,
                channel="stable",
                channels_manifest=channels_path,
                target_manifest=manifest_path,
            )
            build_update_catalog.stamp_mirrors(
                assets,
                "4.0.2",
                target_mirrors,
                channels_manifest=channels_path,
                channel="stable",
                target_manifest=manifest_path,
            )

            stamped_full = json.loads((assets / "portable-metadata-full.json").read_text(encoding="utf-8"))
            self.assertEqual(stamped_full["version"], "4.0.2")
            self.assertEqual(stamped_full["base_version"], "4.0.1")
            # Target mirror_bases points to 4.0.2 (for overlay_update)
            self.assertEqual(stamped_full["mirror_bases"][0]["base_url"], target_ms)
            # Base mirror_bases MUST remain pinned to 4.0.1 (for 5 GB Full split parts)
            self.assertEqual(stamped_full["base_mirror_bases"][0]["base_url"], base_ms)
            self.assertEqual(stamped_full["overlay_update"]["name"], "VWA-Program-Update.zip")
            self.assertEqual(stamped_full["overlay_update"]["sha256"], prog_record["sha256"])

    def test_orchestrator_hotfix_and_full_stage_plans(self):
        hotfix_plan = release_orchestrator.compute_stage_plan(
            version="4.0.2",
            mode="hotfix",
            channel="stable",
            base_version="4.0.1",
        )
        self.assertEqual(hotfix_plan["stage1_fixed_payloads"], ["VWA-Program-Update.zip", "VWA-Setup-4.0.2-x64.exe"])
        self.assertEqual(hotfix_plan["base_version"], "4.0.1")

        hotfix_core_plan = release_orchestrator.compute_stage_plan(
            version="4.0.2",
            mode="hotfix",
            channel="stable",
            base_version="4.0.1",
            rebuild_core=True,
        )
        self.assertIn("VWA-Windows-x64-Core.zip", hotfix_core_plan["stage1_fixed_payloads"])

        full_plan = release_orchestrator.compute_stage_plan(
            version="4.1.0",
            mode="full",
            channel="stable",
            base_version=None,
        )
        self.assertIn("Merge-PortableParts.ps1", full_plan["stage1_fixed_payloads"])
        self.assertIn("VWA-Windows-x64-Core.zip", full_plan["stage1_fixed_payloads"])

    def test_pin_channels_mirror_to_rev_updates_only_matching_channel_and_version(self):
        rev_old = "a" * 40
        rev_meta = "b" * 40
        with tempfile.TemporaryDirectory(prefix="vwa-pin-ch-", ignore_cleanup_errors=True) as tmp:
            ch_path = Path(tmp) / "channels.json"
            ch_path.write_text(json.dumps({
                "schema": 1,
                "channels": {
                    "stable": {
                        "version": "4.0.4",
                        "mirror_bases": [{"id": "modelscope", "base_url": f"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev_old}/v4.0.4", "priority": 10, "region": "cn"}],
                    },
                    "beta": {
                        "version": "4.0.0-beta.5",
                        "mirror_bases": [{"id": "modelscope", "base_url": f"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev_old}/v4.0.0-beta.5", "priority": 10, "region": "cn"}],
                    },
                },
            }), encoding="utf-8")
            self.assertFalse(release_orchestrator._pin_channels_mirror_to_rev(ch_path, channel="stable", version="4.0.4", rev_meta="short"))
            self.assertFalse(release_orchestrator._pin_channels_mirror_to_rev(ch_path, channel="stable", version="4.0.3", rev_meta=rev_meta))
            self.assertTrue(release_orchestrator._pin_channels_mirror_to_rev(ch_path, channel="stable", version="4.0.4", rev_meta=rev_meta))
            doc = json.loads(ch_path.read_text(encoding="utf-8"))
            self.assertIn(rev_meta, doc["channels"]["stable"]["mirror_bases"][0]["base_url"])
            self.assertIn(rev_old, doc["channels"]["beta"]["mirror_bases"][0]["base_url"])

    def test_serve_mock_update_payload_modes(self):
        from tools import serve_mock_update
        dummy = serve_mock_update._make_dummy_zip("9.9.9")
        normal = serve_mock_update.build_payloads(version="9.9.9", port=8765, zip_bytes=dummy, mode="normal")
        self.assertEqual(normal["/mirror/v9.9.9/VWA-Program-Update.zip"], dummy)
        stale = serve_mock_update.build_payloads(version="9.9.9", port=8765, zip_bytes=dummy, mode="stale-sha")
        assets_stale = json.loads(stale["/mirror/v9.9.9/release-assets.json"].decode("utf-8"))
        self.assertEqual(assets_stale["program_update"]["sha256"], "0" * 64)
        bad = serve_mock_update.build_payloads(version="9.9.9", port=8765, zip_bytes=dummy, mode="bad-html")
        self.assertTrue(bad["/mirror/v9.9.9/VWA-Program-Update.zip"].startswith(b"<!doctype html>"))

    @unittest.skipUnless(os.name == "nt", "Windows .NET 4.8 VWA-Setup test")
    def test_csharp_vwa_setup_parses_overlay_routes_and_applies_verified_overlay(self):
        rev_401 = "c" * 40
        rev_402 = "d" * 40
        base_ms = f"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev_401}/v4.0.1"
        target_ms = f"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev_402}/v4.0.2"

        with tempfile.TemporaryDirectory(prefix="vwa-w2-cs-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            setup_exe = root / "VWA-Setup-4.0.2-x64.exe"
            build_proc = subprocess.run(
                [
                    _powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(ROOT / "tools" / "build_setup.ps1"),
                    "-OutputPath", str(setup_exe),
                    "-Version", "4.0.2",
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
            )
            self.assertEqual(build_proc.returncode, 0, build_proc.stdout + "\n" + build_proc.stderr)

            manifest_bytes = b'{"format":1,"runtime":"4.0"}'
            rt_sha = _sha256(manifest_bytes)
            obsolete_bytes = b"# obsolete 4.0.1 module\n"

            # Create base 4.0.1 archive
            base_zip = root / "VWA-Windows-x64-Base.zip"
            with zipfile.ZipFile(base_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("VWA/VWA.exe", b"MZ_401")
                zf.writestr("VWA/version.json", json.dumps({"version": "4.0.1", "channel": "stable", "desktop_frontend": "quick", "qt_version": "6.10.3"}))
                zf.writestr("VWA/dependencies/manifest.json", manifest_bytes)
                zf.writestr("VWA/src/launch.py", b"print('401')\n")
                zf.writestr("VWA/src/vwa/__init__.py", b"VER = '4.0.1'\n")
                zf.writestr("VWA/src/vwa/obsolete.py", obsolete_bytes)
                zf.writestr("VWA/cache/pycache/portable/old.pyc", b"STALE_PYC")

            # Create valid 4.0.2 overlay archive
            overlay_zip = root / "VWA-Program-Update.zip"
            prog_rec = _make_fake_program_zip(
                overlay_zip,
                version="4.0.2",
                runtime_sha=rt_sha,
                files={
                    "VWA.exe": b"MZ_402",
                    "version.json": json.dumps({"version": "4.0.2", "channel": "stable", "desktop_frontend": "quick", "qt_version": "6.10.3"}).encode(),
                    "src/launch.py": b"print('402')\n",
                    "src/vwa/__init__.py": b"VER = '4.0.2'\n",
                    "src/vwa/new_hotfix.py": b"HOTFIX = True\n",
                },
                removed=[{"file": "src/vwa/obsolete.py", "bytes": len(obsolete_bytes), "sha256": _sha256(obsolete_bytes)}],
            )

            # Create malicious runtime-mismatch overlay archive
            bad_rt_zip = root / "VWA-Program-Update-BadRT.zip"
            _make_fake_program_zip(
                bad_rt_zip,
                version="4.0.2",
                runtime_sha="f" * 64,
                files={
                    "VWA.exe": b"MZ_402",
                    "version.json": json.dumps({"version": "4.0.2"}).encode(),
                    "src/launch.py": b"",
                    "src/vwa/__init__.py": b"",
                },
            )

            base_raw = base_zip.read_bytes()
            overlay_meta = {
                "version": "4.0.2",
                "base_version": "4.0.1",
                "variant": "full",
                "archive": {"name": "VWA-Windows-x64.zip", "bytes": len(base_raw), "sha256": _sha256(base_raw)},
                "parts": [
                    {"name": "VWA-Windows-x64.zip.001", "bytes": len(base_raw), "sha256": _sha256(base_raw)},
                ],
                "overlay_update": {
                    "name": "VWA-Program-Update.zip",
                    "bytes": prog_rec["bytes"],
                    "sha256": prog_rec["sha256"],
                    "version": "4.0.2",
                    "runtime_sha256": rt_sha,
                },
                "base_mirror_bases": [{"id": "modelscope", "base_url": base_ms, "priority": 10, "region": "cn"}],
                "mirror_bases": [{"id": "modelscope", "base_url": target_ms, "priority": 10, "region": "cn"}],
            }
            meta_file = root / "portable-metadata-full.json"
            meta_file.write_text(json.dumps(overlay_meta), encoding="utf-8")
            staging = root / "staging"
            staging.mkdir()

            ps_script = root / "verify_cs.ps1"
            ps_script.write_text(
                f"""
Add-Type -AssemblyName System.Web.Extensions
$ser = New-Object System.Web.Script.Serialization.JavaScriptSerializer
$asm = [System.Reflection.Assembly]::LoadFrom('{setup_exe}')
$rc = $asm.GetType('VwaOnlineInstaller.ReleaseCatalog')
$de = $asm.GetType('VwaOnlineInstaller.DownloadEngine')
$partType = $asm.GetType('VwaOnlineInstaller.AssetPart')
$parse = $rc.GetMethod('ParseVariantPlan', [System.Reflection.BindingFlags]'Public,NonPublic,Static')
$cand = $rc.GetMethod('CandidateUrls', [System.Reflection.BindingFlags]'Public,NonPublic,Static', $null, @($partType, [string], [bool]), $null)
$utf8 = New-Object System.Text.UTF8Encoding($false)
$meta = $ser.DeserializeObject([System.IO.File]::ReadAllText('{meta_file}', $utf8))
$plan = $parse.Invoke($null, [object[]]@($meta, '4.0.2', 'full', $null, $null))
if ($plan.Version -ne '4.0.2' -or $plan.BaseVersion -ne '4.0.1' -or $null -eq $plan.OverlayUpdate) {{ throw "Bad plan" }}
$partUrls = $cand.Invoke($null, [object[]]@($plan.Parts[0], 'auto', $false))
if ($partUrls[0] -ne '{base_ms}/VWA-Windows-x64.zip.001') {{ throw "Bad base part mirror: $($partUrls[0])" }}
if ($plan.Parts[0].Url -notlike '*/v4.0.1/VWA-Windows-x64.zip.001') {{ throw "Bad base part GitHub URL: $($plan.Parts[0].Url)" }}
$ovUrls = $cand.Invoke($null, [object[]]@($plan.OverlayUpdate, 'auto', $false))
if ($ovUrls[0] -ne '{target_ms}/VWA-Program-Update.zip') {{ throw "Bad overlay mirror: $($ovUrls[0])" }}
if ($plan.OverlayUpdate.Url -notlike '*/v4.0.2/VWA-Program-Update.zip') {{ throw "Bad overlay GitHub URL: $($plan.OverlayUpdate.Url)" }}

# Real base extract + verified overlay application
$extract = $de.GetMethod('ExtractZipVerified', [System.Reflection.BindingFlags]'Public,NonPublic,Static')
$apply = $de.GetMethod('ApplyOverlayUpdateVerified', [System.Reflection.BindingFlags]'Public,NonPublic,Static')
$noop = [System.Action[int,int]]{{ param($a,$b) }}
$extract.Invoke($null, [object[]]@('{base_zip}', '{staging}', '4.0.1', $noop, [System.Threading.CancellationToken]::None))
$apply.Invoke($null, [object[]]@('{overlay_zip}', '{staging}', '4.0.2', [System.Threading.CancellationToken]::None))

# Runtime mismatch overlay MUST throw
$threw = $false
try {{
    $apply.Invoke($null, [object[]]@('{bad_rt_zip}', '{staging}', '4.0.2', [System.Threading.CancellationToken]::None))
}} catch {{
    $threw = $true
}}
if (-not $threw) {{ throw "Expected runtime mismatch overlay to be rejected" }}
Write-Output 'CS_OVERLAY_E2E_OK'
""",
                encoding="utf-8",
            )
            run_proc = subprocess.run(
                [_powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            )
            self.assertEqual(run_proc.returncode, 0, run_proc.stdout + "\n" + run_proc.stderr)
            self.assertIn("CS_OVERLAY_E2E_OK", run_proc.stdout)

            # Assert real files on disk inside staging/
            self.assertEqual(json.loads((staging / "version.json").read_text(encoding="utf-8"))["version"], "4.0.2")
            self.assertEqual((staging / "VWA.exe").read_bytes(), b"MZ_402")
            self.assertEqual((staging / "src/vwa/__init__.py").read_text(encoding="utf-8"), "VER = '4.0.2'\n")
            self.assertTrue((staging / "src/vwa/new_hotfix.py").is_file())
            self.assertFalse((staging / "src/vwa/obsolete.py").exists())
            self.assertFalse((staging / "cache/pycache/portable").exists())
            self.assertEqual((staging / "dependencies/manifest.json").read_bytes(), manifest_bytes)


from unittest import mock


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


sys.path[:0] = [str(ROOT), str(ROOT / 'src'), str(ROOT / 'tests')]

from tools import update_apply as ua
from vwa.app import i18n, updater, updater_errors
from vwa.state import workspace_settings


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
    unittest.main()
