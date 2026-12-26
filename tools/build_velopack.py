"""Build the .NET 8 Velopack launcher (VWA.exe) and pack Setup / Portable / Delta releases."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_PROJECT = ROOT / "packaging" / "velopack-launcher" / "VwaLauncher.csproj"
DEFAULT_ICON = ROOT / "assets" / "app.ico"
VERSION_FILE = ROOT / "packaging" / "version.json"


def read_version_meta(version_file: Path = VERSION_FILE) -> dict:
    data = json.loads(Path(version_file).read_text(encoding="utf-8-sig"))
    ver = str(data.get("version") or "").strip().removeprefix("v")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", ver):
        raise ValueError(f"Invalid version in {version_file}: {ver!r}")
    ch = str(data.get("channel") or ("beta" if "-" in ver else "stable")).strip().lower()
    if ch not in ("stable", "beta"):
        ch = "beta" if "-" in ver else "stable"
    return {**data, "version": ver, "channel": ch}


def assembly_version(version: str) -> str:
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?", version)
    if not m:
        raise ValueError(f"Invalid version: {version!r}")
    return f"{m.group(1)}.{m.group(2)}.{m.group(3)}.0"


def _maintenance_tool_candidates(tool_name: str) -> list[Path]:
    """Discover optional local .NET/vpk tooling via paths.json or sibling work caches without hardcoded dates."""
    found: list[Path] = []
    maint_root = ROOT.parent.parent
    paths_json = maint_root / "workspace" / "paths.json"
    if paths_json.is_file():
        try:
            cfg = json.loads(paths_json.read_text(encoding="utf-8-sig"))
            for key in (tool_name, f"{tool_name}_exe"):
                raw = cfg.get(key)
                if isinstance(raw, str) and raw.strip():
                    found.append(Path(raw.strip()))
        except (OSError, ValueError):
            pass
    work_dir = maint_root / "work"
    if work_dir.is_dir():
        patterns = ("*/.dotnet/dotnet.exe", "*/dotnet8/dotnet.exe") if tool_name == "dotnet" else ("*/.tools/vpk.exe",)
        for pattern in patterns:
            for hit in sorted(work_dir.glob(pattern)):
                found.append(hit)
    return found


def find_dotnet() -> Path:
    for env_key in ("VWA_DOTNET_EXE", "DOTNET_EXE"):
        val = (os.environ.get(env_key) or "").strip()
        if val and Path(val).is_file():
            return Path(val).resolve()
    candidates = [
        *_maintenance_tool_candidates("dotnet"),
        shutil.which("dotnet"),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "dotnet" / "dotnet.exe",
        Path.home() / ".dotnet" / "dotnet.exe",
    ]
    for cand in candidates:
        if not cand:
            continue
        path = Path(cand).resolve()
        if path.is_file() and (path.parent / "sdk").is_dir():
            return path
    raise FileNotFoundError("未找到 .NET 8 SDK (dotnet.exe)，请设置 VWA_DOTNET_EXE 或安装 .NET 8 SDK。")


def find_vpk() -> Path:
    val = (os.environ.get("VWA_VPK_EXE") or "").strip()
    if val and Path(val).is_file():
        return Path(val).resolve()
    candidates = [
        shutil.which("vpk"),
        *_maintenance_tool_candidates("vpk"),
        Path.home() / ".dotnet" / "tools" / "vpk.exe",
    ]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return Path(cand).resolve()
    raise FileNotFoundError("未找到 Velopack CLI (vpk.exe)，请设置 VWA_VPK_EXE 或运行 dotnet tool install -g vpk。")


def build_immutable_feed_metadata(feed_file: Path, *, commit_sha: str, channel: str) -> dict:
    """Build immutable ModelScope Velopack feed metadata pinned to a 40-char commit hash."""
    sha = str(commit_sha or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        raise ValueError(f"ModelScope commit SHA must be 40 hex chars, got: {commit_sha!r}")
    ch = "beta" if str(channel or "").strip().lower() in ("beta", "prerelease") else "stable"
    feed = json.loads(Path(feed_file).read_text(encoding="utf-8-sig"))
    return {
        "schema_version": 1,
        "channel": ch,
        "modelscope_commit": sha,
        "feed_bases": [
            f"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{sha}/velopack/{ch}",
            f"https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/download/velopack-{ch}",
        ],
        "assets": [
            {
                "file_name": row.get("FileName", ""),
                "sha256": row.get("SHA256", ""),
                "size": row.get("Size", 0),
                "type": row.get("Type", ""),
                "version": row.get("Version", ""),
            }
            for row in feed.get("Assets", [])
            if isinstance(row, dict)
        ],
    }


def publish_launcher(
    output_dir: Path,
    *,
    version: str,
    dotnet: Path | None = None,
    project: Path = LAUNCHER_PROJECT,
) -> Path:
    dotnet_exe = dotnet or find_dotnet()
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    asm_ver = assembly_version(version)
    import tempfile
    with tempfile.TemporaryDirectory(prefix="vwa-launcher-obj-", ignore_cleanup_errors=True) as tmp_build:
        obj_dir = str((Path(tmp_build) / "obj").resolve()) + os.sep
        bin_dir = str((Path(tmp_build) / "bin").resolve()) + os.sep
        cmd = [
            str(dotnet_exe),
            "publish",
            str(project),
            "-c", "Release",
            "-r", "win-x64",
            "--self-contained", "true",
            "-o", str(out),
            f"-p:BaseIntermediateOutputPath={obj_dir}",
            f"-p:BaseOutputPath={bin_dir}",
            f"-p:Version={version}",
            f"-p:AssemblyVersion={asm_ver}",
            f"-p:FileVersion={asm_ver}",
        ]
        subprocess.run(cmd, check=True)
    exe = out / "VWA.exe"
    if not exe.is_file():
        raise FileNotFoundError(f"Expected launcher output missing: {exe}")
    return exe


def pack_velopack_release(
    pack_dir: Path,
    output_dir: Path,
    *,
    version: str,
    channel: str,
    pack_id: str = "VWA",
    pack_title: str = "Vocaloid Workflow Assistant",
    pack_authors: str = "Transilent",
    icon: Path = DEFAULT_ICON,
    release_notes: Path | None = None,
    vpk: Path | None = None,
    dotnet: Path | None = None,
) -> dict:
    """Invoke vpk pack to emit Setup.exe, Portable.zip, full/delta .nupkg, and releases.<channel>.json."""
    vpk_exe = vpk or find_vpk()
    dotnet_exe = dotnet or find_dotnet()
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["DOTNET_ROOT"] = str(dotnet_exe.parent)
    env["PATH"] = str(dotnet_exe.parent) + os.pathsep + env.get("PATH", "")

    cmd = [
        str(vpk_exe),
        "pack",
        "--packId", pack_id,
        "--packVersion", version,
        "--packDir", str(Path(pack_dir).resolve()),
        "--mainExe", "VWA.exe",
        "--packTitle", pack_title,
        "--packAuthors", pack_authors,
        "--runtime", "win-x64",
        "--channel", channel,
        "--outputDir", str(out),
    ]
    if icon and Path(icon).is_file():
        cmd.extend(["--icon", str(Path(icon).resolve())])
    if release_notes and Path(release_notes).is_file():
        cmd.extend(["--releaseNotes", str(Path(release_notes).resolve())])

    subprocess.run(cmd, env=env, check=True)

    feed_file = out / f"releases.{channel}.json"
    if not feed_file.is_file():
        raise FileNotFoundError(f"Velopack feed file not generated: {feed_file}")
    feed = json.loads(feed_file.read_text(encoding="utf-8-sig"))
    return {
        "version": version,
        "channel": channel,
        "output_dir": str(out),
        "feed_file": str(feed_file),
        "assets": [row.get("FileName") for row in feed.get("Assets", []) if isinstance(row, dict)],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pub = sub.add_parser("launcher", help="Publish .NET 8 VWA.exe launcher")
    p_pub.add_argument("--out", type=Path, required=True)
    p_pub.add_argument("--version", default="")

    p_pack = sub.add_parser("pack", help="Pack staged directory with vpk")
    p_pack.add_argument("--pack-dir", type=Path, required=True)
    p_pack.add_argument("--out", type=Path, required=True)
    p_pack.add_argument("--version", default="")
    p_pack.add_argument("--channel", default="")
    p_pack.add_argument("--notes", type=Path, default=None)

    args = parser.parse_args(argv)
    meta = read_version_meta()
    version = args.version or meta["version"]

    if args.cmd == "launcher":
        exe = publish_launcher(args.out, version=version)
        print(json.dumps({"ok": True, "launcher": str(exe), "version": version}, ensure_ascii=False))
        return 0

    channel = args.channel or meta["channel"]
    result = pack_velopack_release(
        args.pack_dir,
        args.out,
        version=version,
        channel=channel,
        release_notes=args.notes,
    )
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
