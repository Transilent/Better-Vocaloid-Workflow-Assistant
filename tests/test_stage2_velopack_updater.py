"""Stage 2 Velopack bridge + P0/P1 updater regression tests."""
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

            # 4.0.0-beta.4 >= 4.0.0-beta.4 MUST be accepted
            (root / "version.json").write_text(
                json.dumps({
                    "version": "4.0.0-beta.4",
                    "channel": "beta",
                    "desktop_frontend": "quick",
                    "qt_version": "6.10.3",
                }),
                encoding="utf-8",
            )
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
        # Verify quick_support._check passes **kwargs through to read_small (no TypeError on mirror_bases)
        source = (ROOT / "src" / "vwa" / "ui" / "quick_support.py").read_text(encoding="utf-8")
        self.assertIn("reader=lambda url, route, **kwargs: read_small(url, route, timeout=5, check=stop.is_set, **kwargs)", source)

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


if __name__ == "__main__":
    unittest.main()
