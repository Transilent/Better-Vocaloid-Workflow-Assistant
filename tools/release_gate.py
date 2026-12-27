"""Single-command VWA release preflight, version sync, and post-build/mirror verification gate."""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_velopack
from tools.verify_source_layout import verify as verify_source_layout
from vwa.app import component_catalog

_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
_COMMIT40 = re.compile(r"/resolve/[0-9a-f]{40}/")


def _semver_to_pep440(ver: str) -> str:
    m = _SEMVER.fullmatch(ver)
    if not m:
        return ver
    base = f"{m.group(1)}.{m.group(2)}.{m.group(3)}"
    pre = m.group(4)
    if not pre:
        return base
    pre_m = re.fullmatch(r"(alpha|beta|rc)[.-]?(\d+)", pre, flags=re.IGNORECASE)
    if pre_m:
        tag = {"alpha": "a", "beta": "b", "rc": "rc"}[pre_m.group(1).lower()]
        return f"{base}{tag}{pre_m.group(2)}"
    return base


WINGET = "packaging/winget/Transilent.VWA.yaml"
WINGET_INSTALLER = "packaging/winget/Transilent.VWA.installer.yaml"
WINGET_LOCALE_EN = "packaging/winget/Transilent.VWA.locale.en-US.yaml"
WINGET_LOCALE_ZH = "packaging/winget/Transilent.VWA.locale.zh-CN.yaml"
WINGET_FILES = (WINGET, WINGET_INSTALLER, WINGET_LOCALE_EN, WINGET_LOCALE_ZH)
_WINGET_REPO = "https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant"


def update_winget(root: Path, version: str, sha256: str | None = None) -> list[str]:
    if sha256 is not None and not re.fullmatch("[0-9a-fA-F]{64}", sha256):
        raise ValueError("Invalid Winget installer SHA-256")
    installer_fields = {
        "PackageVersion": version,
        "DisplayVersion": version,
        "InstallerUrl": f"{_WINGET_REPO}/releases/download/v{version}/VWA-Setup-{version}-x64.exe",
    }
    if sha256 is not None:
        installer_fields["InstallerSha256"] = sha256.upper()
    notes_url = f"{_WINGET_REPO}/releases/tag/v{version}"
    targets = (
        (WINGET, {"PackageVersion": version}),
        (WINGET_INSTALLER, installer_fields),
        (WINGET_LOCALE_EN, {"PackageVersion": version, "ReleaseNotesUrl": notes_url}),
        (WINGET_LOCALE_ZH, {"PackageVersion": version, "ReleaseNotesUrl": notes_url}),
    )
    updated: list[str] = []
    for rel, fields in targets:
        path = root / rel
        text = path.read_text(encoding="utf-8")
        for key, value in fields.items():
            text, count = re.subn(rf"(?m)^([ ]*(?:-[ ]+)?{key}: ).*$", lambda m: m[1] + value, text)
            if count != 1:
                raise ValueError(f"Expected one Winget {key} field in {rel}")
        path.write_text(text, encoding="utf-8", newline="\n")
        updated.append(rel)
    return updated


def sync_version_metadata(version: str, *, channel: str | None = None, root: Path = ROOT) -> dict:
    """Synchronize version across packaging files and root pyproject.toml."""
    ver = version.strip().removeprefix("v")
    m = _SEMVER.fullmatch(ver)
    if not m:
        raise ValueError(f"Invalid SemVer: {version!r}")
    eff_channel = channel or ("beta" if m.group(4) else "stable")
    if eff_channel not in ("stable", "beta"):
        raise ValueError(f"Invalid channel: {eff_channel!r}")
    if eff_channel == "stable" and m.group(4):
        raise ValueError(f"Stable channel cannot carry prerelease version {ver!r}")
    asm_ver = f"{m.group(1)}.{m.group(2)}.{m.group(3)}.0"

    updated: list[str] = []

    # 1. packaging/version.json
    ver_path = root / "packaging" / "version.json"
    ver_doc = json.loads(ver_path.read_text(encoding="utf-8-sig"))
    ver_doc["version"] = ver
    ver_doc["channel"] = eff_channel
    ver_path.write_text(json.dumps(ver_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    updated.append("packaging/version.json")

    # 2. packaging/migration-rules.json
    rules_path = root / "packaging" / "migration-rules.json"
    if rules_path.is_file():
        rules_doc = json.loads(rules_path.read_text(encoding="utf-8-sig"))
        if isinstance(rules_doc.get("v3_to_v4"), dict):
            rules_doc["v3_to_v4"]["target_version"] = ver
            rules_path.write_text(json.dumps(rules_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
            updated.append("packaging/migration-rules.json")

    # 3. packaging/MigrationRules.cs
    cs_path = root / "packaging" / "MigrationRules.cs"
    if cs_path.is_file():
        cs_text = cs_path.read_text(encoding="utf-8")
        new_cs = re.sub(
            r'AssemblyInformationalVersion\("[^"]+"\)',
            f'AssemblyInformationalVersion("{ver}")',
            cs_text,
        )
        new_cs = re.sub(
            r'AssemblyVersion\("[^"]+"\)',
            f'AssemblyVersion("{asm_ver}")',
            new_cs,
        )
        new_cs = re.sub(
            r'AssemblyFileVersion\("[^"]+"\)',
            f'AssemblyFileVersion("{asm_ver}")',
            new_cs,
        )
        if new_cs != cs_text:
            cs_path.write_text(new_cs, encoding="utf-8")
            updated.append("packaging/MigrationRules.cs")

    # 4. packaging/Directory.Build.props (MSBuild single source of truth)
    props_path = root / "packaging" / "Directory.Build.props"
    if props_path.is_file():
        props_text = props_path.read_text(encoding="utf-8")
        new_props = re.sub(
            r'(<VwaVersion[^>]*>)[^<]+(</VwaVersion>)',
            rf"\g<1>{ver}\g<2>",
            props_text,
        )
        new_props = re.sub(
            r'(<VwaAssemblyVersion[^>]*>)[^<]+(</VwaAssemblyVersion>)',
            rf"\g<1>{asm_ver}\g<2>",
            new_props,
        )
        if new_props != props_text:
            props_path.write_text(new_props, encoding="utf-8")
            updated.append("packaging/Directory.Build.props")

    # 5. packaging/velopack-launcher/VwaLauncher.csproj
    csproj_path = root / "packaging" / "velopack-launcher" / "VwaLauncher.csproj"
    if csproj_path.is_file():
        proj_text = csproj_path.read_text(encoding="utf-8")
        new_proj = re.sub(r"<Version>[^<]+</Version>", f"<Version>{ver}</Version>", proj_text)
        new_proj = re.sub(r"<AssemblyVersion>[^<]+</AssemblyVersion>", f"<AssemblyVersion>{asm_ver}</AssemblyVersion>", new_proj)
        new_proj = re.sub(r"<FileVersion>[^<]+</FileVersion>", f"<FileVersion>{asm_ver}</FileVersion>", new_proj)
        if new_proj != proj_text:
            csproj_path.write_text(new_proj, encoding="utf-8")
            updated.append("packaging/velopack-launcher/VwaLauncher.csproj")

    # 6. Root pyproject.toml (PEP 440)
    pyproj_path = root / "pyproject.toml"
    if pyproj_path.is_file():
        pep_ver = _semver_to_pep440(ver)
        pyproj_text = pyproj_path.read_text(encoding="utf-8")
        new_pyproj = re.sub(
            r'(?m)^version\s*=\s*"[^"]+"',
            f'version = "{pep_ver}"',
            pyproj_text,
            count=1,
        )
        if new_pyproj != pyproj_text:
            pyproj_path.write_text(new_pyproj, encoding="utf-8", newline="\n")
            updated.append("pyproject.toml")

    updated.extend(update_winget(root, ver))
    return {"version": ver, "channel": eff_channel, "assembly_version": asm_ver, "updated": updated}


def check_version_sync(root: Path = ROOT) -> dict:
    ver_doc = json.loads((root / "packaging" / "version.json").read_text(encoding="utf-8-sig"))
    ver = str(ver_doc.get("version") or "").strip()
    ch = str(ver_doc.get("channel") or "").strip().lower()
    errors: list[str] = []
    m = _SEMVER.fullmatch(ver)
    if not m:
        errors.append(f"Invalid version in packaging/version.json: {ver!r}")
    elif m.group(4) and ch != "beta":
        errors.append(f"Prerelease version {ver} must declare channel='beta', got {ch!r}")
    elif not m.group(4) and ch != "stable":
        errors.append(f"Stable version {ver} must declare channel='stable', got {ch!r}")

    rules_path = root / "packaging" / "migration-rules.json"
    if rules_path.is_file():
        rules = json.loads(rules_path.read_text(encoding="utf-8-sig"))
        target = (rules.get("v3_to_v4") or {}).get("target_version")
        if target != ver:
            errors.append(f"packaging/migration-rules.json target_version={target!r} != version.json {ver!r}")

    cs_path = root / "packaging" / "MigrationRules.cs"
    if cs_path.is_file():
        cs_text = cs_path.read_text(encoding="utf-8")
        if f'AssemblyInformationalVersion("{ver}")' not in cs_text:
            errors.append(f"packaging/MigrationRules.cs missing AssemblyInformationalVersion({ver!r})")

    csproj_path = root / "packaging" / "velopack-launcher" / "VwaLauncher.csproj"
    if csproj_path.is_file():
        proj_text = csproj_path.read_text(encoding="utf-8")
        if f"<Version>{ver}</Version>" not in proj_text:
            errors.append(f"VwaLauncher.csproj <Version> != {ver!r}")

    props_path = root / "packaging" / "Directory.Build.props"
    if props_path.is_file():
        props_text = props_path.read_text(encoding="utf-8")
        if f">{ver}</VwaVersion>" not in props_text:
            errors.append(f"packaging/Directory.Build.props <VwaVersion> != {ver!r}")

    pyproj_path = root / "pyproject.toml"
    if pyproj_path.is_file():
        pep_ver = _semver_to_pep440(ver)
        pyproj_text = pyproj_path.read_text(encoding="utf-8")
        if f'version = "{pep_ver}"' not in pyproj_text:
            errors.append(f"pyproject.toml version != {pep_ver!r} (for {ver!r})")

    if (root / WINGET).is_file():
        expected_installer_url = f"{_WINGET_REPO}/releases/download/v{ver}/VWA-Setup-{ver}-x64.exe"
        expected_notes_url = f"{_WINGET_REPO}/releases/tag/v{ver}"
        for rel in WINGET_FILES:
            wp = root / rel
            if not wp.is_file():
                errors.append(f"Missing Winget manifest file: {rel}")
                continue
            wtext = wp.read_text(encoding="utf-8")
            if f"PackageVersion: {ver}" not in wtext:
                errors.append(f"{rel} PackageVersion != {ver!r}")
            if rel == WINGET_INSTALLER:
                if f"DisplayVersion: {ver}" not in wtext:
                    errors.append(f"{rel} DisplayVersion != {ver!r}")
                if f"InstallerUrl: {expected_installer_url}" not in wtext:
                    errors.append(f"{rel} InstallerUrl != {expected_installer_url!r}")
            elif rel in (WINGET_LOCALE_EN, WINGET_LOCALE_ZH):
                if f"ReleaseNotesUrl: {expected_notes_url}" not in wtext:
                    errors.append(f"{rel} ReleaseNotesUrl != {expected_notes_url!r}")

    try:
        project = tomllib.loads((root / "packaging/vwa-mcp/pyproject.toml").read_text(encoding="utf-8"))
        registry = json.loads((root / "server.json").read_text(encoding="utf-8"))
        tree = ast.parse((root / "src/vwa/mcp/server.py").read_text(encoding="utf-8"))
        info = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "SERVER_INFO" for t in node.targets))
        versions = (project["project"]["version"], registry["version"], info["version"],
                    next(p["version"] for p in registry["packages"] if p["identifier"] == "vwa-mcp"))
        if not versions[0] or len(set(versions)) != 1:
            errors.append(f"vwa-mcp version mismatch (project, registry, server, package): {versions}")
    except (OSError, ValueError, SyntaxError, StopIteration, KeyError, TypeError) as exc:
        errors.append(f"Cannot verify vwa-mcp version metadata: {exc!r}")

    return {"ok": not errors, "version": ver, "channel": ch, "errors": errors}


def _find_qmllint(root: Path) -> str | None:
    if explicit := os.environ.get("VWA_QMLLINT"):
        return explicit if Path(explicit).is_file() else None
    names = ("qmllint.exe", "qmllint", "pyside6-qmllint.exe", "pyside6-qmllint")
    folders = []
    for variable in ("VWA_TEST_QT6_ROOT", "QTDIR", "QT_ROOT_DIR"):
        if os.environ.get(variable):
            base = Path(os.environ[variable])
            folders.extend((base / "PySide6", base / "bin", base / "Scripts", base))
    spec = importlib.util.find_spec("PySide6")
    if spec and spec.origin:
        folders.append(Path(spec.origin).parent)
    python = Path(sys.executable).parent
    folders.extend((root / "runtime/qt6/PySide6", python, python / "Scripts",
                    python / "Lib/site-packages/PySide6", Path(sys.prefix) / "Lib/site-packages/PySide6"))
    for folder in folders:
        for name in names:
            if (folder / name).is_file():
                return str((folder / name).resolve())
    return next((path for name in names if (path := shutil.which(name))), None)


def _qml_lint_types(directory: Path):
    # Python registers these visual types at startup. Expose their Item base to
    # the static importer without shipping placeholder components in the app.
    modules = {
        "Vwa.AudioGraphs": {
            "ChorusWaveformItem": "ink viewport source",
            "ChorusGainWaveformItem": "ink viewport source",
            "ChorusGainCurveItem": "ink viewport source strokeInk",
            "MixdownWaveformItem": "ink viewport segment",
            "MixdownSpectrumItem": "ink viewport spectrum minFreq maxFreq floorDb beforeInk afterInk fillAlpha lineWidth",
            "PitchTimeGridItem": "ink viewport style",
            "EqResponseItem": "ink viewport points",
        },
        "Vwa.Tuning": {
            "TuningScorePaintItem": "scene paintColors",
            "TuningCurvePaintItem": "layers curveSource curveChannel curveRevision layerStyle projection",
        },
    }
    for module, types in modules.items():
        folder = directory.joinpath(*module.split("."))
        folder.mkdir(parents=True)
        lines = [f"module {module}"]
        for name, properties in types.items():
            lines.append(f"{name} 1.0 {name}.qml")
            body = "\n".join(f"    property var {key}" for key in properties.split())
            (folder / f"{name}.qml").write_text(f"import QtQuick\nItem {{\n{body}\n}}\n", encoding="utf-8")
        (folder / "qmldir").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _dynamic_qml_warning(path: Path, warning: dict) -> bool:
    if warning["type"] != "warning":
        return False
    if warning["id"] == "missing-property":
        # Never suppress unknown binding targets ("Could not find property").
        message = warning["message"]
        return (message.startswith("Member ") and message.endswith(('on type "QObject"', 'on type "QQuickItem"'))) or message in {
            'Member "theme" not found on type "QQuickMenu"',
            'Member "toFixed" not found on type "QJSPrimitiveValue"',
            'Member "availableWidth" not found on type "T.TextField"',
            'Member "availableHeight" not found on type "T.TextField"',
        }
    if path.name != "TuningPage.qml":
        return False
    # Qt infers Loader.item as QObject and loses the Action source parameter.
    line = path.read_text(encoding="utf-8").splitlines()[warning["line"] - 1].strip()
    return (warning["id"], line) in {
        ("incompatible-type", "readonly property Item roll: timelineLoader.item || emptyRoll"),
        ("incompatible-type", "readonly property Item arrangement: arrangementLoader.item"),
        ("signal-handler-parameters", "onTriggered: source => {"),
    }


def run_qml_lint(root: Path = ROOT, *, require_qml_lint: bool = False) -> dict:
    """Run the optional developer Qt linter without requiring it in portable runtimes."""
    executable = _find_qmllint(root)
    if not executable:
        return {"ok": not require_qml_lint, "skipped": True, "reason": "qmllint not installed"}
    qml_root = root / "src/quick_ui"
    files = sorted(qml_root.rglob("*.qml"))
    if not files:
        return {"ok": False, "error": "No QML files found"}
    try:
        diagnostics = []
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            _qml_lint_types(Path(tmp))
            # Dynamic bridge members are covered by verify_qml_bindings and the offscreen suite.
            command = [executable, "--ignore-settings", "--json", "-", "--unqualified", "disable",
                       "--Quick.layout-positioning", "info",
                       "-I", tmp, "-I", str(qml_root)]
            # Batch below the Windows command-line limit while sharing the import cache.
            for start in range(0, len(files), 64):
                batch = files[start:start + 64]
                proc = subprocess.run(
                    [*command, *map(str, batch)], cwd=str(root), capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=120,
                )
                try:
                    reports = json.loads(proc.stdout)["files"]
                except (ValueError, KeyError, TypeError):
                    reports = []
                # Syntax errors return -1 (unsigned on Windows) with a structured report.
                if len(reports) != len(batch) or proc.returncode not in (0, 1, -1, 0xFFFFFFFF):
                    diagnostics.append({"exit_code": proc.returncode, "output": (proc.stdout + proc.stderr).strip()})
                    continue
                for report in reports:
                    path = Path(report["filename"])
                    for warning in report["warnings"]:
                        if warning["type"] == "info" or _dynamic_qml_warning(path, warning):
                            continue
                        diagnostics.append({"file": str(path), "line": warning.get("line"), "output": warning["message"]})
        return {"ok": not diagnostics, "executable": executable, "files": len(files), "diagnostics": diagnostics}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "executable": executable, "error": str(exc)}


_SETUP_EXE_RE = re.compile(r"VWA-Setup-([0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?)-x64\.exe")
_RETIRED_DOC_TOKENS = (
    "VWA-Online-Installer-3.0.0",
    "VWA-Windows-x64-JPN.zip",
    "# VWA 3.0.",
    "Pedalboard 效果",
    "Optional Pedalboard",
)


def check_release_docs_parity(root: Path = ROOT) -> dict:
    """Verify packaged READMEs and root READMEs contain no retired 3.0 tokens or stale literal setup versions.

    Version-agnostic placeholders (e.g. ``VWA 4.x``, ``VWA-Setup-<version>-x64.exe``, ``releases/latest``)
    are explicitly allowed so patch releases do not churn documentation files.
    """
    ver_doc = json.loads((root / "packaging" / "version.json").read_text(encoding="utf-8-sig"))
    ver = str(ver_doc.get("version") or "").strip()
    errors: list[str] = []
    checked: list[str] = []

    for rel in ("README.zh-CN.md", "README.md", "README.ja.md", "docs/Portable.zh-CN.md", "docs/Portable.en.md"):
        p = root / rel
        if not p.is_file():
            continue
        checked.append(rel)
        text = p.read_text(encoding="utf-8")
        for token in _RETIRED_DOC_TOKENS:
            if token in text:
                errors.append(f"{rel} still contains retired 3.0 token {token!r}")
        for found_ver in _SETUP_EXE_RE.findall(text):
            if ver and found_ver != ver:
                errors.append(f"{rel} references stale VWA-Setup-{found_ver}-x64.exe (expected {ver})")

    return {"ok": not errors, "version": ver, "checked": checked, "errors": errors}


def run_preflight(*, root: Path = ROOT, strict_mirrors: bool = False, check_launcher_build: bool = False,
                  check_qml_lint: bool = False, require_qml_lint: bool = False) -> dict:
    gates: dict[str, dict] = {}
    ok = True

    # 1. Canonical source layout
    try:
        verify_source_layout(root)
        gates["source_layout"] = {"ok": True}
    except Exception as exc:
        ok = False
        gates["source_layout"] = {"ok": False, "error": str(exc)}

    # 2. Version metadata sync
    vs = check_version_sync(root)
    gates["version_sync"] = vs
    if not vs["ok"]:
        ok = False

    # 2b. Packaged & root README version parity + retired-token guard
    rd = check_release_docs_parity(root)
    gates["release_docs"] = rd
    if not rd["ok"]:
        ok = False

    # 1b. Declarative package-rules.json sync gate
    if (root / "packaging" / "package-rules.json").is_file():
        try:
            from tools import sync_package_manifests
            synced = sync_package_manifests.sync(root, write=False)
            gates["package_manifests"] = synced
            if not synced["ok"]:
                ok = False
        except Exception as exc:
            ok = False
            gates["package_manifests"] = {"ok": False, "error": str(exc)}

    # 3. i18n zero-missing + zero-unused gate (aligned with test_i18n.py)
    i18n_script = root / "tools" / "extract_i18n.py"
    proc = subprocess.run(
        [sys.executable, "-B", str(i18n_script), "--check", "--audit-unused",
         "--max-missing-en", "0", "--max-missing-ja", "0"],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    i18n_out = (proc.stdout or proc.stderr).strip()
    unused_match = re.search(r"unused:\s*unique=(\d+)", i18n_out)
    unused_count = int(unused_match.group(1)) if unused_match else 0
    i18n_ok = proc.returncode == 0 and unused_count == 0
    gates["i18n_complete"] = {
        "ok": i18n_ok,
        "unused_unique": unused_count,
        "summary": i18n_out,
    }
    if not i18n_ok:
        ok = False

    # 4. src/ bytecode hygiene
    pyc_files = [str(p.relative_to(root)) for p in (root / "src").rglob("*.pyc")]
    gates["pyc_hygiene"] = {"ok": not pyc_files, "src_pyc_count": len(pyc_files)}
    if pyc_files:
        ok = False

    # Static checks remain available even when developer Qt tools are stripped.
    try:
        from tools import verify_qml_bindings
        gates["qml_bindings"] = {"ok": True, **verify_qml_bindings.verify(root)}
    except (OSError, ValueError) as exc:
        ok = False
        gates["qml_bindings"] = {"ok": False, "error": str(exc)}
    if check_qml_lint or require_qml_lint:
        gates["qml_lint"] = run_qml_lint(root, require_qml_lint=require_qml_lint)
        ok = ok and gates["qml_lint"]["ok"]

    # 5. Unified component catalog & mirror coverage
    try:
        audit = component_catalog.audit_mirror_coverage(root)
        cat_ok = (not audit["missing_modelscope"]) if strict_mirrors else True
        gates["component_catalog"] = {
            "ok": cat_ok,
            "covered": f"{audit['covered_count']}/{audit['total_components']}",
            "missing_modelscope": audit["missing_modelscope"],
            "legacy_fallback_only": audit["legacy_fallback_only"],
        }
        if not cat_ok:
            ok = False
    except Exception as exc:
        ok = False
        gates["component_catalog"] = {"ok": False, "error": str(exc)}

    # 6. Optional real .NET 8 Velopack launcher build check
    if check_launcher_build:
        try:
            with tempfile.TemporaryDirectory(prefix="vwa-gate-launcher-", ignore_cleanup_errors=True) as tmp:
                ver = vs["version"] or "4.0.0-beta.4"
                exe = build_velopack.publish_launcher(Path(tmp), version=ver)
                info = subprocess.run(
                    [str(exe), "--vwa-update-info"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=15,
                )
                parsed = json.loads(info.stdout.strip().splitlines()[-1])
                build_ok = info.returncode == 0 and bool(parsed.get("ok"))
                gates["velopack_launcher"] = {"ok": build_ok, "appId": parsed.get("appId")}
                if not build_ok:
                    ok = False
        except Exception as exc:
            ok = False
            gates["velopack_launcher"] = {"ok": False, "error": str(exc)}

    return {"ok": ok, "mode": "preflight", "gates": gates}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_release_artifacts(
    release_dir: Path,
    *,
    channel: str,
    expect_delta: bool = False,
    mirror_base: str | None = None,
) -> dict:
    """Verify local Velopack release artifacts and optionally live ModelScope HTTP 206 Range parity."""
    folder = Path(release_dir).resolve()
    errors: list[str] = []
    feed_path = folder / f"releases.{channel}.json"
    if not feed_path.is_file():
        return {"ok": False, "errors": [f"Missing feed file: {feed_path}"]}

    feed = json.loads(feed_path.read_text(encoding="utf-8-sig"))
    assets = feed.get("Assets") or []
    if not isinstance(assets, list) or not assets:
        errors.append("Feed contains no Assets.")

    has_full = False
    has_delta = False
    verified_files: list[str] = []

    for row in assets:
        fname = str(row.get("FileName") or "")
        expected_size = int(row.get("Size") or 0)
        expected_sha = str(row.get("SHA256") or "").strip().lower()
        fpath = folder / fname
        if not fpath.is_file():
            errors.append(f"Missing asset file referenced by feed: {fname}")
            continue
        actual_size = fpath.stat().st_size
        if expected_size > 0 and actual_size != expected_size:
            errors.append(f"Size mismatch for {fname}: got {actual_size}, expected {expected_size}")
            continue
        if expected_sha:
            actual_sha = _file_sha256(fpath)
            if actual_sha != expected_sha:
                errors.append(f"SHA-256 mismatch for {fname}: got {actual_sha}, expected {expected_sha}")
                continue
        if row.get("Type") == "Full" or fname.endswith("-full.nupkg"):
            has_full = True
        if row.get("Type") == "Delta" or fname.endswith("-delta.nupkg"):
            has_delta = True
        verified_files.append(fname)

    if not has_full:
        errors.append("No Full .nupkg found in release feed.")
    if expect_delta and not has_delta:
        errors.append("Expected at least one Delta .nupkg in release feed (--expect-delta).")

    for bundle_name in (f"VWA-{channel}-Setup.exe", f"VWA-{channel}-Portable.zip"):
        if not (folder / bundle_name).is_file():
            errors.append(f"Missing installer/portable bundle: {bundle_name}")

    # Optional live anonymous HTTP 206 Range verification against ModelScope mirror
    live_checks: list[dict] = []
    if mirror_base:
        base_url = mirror_base.strip().rstrip("/")
        host = (urlsplit(base_url).hostname or "").lower()
        if "modelscope.cn" in host and not _COMMIT40.search(urlsplit(base_url).path + "/"):
            errors.append(f"ModelScope mirror_base MUST be pinned to an immutable 40-char commit SHA: {base_url}")
        else:
            for check_name in (feed_path.name, *verified_files):
                local = folder / check_name
                if not local.is_file():
                    continue
                url = f"{base_url}/{quote(check_name, safe='')}"
                length = local.stat().st_size
                try:
                    if length <= 65536:
                        with urlopen(Request(url, headers={"Accept-Encoding": "identity"}), timeout=25) as resp:
                            remote_bytes = resp.read(length + 1)
                        if remote_bytes != local.read_bytes():
                            errors.append(f"Live mirror content mismatch for {check_name}")
                        else:
                            live_checks.append({"file": check_name, "mode": "full", "bytes": length, "ok": True})
                    else:
                        with local.open("rb") as lf:
                            for offset in (0, max(0, length - 1024)):
                                size = min(1024, length - offset)
                                end = offset + size - 1
                                lf.seek(offset)
                                req = Request(url, headers={"Range": f"bytes={offset}-{end}", "Accept-Encoding": "identity"})
                                with urlopen(req, timeout=25) as resp:
                                    if resp.status != 206 or resp.read(size + 1) != lf.read(size):
                                        errors.append(f"Live mirror HTTP 206 mismatch for {check_name} @ {offset}")
                                        break
                            else:
                                live_checks.append({"file": check_name, "mode": "range206", "bytes": length, "ok": True})
                except Exception as exc:
                    errors.append(f"Live mirror probe failed for {check_name}: {exc}")

    return {
        "ok": not errors,
        "mode": "verify-release",
        "channel": channel,
        "verified_assets": verified_files,
        "has_full": has_full,
        "has_delta": has_delta,
        "live_checks": live_checks,
        "errors": errors,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("preflight", "sync-version", "verify-release", "qml-lint"), required=True)
    parser.add_argument("--version", default="")
    parser.add_argument("--channel", choices=("stable", "beta"), default=None)
    parser.add_argument("--strict-mirrors", action="store_true")
    parser.add_argument("--check-launcher-build", action="store_true")
    parser.add_argument("--check-qml-lint", action="store_true")
    parser.add_argument("--require-qml-lint", action="store_true")
    parser.add_argument("--release-dir", type=Path, default=None)
    parser.add_argument("--expect-delta", action="store_true")
    parser.add_argument("--mirror-base", default=None)
    parser.add_argument("--quiet", action="store_true", help="Print 1-line summary when passed (full JSON on failure)")
    args = parser.parse_args(argv)

    if args.mode == "sync-version":
        if not args.version:
            parser.error("--version is required for --mode sync-version")
        res = sync_version_metadata(args.version, channel=args.channel)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.mode == "qml-lint":
        res = run_qml_lint(require_qml_lint=args.require_qml_lint)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    if args.mode == "preflight":
        res = run_preflight(strict_mirrors=args.strict_mirrors, check_launcher_build=args.check_launcher_build,
                            check_qml_lint=args.check_qml_lint, require_qml_lint=args.require_qml_lint)
        if args.quiet and res["ok"]:
            ver = (res["gates"].get("version_sync") or {}).get("version", "?")
            print(f"PASS release_gate preflight (version={ver}, gates={len(res['gates'])})")
        else:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    if not args.release_dir:
        parser.error("--release-dir is required for --mode verify-release")
    meta = build_velopack.read_version_meta()
    ch = args.channel or meta["channel"]
    res = verify_release_artifacts(
        args.release_dir,
        channel=ch,
        expect_delta=args.expect_delta,
        mirror_base=args.mirror_base,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
