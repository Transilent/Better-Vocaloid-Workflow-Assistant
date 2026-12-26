"""Wave 2 tests: Base Full + Overlay Hotfix catalog derivation, C# VWA-Setup overlay extraction, and release_orchestrator."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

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


if __name__ == "__main__":
    unittest.main()
