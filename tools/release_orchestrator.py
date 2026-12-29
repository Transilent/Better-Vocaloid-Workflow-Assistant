"""Single-entry idempotent VWA 4.x release orchestrator (hotfix small-package & full modes)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_app_manifest, build_app_update, build_delta, build_portable, build_update_catalog, build_windows_launcher, generate_sbom, release_gate
from vwa.app import release_signing

STAGES = (
    "preflight",
    "build",
    "ms_stage1",
    "catalog_and_gates",
    "ms_stage2",
    "gh_publish",
    "sync_channels",
    "live_verify",
    "finalize",
)

REPO = "Transilent/Better-Vocaloid-Workflow-Assistant"
MS_REPO = "Transilent/vwa-release-mirror"
MS_CHANNEL_PATHS = ("channels/channels.json", "channels.json")
UA = {"User-Agent": "VWA-Release-Orchestrator/4.x"}


def _sync_ms_channels(source: Path, ms_packages: str, net_env: dict[str, str], message: str) -> None:
    # Upload both paths in one batch from a fresh directory, relative to the dataset root.
    manifest = source.read_bytes()
    with tempfile.TemporaryDirectory(prefix="vwa-channels-", ignore_cleanup_errors=True) as tmp:
        for relative in MS_CHANNEL_PATHS:
            target = Path(tmp) / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(manifest)
        _run([
            sys.executable, "-B", str(ROOT / "tools" / "modelscope_direct_cli.py"),
            ms_packages, "auto", "auto", "upload", MS_REPO, tmp,
            "--repo-type", "dataset", "--commit-message", message,
        ], env=net_env)


def _verify_live_channels(expected: bytes) -> None:
    base = f"https://www.modelscope.cn/datasets/{MS_REPO}/resolve/master"
    urls = [f"{base}/{path}" for path in MS_CHANNEL_PATHS]
    urls.append(f"https://github.com/{REPO}/releases/download/channels/channels.json")
    for url in urls:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as response:
            if response.read(len(expected) + 1) != expected:
                raise RuntimeError(f"Live channels.json differs from release manifest at {url}")


def _clean_proxy_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.casefold() not in ("http_proxy", "https_proxy", "all_proxy")
    }
    env["NO_PROXY"] = "*"
    if extra:
        env.update(extra)
    return env


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_json(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_paths_config(maint_root: Path) -> dict:
    p = maint_root / "workspace" / "paths.json"
    if not p.is_file():
        return {}
    return _load_json(p)


def _powershell_exe() -> str:
    sysroot = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    candidate = sysroot / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.is_file() else "powershell"


def _run(cmd: list[str], *, cwd: Path = ROOT, env: dict[str, str] | None = None, capture: bool = False) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=capture,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        detail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{detail}")
    return proc


def _pin_channels_mirror_to_rev(
    channels_path: Path,
    *,
    channel: str,
    version: str,
    rev_meta: str | None,
) -> bool:
    """Pin channels.json ModelScope mirror to rev_meta so clients never fetch stale release-assets.json."""
    if not isinstance(rev_meta, str) or not re.fullmatch("[0-9a-fA-F]{40}", rev_meta) or not channels_path.is_file():
        return False
    ch_doc = _load_json(channels_path)
    ch_entry = (ch_doc.get("channels") or {}).get(channel)
    if not isinstance(ch_entry, dict) or ch_entry.get("version") != version:
        return False
    meta_base = f"https://www.modelscope.cn/datasets/{MS_REPO}/resolve/{rev_meta}/v{version}"
    existing = list(ch_entry.get("mirror_bases") or [])
    updated = False
    for row in existing:
        if isinstance(row, dict) and row.get("id") == "modelscope":
            row["base_url"] = meta_base
            updated = True
            break
    if not updated:
        existing.insert(0, {"id": "modelscope", "base_url": meta_base, "priority": 10, "region": "cn"})
    ch_entry["mirror_bases"] = existing
    _write_json(channels_path, ch_doc)
    return True


def _require_pin(release_dir: Path, channel: str, version: str, rev_meta: str | None) -> None:
    if not _pin_channels_mirror_to_rev(release_dir / "channels.json", channel=channel,
                                       version=version, rev_meta=rev_meta):
        raise RuntimeError(f"Cannot pin channels.json for {channel} {version}. "
                           "Stage 2 requires a 40-hex rev_meta and matching channel metadata.")


def _previous_inventory(base: Path, release_dir: Path) -> Path | None:
    for name in ("program-update.json", "update-inventory.json"):
        path = base / name
        if path.is_file() and isinstance(_load_json(path).get("entries"), list):
            return path
    # program-update.json can be a checksum summary. The ZIP carries the actual entries.
    archive = base / "assets/VWA-Program-Update.zip"
    if archive.is_file():
        with zipfile.ZipFile(archive) as zf:
            inventory = json.loads(zf.read("update-inventory.json"))
        if not isinstance(inventory.get("entries"), list):
            raise ValueError(f"Missing inventory entries in {archive}")
        path = release_dir / "previous-inventory.json"
        _write_json(path, inventory)
        return path
    return None


def _finalize_winget(release_dir: Path, version: str) -> None:
    manifest = _load_json(release_dir / "UPLOAD_MANIFEST.json")
    name = f"VWA-Setup-{version}-x64.exe"
    matches = [row for row in manifest["assets"] if row["name"] == name]
    if manifest["tag"] != f"v{version}" or len(matches) != 1 or not matches[0].get("sha256"):
        raise ValueError(f"Expected one checksum for {name} in UPLOAD_MANIFEST.json")
    if _load_json(ROOT / "packaging/version.json")["version"] != version:
        raise ValueError("Winget release differs from the checkout version")
    release_gate.update_winget(ROOT, version, matches[0]["sha256"])


def load_state(release_dir: Path) -> dict:
    p = release_dir / "orchestrator-state.json"
    if not p.exists():
        p = release_dir / "RELEASE-STATE.json"
    if p.is_file():
        return _load_json(p)
    return {"completed_stages": [], "data": {}}


def save_state(release_dir: Path, state: dict) -> None:
    _write_json(release_dir / "orchestrator-state.json", state)


def compute_stage_plan(
    *,
    version: str,
    mode: str,
    channel: str,
    base_version: str | None,
    rebuild_core: bool = False,
    full_package_required: bool = False,
) -> dict:
    """Compute exact Stage 1 binary payloads, Stage 2 metadata files, and GitHub Release upload list."""
    ver = version.strip().removeprefix("v")
    setup_name = f"VWA-Setup-{ver}-x64.exe"
    core_name = build_portable.core_archive_name(ver)
    stage1: list[str] = []
    if mode in ("cutover", "native"):
        full_package_required = True
        stage1.append(setup_name)
        stage1.append(core_name)
        if mode == "native":
            stage1.append("VWA-Program-Update.zip")
        stage1.extend(["app-manifest.json", "pack-manifest.json"])
        stage2 = [
            "release-assets.json",
            "release-assets.json.sig",
            "SHA256SUMS.txt",
            "sbom.cdx.json",
        ]
        return {
            "version": ver,
            "tag": f"v{ver}",
            "mode": mode,
            "protocol": 2,
            "channel": channel,
            "base_version": base_version.strip().removeprefix("v") if base_version else None,
            "rebuild_core": True,
            "full_package_required": True,
            "stage1_fixed_payloads": stage1,
            "stage2_metadata": stage2,
        }

    if not full_package_required:
        stage1.append("VWA-Program-Update.zip")
    stage1.append(setup_name)
    if mode == "hotfix":
        if not base_version:
            raise ValueError("hotfix mode requires --base-version / --base-release-dir")
        if rebuild_core:
            stage1.append("VWA-Windows-x64-Core.zip")
    elif mode == "full":
        stage1.extend(["Merge-PortableParts.ps1", "VWA-Windows-x64-Core.zip"])
        # Full split parts (.001, .002, ...) are discovered dynamically after build_portable.py.
    else:
        raise ValueError(f"Unsupported mode: {mode!r}")

    stage2 = [
        "portable-metadata-core.json",
        "portable-metadata-full.json",
        "release-assets.json",
        "SHA256SUMS.txt",
    ]
    return {
        "version": ver,
        "tag": f"v{ver}",
        "mode": mode,
        "protocol": 1,
        "channel": channel,
        "base_version": base_version.strip().removeprefix("v") if base_version else None,
        "rebuild_core": bool(rebuild_core),
        "full_package_required": bool(full_package_required),
        "stage1_fixed_payloads": stage1,
        "stage2_metadata": stage2,
    }


def _discover_stage1_payloads(assets_dir: Path, plan: dict) -> list[str]:
    names = list(plan["stage1_fixed_payloads"])
    if plan["mode"] == "full":
        parts = sorted(p.name for p in assets_dir.glob("VWA-Windows-x64.zip.[0-9][0-9][0-9]"))
        if not parts:
            raise RuntimeError("No Full split parts (VWA-Windows-x64.zip.001...) found in assets/")
        names.extend(parts)
    elif plan["mode"] in ("cutover", "native"):
        deltas = sorted(p.name for p in assets_dir.glob("VWA-Delta-*.zip"))
        names.extend(deltas)
    # Never include unsplit 5 GB VWA-Windows-x64.zip in upload lists.
    return [n for n in names if n != "VWA-Windows-x64.zip"]


def _changelog_section(changelog: Path, version: str) -> str:
    try:
        text = changelog.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""
    target = re.escape(version.removeprefix("v"))
    heading = re.compile(rf"##[ \t]+(?:\[v?{target}\]|v?{target})(?=\s|$)")
    body = []
    found = False
    for line in text.splitlines():
        if found:
            if re.match(r"^#{1,2}(?:\s|$)", line):
                break
            body.append(line)
        elif heading.match(line):
            found = True
    return "\n".join(body).strip()


def _release_notes_file(release_dir: Path, version: str, notes: str, notes_file: Path | None, data: dict) -> Path:
    if notes_file is not None:
        if not notes_file.is_file():
            raise FileNotFoundError(notes_file)
        return notes_file.resolve()
    path = release_dir / "RELEASE_NOTES.md"
    if path.is_file():
        return path

    sections = [f"## VWA v{version}", notes.strip() or _changelog_section(ROOT / "CHANGELOG.md", version)]
    rev = data.get("rev_payload")
    payloads = data.get("stage1_payloads")
    # Metadata is uploaded later and does not exist at the payload revision.
    if payloads and isinstance(rev, str) and re.fullmatch("[0-9a-fA-F]{40}", rev):
        base = f"https://www.modelscope.cn/datasets/{MS_REPO}/resolve/{rev}/v{version}"
        links = [f"- [{name}]({base}/{name})" for name in payloads]
        sections.append("### ModelScope downloads\n\n" + "\n".join(links))
    path.write_text("\n\n".join(filter(None, sections)) + "\n", encoding="utf-8")
    return path


def _simulation_version(root: Path, version: str, channel: str) -> str:
    return json.dumps({"version": version, "channel": channel, "desktop_frontend": "quick",
                       "qt_version": _load_json(root / "packaging/version.json")["qt_version"]})


def _verify_gate_a_inapp_hotfix(
    *,
    assets_dir: Path,
    version: str,
    base_version: str,
    expected_base_url: str,
    root: Path = ROOT,
) -> dict:
    from vwa.app import updater
    from vwa.preparation import download_sources as ds

    catalog = _load_json(assets_dir / "release-assets.json")
    assert not catalog.get("full_package_required"), "Hotfix catalog must not set full_package_required"
    assert "portable_variants" not in catalog, "Catalog must omit portable_variants"

    with tempfile.TemporaryDirectory(prefix="vwa-gate-a-", ignore_cleanup_errors=True) as tmp:
        sim = Path(tmp) / "sim-base"
        (sim / "dependencies").mkdir(parents=True, exist_ok=True)
        (sim / "version.json").write_text(
            _simulation_version(root, base_version, "beta" if "-" in base_version else "stable"),
            encoding="utf-8",
        )
        shutil.copyfile(root / "dependencies" / "manifest.json", sim / "dependencies" / "manifest.json")
        item = updater.compatible_update(catalog, root=sim)
        if item is None or item.get("name") != "VWA-Program-Update.zip":
            raise RuntimeError(f"Gate A failed: compatible_update({base_version} -> {version}) returned {item!r}")
        url = updater.asset_url(version, item["name"])
        routes = ds.component_download_urls(dict(item, url=url), "auto")
        urls = [r if isinstance(r, str) else r[1] for r in routes]
        want = f"{expected_base_url}/{item['name']}"
        if not urls or urls[0] != want:
            raise RuntimeError(f"Gate A failed: expected candidate[0]={want}, got {urls[:3]}")
        return {"ok": True, "item": item["name"], "bytes": item["bytes"], "candidate0": urls[0]}


def _verify_gate_a_v2(assets, version, channel, rev_meta, rev_payload, *, live=False):
    from vwa.app import updater
    from vwa.app.vwa_net import mirrored_asset
    from vwa.preparation.download_sources import component_download_urls

    prefix = f"https://www.modelscope.cn/datasets/{MS_REPO}/resolve"
    meta = f"{prefix}/{rev_meta}/v{version}"
    payload = f"{prefix}/{rev_payload}/v{version}"
    catalog = _load_json(assets / "release-assets.json")
    v2 = catalog["v2"]
    reads = set()

    def reader(url, source, **options):
        if url.endswith("channels.json"):
            if live:
                return updater.read_small(url, source, **options)
            return (assets.parent / "channels.json").read_bytes()
        name = url.rsplit("/", 1)[-1]
        if name not in ("release-assets.json", "release-assets.json.sig") or options["mirror_bases"][0]["base_url"] != meta:
            raise RuntimeError(f"Gate A metadata routing failed: {url}")
        reads.add(name)
        expected = (assets / name).read_bytes()
        if live:
            req = urllib.request.Request(f"{meta}/{name}", headers=UA)
            with urllib.request.urlopen(req, timeout=60) as response:
                if response.read(len(expected) + 1) != expected:
                    raise RuntimeError(f"Live metadata mismatch: {name}")
        return expected

    with tempfile.TemporaryDirectory(prefix="vwa-v2-gate-", ignore_cleanup_errors=True) as tmp:
        sim = Path(tmp)
        base = v2["minimum_inplace_version"]
        if updater.version_key(base) >= updater.version_key(version):
            base = "4.2.4"
        (sim / "version.json").write_text(_simulation_version(ROOT, base, channel), encoding="utf-8")
        shutil.copyfile(ROOT / "packaging/release-signing-keys.json", sim / "release-signing-keys.json")
        with patch.object(updater, "ROOT", sim):
            result = updater.check_release(source="modelscope", channel=channel, reader=reader)
        if len(reads) != 2 or not result.get("signature_verified") or result.get("version") != version:
            raise RuntimeError("Gate A failed to authenticate the selected release")
        if base != "4.2.4" and not result.get("update"):
            raise RuntimeError("Gate A found no compatible update")
    items = [v2["core_archive"], v2["setup"], v2["app_manifest"], v2.get("program_update"), *v2.get("deltas", [])]
    for item in filter(None, items):
        asset = mirrored_asset(item, catalog["mirror_bases"], immutable=True)
        routes = component_download_urls(dict(asset, url=updater.asset_url(version, item["name"])), "modelscope")
        first = routes[0] if isinstance(routes[0], str) else routes[0][1]
        if first != payload + "/" + item["name"]:
            raise RuntimeError(f"Gate A payload routing failed: {first}")
        if live:
            with urllib.request.urlopen(urllib.request.Request(first, headers=UA), timeout=90) as response:
                digest = hashlib.file_digest(response, "sha256").hexdigest()
            if digest != item["sha256"]:
                raise RuntimeError(f"Live payload checksum mismatch: {first}")
    return {"ok": True, "rev_meta": rev_meta, "rev_payload": rev_payload}


def _verify_gate_b_setup_routing(
    *,
    assets_dir: Path,
    version: str,
    expected_target_base: str,
    expected_base_url_for_parts: dict[str, str],
    test_keys: Path | None = None,
) -> dict:
    setup_exe = assets_dir / f"VWA-Setup-{version}-x64.exe"
    if not setup_exe.is_file():
        raise RuntimeError(f"Gate B failed: missing {setup_exe}")
    ps = r"""
param($SetupExe, $AssetsDir, $Version, $ExpectedMapJson, $ExpectedOverlayBase, $TestKeys)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Web.Extensions
$ser = New-Object System.Web.Script.Serialization.JavaScriptSerializer
$expectedMap = $ser.DeserializeObject($ExpectedMapJson)
$asm = [System.Reflection.Assembly]::LoadFrom($SetupExe)
$rc = $asm.GetType('VwaOnlineInstaller.ReleaseCatalog')
$partType = $asm.GetType('VwaOnlineInstaller.AssetPart')
$parse = $rc.GetMethod('ParseVariantPlan', [System.Reflection.BindingFlags]'Public,NonPublic,Static')
$cand = $rc.GetMethod('CandidateUrls', [System.Reflection.BindingFlags]'Public,NonPublic,Static', $null, @($partType, [string], [bool]), $null)
$utf8 = New-Object System.Text.UTF8Encoding($false)
$cat = $ser.DeserializeObject([System.IO.File]::ReadAllText((Join-Path $AssetsDir 'release-assets.json'), $utf8))
$checked = @()
if ($cat.ContainsKey('v2')) {
    $verifier = $asm.GetType('VwaOnlineInstaller.ManifestVerifier')
    $raw = [System.IO.File]::ReadAllBytes((Join-Path $AssetsDir 'release-assets.json'))
    $sig = [System.IO.File]::ReadAllText((Join-Path $AssetsDir 'release-assets.json.sig'), $utf8)
    $keys = $null
    if ($TestKeys) { $keys = [System.IO.File]::ReadAllText($TestKeys, $utf8) }
    $null = $verifier.GetMethod('VerifyReleaseAssetsSignatureFromJsonKeys').Invoke($null, [object[]]@($raw, $sig, $keys))
    $parseV2 = $rc.GetMethod('TryParseV2CorePlan', [System.Reflection.BindingFlags]'NonPublic,Static')
    $plan = $parseV2.Invoke($null, [object[]]@($cat, $Version, $null))
    if (!$plan -or !$plan.AppManifest) { throw "Invalid signed Core plan" }
    foreach ($part in @($plan.Parts[0], $plan.AppManifest)) {
        $urls = $cand.Invoke($null, [object[]]@($part, 'auto', $false))
        if ($urls[0] -ne "$ExpectedOverlayBase/$($part.Name)") { throw "Wrong v2 route: $($urls[0])" }
        $checked += $urls[0]
    }
}
foreach ($variant in @('core', 'full')) {
    $mp = Join-Path $AssetsDir ("portable-metadata-$variant.json")
    if (-not (Test-Path -LiteralPath $mp)) { continue }
    $meta = $ser.DeserializeObject([System.IO.File]::ReadAllText($mp, $utf8))
    $plan = $parse.Invoke($null, [object[]]@($meta, $Version, $variant, $null, $cat))
    if ($null -eq $plan) { throw "ParseVariantPlan returned null for $variant" }
    $wantBase = $expectedMap[$variant]
    foreach ($part in $plan.Parts) {
        $urls = $cand.Invoke($null, [object[]]@($part, 'auto', $false))
        $want = "$wantBase/$($part.Name)"
        if ($urls[0] -ne $want) { throw "Gate B failed ($variant/$($part.Name)): expected $want, got $($urls[0])" }
        $checked += "$variant/$($part.Name)->$($urls[0])"
    }
    if ($null -ne $plan.OverlayUpdate) {
        $ov = $plan.OverlayUpdate
        $ovUrls = $cand.Invoke($null, [object[]]@($ov, 'auto', $false))
        $wantOv = "$ExpectedOverlayBase/$($ov.Name)"
        if ($ovUrls[0] -ne $wantOv) { throw "Gate B overlay failed ($variant/$($ov.Name)): expected $wantOv, got $($ovUrls[0])" }
        $checked += "$variant/overlay:$($ov.Name)->$($ovUrls[0])"
    }
}
Write-Output (ConvertTo-Json -Compress @{ ok = $true; checked = $checked })
"""
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", encoding="utf-8", delete=False) as tf:
        tf.write(ps)
        ps_path = tf.name
    try:
        proc = _run([
            _powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path,
            str(setup_exe), str(assets_dir), version,
            json.dumps(expected_base_url_for_parts, ensure_ascii=False),
            expected_target_base, *([str(test_keys)] if test_keys else []),
        ], capture=True)
        line = proc.stdout.strip().splitlines()[-1]
        return json.loads(line)
    finally:
        Path(ps_path).unlink(missing_ok=True)


def _resolve_signing_key(args: argparse.Namespace, maint_root: Path, paths_cfg: dict) -> Path:
    explicit = getattr(args, "signing_key", None)
    if explicit:
        return Path(explicit).resolve()
    cfg_key = str(paths_cfg.get("signing_key") or "").strip()
    if cfg_key:
        p = Path(cfg_key)
        return p if p.is_absolute() else (maint_root / "workspace" / p).resolve()
    key_id = str(getattr(args, "signing_key_id", "vwa-release-01") or "vwa-release-01").strip()
    return (maint_root / "workspace" / "tools" / "signing" / f"{key_id}.private.xml").resolve()


def _asset_summary(path: Path) -> dict:
    return {"name": path.name, "bytes": path.stat().st_size, "sha256": _sha256_file(path)}


def _bind_state(state, mode, version, channel, head):
    identity = {"mode": mode, "version": version, "channel": channel, "commit_sha": head}
    if not re.fullmatch("[0-9a-fA-F]{40}", head):
        raise RuntimeError("Invalid release commit SHA")
    if state.get("completed_stages") or "mode" in state:
        if any(state.get(key) != value for key, value in identity.items()):
            raise RuntimeError("Release identity changed. Use a separate release directory.")
    state.update(identity)
    state["data"]["commit_sha"] = head


def _verify_metadata(assets, version, names, revisions):
    rev = revisions.get("release-assets.json")
    if not re.fullmatch("[0-9a-fA-F]{40}", rev or "") or any(revisions.get(n) != rev for n in names):
        raise RuntimeError("Incomplete or mixed Stage 2 rev_meta revisions")
    for name in names:
        path = assets / name
        url = f"https://www.modelscope.cn/datasets/{MS_REPO}/resolve/{rev}/v{version}/{name}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as response:
            body = response.read(path.stat().st_size + 1)
        if hashlib.sha256(body).hexdigest() != _sha256_file(path):
            raise RuntimeError(f"Stage 2 anonymous SHA mismatch: {name}")
    return rev


def _verify_draft(manifest, view):
    expected = sorted((row["name"], row["bytes"]) for row in manifest["assets"])
    actual = sorted((row["name"], row["size"]) for row in view["assets"])
    if actual != expected:
        raise RuntimeError(f"Draft asset mismatch: {actual} != {expected}")


def _merge_live_channels(path, channel):
    url = f"https://github.com/{REPO}/releases/download/channels/channels.json"
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as response:
        live = build_update_catalog.verify_channels_manifest(json.load(response))
    doc = _load_json(path) if path.is_file() else {"schema": 1, "channels": {}}
    for name, entry in live["channels"].items():
        if name != channel:
            doc["channels"][name] = entry
    _write_json(path, doc)


def run_orchestrator(args: argparse.Namespace) -> dict:
    version = args.version.strip().removeprefix("v")
    channel = args.channel or ("beta" if "-" in version else "stable")
    maint_root = Path(args.maint_root).resolve()
    paths_cfg = _load_paths_config(maint_root)
    preview = maint_root / "workspace" / "preview" / "vwa"
    runtime_dir = Path(args.runtime_dir or (preview if preview.is_dir() else
                       paths_cfg.get("desktop_runtime") or paths_cfg.get("preview") or ROOT)).resolve()
    release_dir = Path(args.release_dir).resolve() if args.release_dir else (maint_root / "outputs" / "releases" / f"v{version}")
    assets_dir = release_dir / "assets"

    base_release_dir = Path(args.base_release_dir).resolve() if args.base_release_dir else None
    base_version = args.base_version
    if args.mode == "hotfix":
        if not base_release_dir:
            last_rel = str(paths_cfg.get("last_release") or "").strip()
            if last_rel:
                base_release_dir = (maint_root / "outputs" / "releases" / last_rel).resolve()
        if not base_release_dir or not (base_release_dir / "assets" / "portable-metadata-full.json").is_file():
            raise RuntimeError("hotfix mode requires --base-release-dir containing assets/portable-metadata-full.json")
        if not base_version:
            base_full_meta = _load_json(base_release_dir / "assets" / "portable-metadata-full.json")
            base_version = str(base_full_meta.get("base_version") or base_full_meta.get("version") or "").strip()

    plan = compute_stage_plan(
        version=version,
        mode=args.mode,
        channel=channel,
        base_version=base_version,
        rebuild_core=args.rebuild_core,
        full_package_required=args.full_package_required,
    )

    if args.dry_run:
        return {"dry_run": True, "runtime_dir": str(runtime_dir), "release_dir": str(release_dir), "base_release_dir": str(base_release_dir) if base_release_dir else None, "plan": plan, "stages": list(STAGES)}

    release_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    state = load_state(release_dir)
    done = set(state.get("completed_stages", []))
    data = state.setdefault("data", {})
    through_idx = STAGES.index(args.through) if args.through else len(STAGES) - 1

    git_exe = str(paths_cfg.get("git") or "git")
    head = _run([git_exe, "-C", str(ROOT), "rev-parse", "HEAD"], capture=True).stdout.strip()
    _bind_state(state, args.mode, version, channel, head)
    save_state(release_dir, state)
    gh_exe = str(paths_cfg.get("gh") or "gh")
    gh_cfg = str(paths_cfg.get("gh_config_dir") or "")
    ms_packages = str(args.ms_packages or (maint_root / "work" / "component-mirror-20261206" / ".ms-packages"))
    net_env = _clean_proxy_env({"GH_CONFIG_DIR": gh_cfg} if gh_cfg else None)

    def mark(stage_name: str) -> None:
        if stage_name not in state["completed_stages"]:
            state["completed_stages"].append(stage_name)
        done.add(stage_name)
        save_state(release_dir, state)

    # 1. preflight
    if "preflight" not in done and STAGES.index("preflight") <= through_idx:
        pf = release_gate.run_preflight(root=ROOT, strict_mirrors=True, check_launcher_build=False)
        if not pf["ok"]:
            raise RuntimeError("Preflight gate failed:\n" + json.dumps(pf, ensure_ascii=False, indent=2))
        _run([sys.executable, "-B", str(ROOT / "tools" / "verify_invariants.py")])
        _run([sys.executable, "-B", str(ROOT / "tools" / "ci_hygiene_check.py")])
        _run([sys.executable, "-B", str(ROOT / "tools" / "verify_packaging_safety.py")])
        if not args.skip_ci_check:
            runs_raw = _run(
                [gh_exe, "run", "list", "--repo", REPO, "--commit", head, "--json", "workflowName,status,conclusion"],
                env=net_env, capture=True,
            ).stdout
            runs = json.loads(runs_raw)
            by_wf = {r["workflowName"]: r for r in runs}
            for req_wf in ("VWA CI", "CodeQL Security Analysis"):
                r = by_wf.get(req_wf)
                if not r or r.get("status") != "completed" or r.get("conclusion") != "success":
                    raise RuntimeError(f"CI check failed for {req_wf} on {head}: {r}")
        mark("preflight")

    # 2. build
    if "build" not in done and STAGES.index("build") <= through_idx:
        # Always rebuild VWA.exe from current version.json + Launcher.cs + SplashWindow.cs
        # before packing VWA-Program-Update.zip or portable archives so releases never ship a stale binary.
        build_windows_launcher.build(ROOT / "VWA.exe")
        prog_record = None
        setup_exe = assets_dir / f"VWA-Setup-{version}-x64.exe"
        _run([
            _powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(ROOT / "tools" / "build_setup.ps1"),
            "-OutputPath", str(setup_exe),
            "-Version", version,
        ])

        if args.mode in ("cutover", "native"):
            shutil.copyfile(ROOT / "packaging" / "pack-policy.json", assets_dir / "pack-manifest.json")
            core_zip = assets_dir / build_portable.core_archive_name(version)
            if args.core_archive:
                supplied = args.core_archive.resolve()
                if supplied != core_zip.resolve():
                    shutil.copyfile(supplied, core_zip)
            elif not (args.app_dir and core_zip.is_file()):
                _run([
                    sys.executable, "-B", str(ROOT / "tools" / "build_portable.py"), "--runtime-dir", str(runtime_dir),
                    "--variant", "pure_core",
                    "--output", str(core_zip),
                    "--user-test-confirmed",
                ])
            app_dir = Path(args.app_dir).resolve() if getattr(args, "app_dir", None) else None
            if app_dir is None and core_zip.is_file():
                stage_app = release_dir / ".staged_app"
                if stage_app.exists():
                    shutil.rmtree(stage_app, ignore_errors=True)
                stage_app.mkdir(parents=True)
                with zipfile.ZipFile(core_zip, "r") as zf:
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        parts = info.filename.split("/", 1)
                        rel = parts[1] if len(parts) == 2 and parts[0].upper() == "VWA" else info.filename
                        dest = stage_app / rel
                        if not dest.resolve().is_relative_to(stage_app.resolve()):
                            raise ValueError("Unsafe Core archive path")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info) as source, dest.open("xb") as target:
                            shutil.copyfileobj(source, target)
                app_dir = stage_app
            if app_dir is None or not app_dir.is_dir():
                raise RuntimeError("cutover/native build requires --app-dir or a built VWA-Core-<ver>-x64.zip")
            app_manifest_path = assets_dir / "app-manifest.json"
            manifest_doc = build_app_manifest.build_app_manifest(app_dir, version=version, output=app_manifest_path)
            data["runtime_id"] = manifest_doc["runtime_id"]
            if _load_json(app_dir / "version.json")["version"] != version:
                raise RuntimeError("Core version mismatch")
            if core_zip.is_file():
                with zipfile.ZipFile(core_zip, "r") as zcheck:
                    names = set(zcheck.namelist())
                    if "VWA/VWA.exe" not in names or "VWA/version.json" not in names:
                        raise RuntimeError("Invalid Core archive")
                    if args.app_dir:
                        for row in manifest_doc["files"]:
                            with zcheck.open("VWA/" + row["path"]) as member:
                                if hashlib.file_digest(member, "sha256").hexdigest() != row["sha256"]:
                                    raise RuntimeError("Core archive differs from --app-dir")
                    if "VWA/app-manifest.json" in names and zcheck.read("VWA/app-manifest.json") != app_manifest_path.read_bytes():
                        raise RuntimeError("Embedded Core manifest mismatch")
                if "VWA/app-manifest.json" not in names and "app-manifest.json" not in names:
                    with zipfile.ZipFile(core_zip, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zappend:
                        zappend.write(app_manifest_path, "VWA/app-manifest.json")

            if args.mode == "native":
                prog_zip = assets_dir / "VWA-Program-Update.zip"
                if prog_zip.exists():
                    prog_zip.unlink()
                prog_record = build_app_update.build(
                    prog_zip,
                    previous_inventory=args.previous_inventory,
                    runtime_id=manifest_doc["runtime_id"],
                    app_dir=app_dir,
                )
                _write_json(release_dir / "program-update.json", prog_record)
                data["program_update"] = prog_record

                delta_records = []
                for base_m in (getattr(args, "base_app_manifest", None) or []):
                    base_doc = _load_json(Path(base_m))
                    from_ver = str(base_doc.get("version") or "").strip()
                    if not from_ver or from_ver == version:
                        continue
                    delta_out = assets_dir / f"VWA-Delta-{from_ver}-to-{version}.zip"
                    delta_records.append(build_delta.build_delta(base_m, app_manifest_path, app_dir, delta_out))
                data["deltas"] = delta_records
            else:
                data["deltas"] = []
        else:
            if not args.full_package_required:
                prog_zip = assets_dir / "VWA-Program-Update.zip"
                if prog_zip.exists():
                    prog_zip.unlink()
                prev_inv = args.previous_inventory
                if prev_inv is None and args.mode == "hotfix":
                    prev_inv = _previous_inventory(base_release_dir, release_dir)
                prog_record = build_app_update.build(prog_zip, previous_inventory=prev_inv)
                _write_json(release_dir / "program-update.json", prog_record)
                data["program_update"] = prog_record

            if args.mode == "hotfix":
                assert base_release_dir is not None and prog_record is not None
                variants_to_derive = ["full"] if args.rebuild_core else ["core", "full"]
                for var in variants_to_derive:
                    base_meta_path = base_release_dir / "assets" / f"portable-metadata-{var}.json"
                    base_meta = _load_json(base_meta_path)
                    eff_base_ver = str(base_meta.get("base_version") or base_meta.get("version") or base_version)
                    derived = build_update_catalog.derive_overlay_portable_metadata(
                        base_meta,
                        target_version=version,
                        base_version=eff_base_ver,
                        program_update=prog_record,
                        variant=var,
                    )
                    _write_json(assets_dir / f"portable-metadata-{var}.json", derived)
                if args.rebuild_core:
                    base_core_zip = base_release_dir / "assets" / "VWA-Windows-x64-Core.zip"
                    cmd = [
                        sys.executable, "-B", str(ROOT / "tools" / "build_portable.py"), "--runtime-dir", str(runtime_dir),
                        "--variant", "core",
                        "--output", str(assets_dir / "VWA-Windows-x64-Core.zip"),
                        "--portable-metadata", str(assets_dir / "portable-metadata-core.json"),
                        "--user-test-confirmed",
                    ]
                    if base_core_zip.is_file():
                        cmd.extend(["--base-zip", str(base_core_zip), "--base-sha256", _sha256_file(base_core_zip)])
                    _run(cmd)
            else:
                shutil.copyfile(ROOT / "tools" / "Merge-PortableParts.ps1", assets_dir / "Merge-PortableParts.ps1")
                for var, extra in (("core", []), ("full", ["--split-mib", "1900"])):
                    out_name = "VWA-Windows-x64-Core.zip" if var == "core" else "VWA-Windows-x64.zip"
                    cmd = [
                        sys.executable, "-B", str(ROOT / "tools" / "build_portable.py"), "--runtime-dir", str(runtime_dir),
                        "--variant", var,
                        "--output", str(assets_dir / out_name),
                        "--portable-metadata", str(assets_dir / f"portable-metadata-{var}.json"),
                        "--user-test-confirmed",
                        *extra,
                    ]
                    if base_release_dir and (base_release_dir / "assets" / out_name).is_file():
                        bz = base_release_dir / "assets" / out_name
                        cmd.extend(["--base-zip", str(bz), "--base-sha256", _sha256_file(bz)])
                    _run(cmd)
        mark("build")

    # 3. ms_stage1
    if "ms_stage1" not in done and STAGES.index("ms_stage1") <= through_idx:
        payloads = _discover_stage1_payloads(assets_dir, plan)
        stage_dir = release_dir / ".ms_stage_payload"
        if stage_dir.exists():
            shutil.rmtree(stage_dir)
        stage_dir.mkdir(parents=True)
        for name in payloads:
            os.link(assets_dir / name, stage_dir / name)
        _run([
            sys.executable, "-B", str(ROOT / "tools" / "modelscope_direct_cli.py"),
            ms_packages, "auto", "auto", "upload", MS_REPO, str(stage_dir), f"v{version}",
            "--repo-type", "dataset", "--commit-message", f"Release VWA v{version} stage 1 binary payloads",
        ], env=net_env)

        api = f"https://www.modelscope.cn/api/v1/datasets/{MS_REPO}/repo/tree?Revision=master&Root=v{version}"
        with urllib.request.urlopen(urllib.request.Request(api, headers=UA), timeout=30) as resp:
            files = json.loads(resp.read().decode("utf-8"))["Data"]["Files"]
        by_name = {f["Name"]: f for f in files}
        revs = sorted({by_name[n]["Revision"] for n in payloads if n in by_name})
        if set(payloads) - by_name.keys() or len(revs) != 1 or not re.fullmatch("[0-9a-fA-F]{40}", revs[0]):
            raise RuntimeError(f"Expected single 40-char rev_payload for {payloads}, got {revs}")
        rev_payload = revs[0]
        base_url = f"https://www.modelscope.cn/datasets/{MS_REPO}/resolve/{rev_payload}/v{version}"
        for name in payloads:
            local_path = assets_dir / name
            size = local_path.stat().st_size
            url = f"{base_url}/{name}"
            if size <= 16 * 1024 * 1024:
                with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                    body = r.read()
                if hashlib.sha256(body).hexdigest() != _sha256_file(local_path):
                    raise RuntimeError(f"Stage 1 anonymous SHA mismatch: {name}")
            else:
                for rng in ("bytes=0-1023", f"bytes={size - 1024}-{size - 1}"):
                    req = urllib.request.Request(url, headers={**UA, "Range": rng})
                    with urllib.request.urlopen(req, timeout=30) as r:
                        if r.status != 206 or len(r.read()) != 1024:
                            raise RuntimeError(f"Stage 1 anonymous Range 206 failed: {name} {rng}")
        data["rev_payload"] = rev_payload
        data["stage1_payloads"] = payloads
        mark("ms_stage1")

    # 4. catalog_and_gates
    if "catalog_and_gates" not in done and STAGES.index("catalog_and_gates") <= through_idx:
        rev_payload = data["rev_payload"]
        target_base = f"https://www.modelscope.cn/datasets/{MS_REPO}/resolve/{rev_payload}/v{version}"
        mirror_bases = [{"id": "modelscope", "base_url": target_base, "priority": 10, "region": "cn"}]
        _write_json(release_dir / "mirror-bases.json", mirror_bases)

        channels_path = release_dir / "channels.json"
        if not channels_path.is_file() and base_release_dir and (base_release_dir / "channels.json").is_file():
            shutil.copyfile(base_release_dir / "channels.json", channels_path)
        _merge_live_channels(channels_path, channel)

        if args.mode in ("cutover", "native"):
            setup_exe = assets_dir / f"VWA-Setup-{version}-x64.exe"
            core_zip = assets_dir / build_portable.core_archive_name(version)
            app_manifest_path = assets_dir / "app-manifest.json"
            pack_manifest_path = assets_dir / "pack-manifest.json"
            prog_json = release_dir / "program-update.json"
            v2_doc = {
                "schema": 2,
                "product": "Transilent.VWA",
                "platform": "windows-x64",
                "layout_schema": 2,
                "minimum_engine": version,
                "minimum_inplace_version": str(args.min_inplace_version or "4.3.0"),
                "setup": _asset_summary(setup_exe),
                "app_manifest": _asset_summary(app_manifest_path),
                "core_archive": _asset_summary(core_zip),
                "program_update": _load_json(prog_json) if prog_json.is_file() else None,
                "deltas": list(data.get("deltas") or []),
                "pack_catalog": _asset_summary(pack_manifest_path) if pack_manifest_path.is_file() else None,
            }
            cutover_notice = (
                f"VWA v{version} 采用全新分离布局与签名差量更新架构。"
                f"请在打开的魔搭镜像页进入 v{version} 文件夹（或前往 GitHub Release 页）下载 VWA-Setup-{version}-x64.exe，"
                f"安装时选择原安装目录即可自动复用已下载模型、工程与设置。"
            )
            build_update_catalog.build(
                assets_dir,
                version,
                program_update=None,
                notes=args.notes or f"VWA v{version}",
                mirror_bases=mirror_bases,
                channel=channel,
                channels_manifest=channels_path,
                min_inplace_version=str(args.min_inplace_version or "4.3.0"),
                full_package_required=True,
                full_package_notice=cutover_notice,
                v2=v2_doc,
            )
            signing_key = _resolve_signing_key(args, maint_root, paths_cfg)
            signing_key_id = str(getattr(args, "signing_key_id", "vwa-release-01") or "vwa-release-01").strip()
            release_assets_path = assets_dir / "release-assets.json"
            sig_path = assets_dir / "release-assets.json.sig"
            release_signing.sign_file_with_dotnet(
                release_assets_path, signing_key, key_id=signing_key_id, output_path=sig_path,
            )
            release_signing.verify_signature_document(
                release_assets_path.read_bytes(), sig_path.read_bytes(), root=ROOT,
            )
            sbom_path = assets_dir / "sbom.cdx.json"
            _write_json(sbom_path, generate_sbom.build_sbom(ROOT))
            upload_assets = sorted(
                set(data["stage1_payloads"])
                | {"release-assets.json", "release-assets.json.sig", "sbom.cdx.json"}
            )
            sum_lines = []
            manifest_rows = []
            for name in upload_assets:
                p = assets_dir / name
                h = _sha256_file(p)
                sum_lines.append(f"{h}  {name}")
                manifest_rows.append({"name": name, "bytes": p.stat().st_size, "sha256": h})
            sha_path = assets_dir / "SHA256SUMS.txt"
            sha_path.write_text("\n".join(sum_lines) + "\n", encoding="utf-8", newline="\n")
            manifest_rows.append({"name": "SHA256SUMS.txt", "bytes": sha_path.stat().st_size, "sha256": _sha256_file(sha_path)})
            _write_json(release_dir / "UPLOAD_MANIFEST.json", {"tag": f"v{version}", "mode": args.mode, "protocol": 2, "rev_payload": rev_payload, "assets": manifest_rows})
            verified = release_gate.verify_release_artifacts(assets_dir, channel=channel)
            if not verified["ok"]:
                raise RuntimeError(f"Release artifacts failed: {verified['errors']}")
            data["gate_b"] = _verify_gate_b_setup_routing(
                assets_dir=assets_dir, version=version, expected_target_base=target_base, expected_base_url_for_parts={})
            mark("catalog_and_gates")
        else:
            prog_json = release_dir / "program-update.json"
            build_update_catalog.build(
                assets_dir,
                version,
                program_update=_load_json(prog_json) if prog_json.is_file() else None,
                notes=args.notes or f"VWA v{version}",
                mirror_bases=mirror_bases,
                channel=channel,
                channels_manifest=channels_path,
                min_inplace_version=args.min_inplace_version or "4.0.0",
                full_package_required=args.full_package_required,
            )
            build_update_catalog.stamp_mirrors(
                assets_dir,
                version,
                mirror_bases,
                channels_manifest=channels_path,
                channel=channel,
            )

            # Write clean SHA256SUMS.txt covering ONLY exact release upload assets (never unsplit 5 GB Full ZIP)
            upload_assets = sorted(set(data["stage1_payloads"]) | {"portable-metadata-core.json", "portable-metadata-full.json", "release-assets.json"})
            sum_lines = []
            manifest_rows = []
            for name in upload_assets:
                p = assets_dir / name
                h = _sha256_file(p)
                sum_lines.append(f"{h}  {name}")
                manifest_rows.append({"name": name, "bytes": p.stat().st_size, "sha256": h})
            sha_path = assets_dir / "SHA256SUMS.txt"
            sha_path.write_text("\n".join(sum_lines) + "\n", encoding="utf-8")
            manifest_rows.append({"name": "SHA256SUMS.txt", "bytes": sha_path.stat().st_size, "sha256": _sha256_file(sha_path)})
            _write_json(release_dir / "UPLOAD_MANIFEST.json", {"tag": f"v{version}", "mode": args.mode, "rev_payload": rev_payload, "assets": manifest_rows})

            # Gate A (in-app hotfix routing)
            if not args.full_package_required and base_version:
                data["gate_a"] = _verify_gate_a_inapp_hotfix(
                    assets_dir=assets_dir, version=version, base_version=base_version, expected_base_url=target_base
                )

            # Gate B (VWA-Setup real reflection routing for Core, Full, and OverlayUpdate)
            expected_part_bases = {}
            for var in ("core", "full"):
                mp = assets_dir / f"portable-metadata-{var}.json"
                if mp.is_file():
                    meta = _load_json(mp)
                    if meta.get("base_mirror_bases"):
                        expected_part_bases[var] = meta["base_mirror_bases"][0]["base_url"]
                    else:
                        expected_part_bases[var] = target_base
            data["gate_b"] = _verify_gate_b_setup_routing(
                assets_dir=assets_dir, version=version, expected_target_base=target_base, expected_base_url_for_parts=expected_part_bases
            )
            mark("catalog_and_gates")

    # 5. ms_stage2
    if "ms_stage2" not in done and STAGES.index("ms_stage2") <= through_idx:
        stage_dir = release_dir / ".ms_stage_meta"
        if stage_dir.exists():
            shutil.rmtree(stage_dir)
        stage_dir.mkdir(parents=True)
        for name in plan["stage2_metadata"]:
            shutil.copyfile(assets_dir / name, stage_dir / name)
        _run([
            sys.executable, "-B", str(ROOT / "tools" / "modelscope_direct_cli.py"),
            ms_packages, "auto", "auto", "upload", MS_REPO, str(stage_dir), f"v{version}",
            "--repo-type", "dataset", "--commit-message", f"Release VWA v{version} stage 2 pinned mirror metadata",
        ], env=net_env)
        api = f"https://www.modelscope.cn/api/v1/datasets/{MS_REPO}/repo/tree?Revision=master&Root=v{version}"
        with urllib.request.urlopen(urllib.request.Request(api, headers=UA), timeout=30) as resp:
            files = json.loads(resp.read().decode("utf-8"))["Data"]["Files"]
        by_name = {f["Name"]: f.get("Revision") for f in files}
        rev_meta = _verify_metadata(assets_dir, version, plan["stage2_metadata"], by_name)
        _require_pin(release_dir, channel, version, rev_meta)
        if args.mode in ("native", "cutover"):
            data["gate_a"] = _verify_gate_a_v2(assets_dir, version, channel, rev_meta, data["rev_payload"])
        data["rev_meta"] = rev_meta
        receipt = {
            "tag": f"v{version}",
            "mode": args.mode,
            "repo": MS_REPO,
            "rev_payload": data["rev_payload"],
            "rev_meta": rev_meta,
            "files": by_name,
        }
        _write_json(release_dir / "MODELSCOPE-RECEIPT.json", receipt)
        mark("ms_stage2")

    # 6. gh_publish
    if "gh_publish" not in done and STAGES.index("gh_publish") <= through_idx:
        notes_file = _release_notes_file(release_dir, version, args.notes, args.notes_file, data)
        manifest = _load_json(release_dir / "UPLOAD_MANIFEST.json")
        upload_names = [row["name"] for row in manifest["assets"]]
        _run([
            gh_exe, "release", "create", f"v{version}",
            "--repo", REPO, "--target", data["commit_sha"],
            "--title", f"VWA v{version}", "--notes-file", str(notes_file), "--draft",
        ], env=net_env)
        for name in upload_names:
            _run([gh_exe, "release", "upload", f"v{version}", str(assets_dir / name), "--repo", REPO], env=net_env)
        view = json.loads(_run([gh_exe, "release", "view", f"v{version}", "--repo", REPO, "--json", "assets"], env=net_env, capture=True).stdout)
        _verify_draft(manifest, view)
        edit_cmd = [gh_exe, "release", "edit", f"v{version}", "--repo", REPO, "--draft=false"]
        edit_cmd.append("--latest" if channel == "stable" else "--prerelease")
        _run(edit_cmd, env=net_env)
        mark("gh_publish")

    # 7. sync_channels
    if "sync_channels" not in done and STAGES.index("sync_channels") <= through_idx:
        rev_meta = data.get("rev_meta")
        receipt_path = release_dir / "MODELSCOPE-RECEIPT.json"
        if not rev_meta and receipt_path.is_file():
            rev_meta = _load_json(receipt_path).get("rev_meta")
        _require_pin(release_dir, channel, version, rev_meta)
        _merge_live_channels(release_dir / "channels.json", channel)
        _sync_ms_channels(release_dir / "channels.json", ms_packages, net_env,
                          f"Update channels.json {channel} to VWA v{version}")
        _run([gh_exe, "release", "upload", "channels", str(release_dir / "channels.json"),
              "--clobber", "--repo", REPO], env=net_env)
        mark("sync_channels")

    # 8. live_verify
    if "live_verify" not in done and STAGES.index("live_verify") <= through_idx:
        _verify_live_channels((release_dir / "channels.json").read_bytes())
        if args.mode in ("native", "cutover"):
            data["live_v2"] = _verify_gate_a_v2(
                assets_dir, version, channel, data["rev_meta"], data["rev_payload"], live=True)
        elif not args.full_package_required and base_version:
            from vwa.app import updater
            with tempfile.TemporaryDirectory(prefix="vwa-live-", ignore_cleanup_errors=True) as tmp:
                sim = Path(tmp) / "sim"
                (sim / "dependencies").mkdir(parents=True)
                (sim / "version.json").write_text(
                    _simulation_version(ROOT, base_version, channel), encoding="utf-8",
                )
                shutil.copyfile(ROOT / "dependencies" / "manifest.json", sim / "dependencies" / "manifest.json")
                with patch.object(updater, "ROOT", sim):
                    res = updater.check_release(source="auto", channel=channel)
                if not res.get("available") or res.get("version") != version or not res.get("update"):
                    raise RuntimeError(f"Live check_release failed for {base_version} -> {version}: {res}")
        mark("live_verify")

    # 9. finalize
    if "finalize" not in done and STAGES.index("finalize") <= through_idx:
        if args.update_winget:
            _finalize_winget(release_dir, version)
        for tmp_dir in (".ms_stage_payload", ".ms_stage_meta", ".ms_stage_channels"):
            p = release_dir / tmp_dir
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)
        for part in assets_dir.glob("VWA-Windows-x64.zip.[0-9][0-9][0-9]"):
            part.unlink(missing_ok=True)
        paths_file = maint_root / "workspace" / "paths.json"
        if paths_file.is_file():
            cfg = _load_json(paths_file)
            if channel == "stable":
                cfg["last_release"] = f"v{version}"
            else:
                cfg["last_prerelease"] = f"v{version}"
            cfg["release_directory"] = f"../outputs/releases/v{version}"
            _write_json(paths_file, cfg)
        mark("finalize")

    return {"ok": True, "version": version, "mode": args.mode, "completed_stages": state["completed_stages"], "release_dir": str(release_dir)}


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--version", required=True, help="Target release SemVer (e.g. 4.3.0)")
    cli.add_argument("--mode", choices=("cutover", "native", "hotfix", "full"), default="native",
                     help="cutover (v4.3.0), native (v4.3.1+ Protocol v2), or legacy hotfix/full")
    cli.add_argument("--channel", choices=("stable", "beta"), default=None)
    cli.add_argument("--base-release-dir", type=Path, default=None, help="Base release dir for hotfix overlay or --base-zip reuse")
    cli.add_argument("--base-version", default=None, help="Explicit base SemVer for hotfix overlay (inferred from base-release-dir if omitted)")
    cli.add_argument("--base-app-manifest", type=Path, action="append", default=[],
                     help="Previous release app-manifest.json(s) for generating Protocol v2 deltas in native mode")
    cli.add_argument("--runtime-dir", type=Path)
    cli.add_argument("--core-archive", type=Path)
    cli.add_argument("--app-dir", type=Path, default=None, help="Optional staged app/ directory for app-manifest.json generation")
    cli.add_argument("--signing-key", type=Path, default=None, help="Private RSA XML key path (outside git) for release-assets.json.sig")
    cli.add_argument("--signing-key-id", default="vwa-release-01", help="Signing key_id declared in packaging/release-signing-keys.json")
    cli.add_argument("--previous-inventory", type=Path, default=None, help="Optional previous update-inventory.json for removed files")
    cli.add_argument("--rebuild-core", action="store_true", help="In hotfix mode, also rebuild standalone VWA-Windows-x64-Core.zip")
    cli.add_argument("--full-package-required", action="store_true")
    cli.add_argument("--min-inplace-version")
    cli.add_argument("--notes", default="")
    cli.add_argument("--notes-file", type=Path, help="Use an existing GitHub release notes file verbatim")
    cli.add_argument("--release-dir", type=Path, default=None)
    cli.add_argument("--maint-root", type=Path, default=Path(r"C:\vwa"))
    cli.add_argument("--ms-packages", type=Path, default=None)
    cli.add_argument("--through", choices=STAGES, default=None, help="Stop cleanly after the named stage")
    cli.add_argument("--skip-ci-check", action="store_true")
    cli.add_argument("--update-winget", action="store_true", help="Finalize the local Winget manifest from UPLOAD_MANIFEST.json")
    cli.add_argument("--dry-run", action="store_true")
    args = cli.parse_args(argv)
    result = run_orchestrator(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
