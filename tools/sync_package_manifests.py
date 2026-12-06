"""Derive deterministic source-files.json and portable-files.json from declarative rules.

Eliminates manual editing of 3,500+ line JSON inventories whenever Python/QML
source files are added, renamed, or retired.

Usage:
    python tools/sync_package_manifests.py --write
    python tools/sync_package_manifests.py --check
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def load_rules(root: Path) -> dict:
    path = root / "packaging" / "package-rules.json"
    return json.loads(path.read_text(encoding="utf-8"))


def discover_application_files(root: Path, rules: dict | None = None) -> list[str]:
    cfg = (rules or load_rules(root))["application_sources"]
    found: set[str] = set()
    for rel in cfg.get("entry_files", ()):
        if (root / rel).is_file():
            found.add(rel)
    for rel_dir in cfg.get("python_roots", ()):
        base = root / rel_dir
        if base.is_dir():
            for path in base.rglob("*.py"):
                if path.is_file():
                    found.add(path.relative_to(root).as_posix())
    qml_exts = set(cfg.get("qml_extensions", (".qml", ".js")))
    qml_names = set(cfg.get("qml_exact_names", ("qmldir",)))
    for rel_dir in cfg.get("qml_roots", ()):
        base = root / rel_dir
        if base.is_dir():
            for path in base.rglob("*"):
                if path.is_file() and (path.suffix in qml_exts or path.name in qml_names):
                    found.add(path.relative_to(root).as_posix())
    return sorted(found)


def is_application_path(name: str) -> bool:
    return name == "src/launch.py" or name.startswith(("src/vwa/", "src/quick_ui/"))


def build_portable_manifest(root: Path, rules: dict | None = None) -> dict:
    rules = rules or load_rules(root)
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for remap in rules.get("portable_remaps", ()):
        target, source = remap["file"], remap["source"]
        if target in seen:
            raise ValueError(f"Duplicate portable remap target: {target}")
        seen.add(target)
        entries.append({"file": target, "source": source})
    for rel in sorted(set(rules.get("portable_static_files", ()))):
        if rel in seen:
            raise ValueError(f"Duplicate portable static file: {rel}")
        seen.add(rel)
        entries.append({"file": rel, "source": rel})
    for rel in discover_application_files(root, rules):
        if rel in seen:
            raise ValueError(f"Duplicate portable application file: {rel}")
        seen.add(rel)
        entries.append({"file": rel, "source": rel})
    return {"format": 1, "entries": entries}


def build_source_manifest(root: Path, rules: dict | None = None, *, prune_missing: bool = False) -> dict:
    rules = rules or load_rules(root)
    existing_path = root / "packaging" / "source-files.json"
    existing_files: set[str] = set()
    if existing_path.is_file():
        existing_data = json.loads(existing_path.read_text(encoding="utf-8"))
        for rel in existing_data.get("files", ()):
            if is_application_path(rel):
                continue
            if not prune_missing or (root / rel).is_file():
                existing_files.add(rel)
    # Ensure canonical declarative rules and sync tool are always registered.
    for extra in ("packaging/package-rules.json", "tools/sync_package_manifests.py"):
        if (root / extra).is_file():
            existing_files.add(extra)
    # Ensure every portable static/remap source that lives in-repo is registered.
    for remap in rules.get("portable_remaps", ()):
        if (root / remap["source"]).is_file():
            existing_files.add(remap["source"])
    for rel in rules.get("portable_static_files", ()):
        if (root / rel).is_file():
            existing_files.add(rel)
    app_files = set(discover_application_files(root, rules))
    return {
        "format": 1,
        "files": sorted(existing_files | app_files),
        "retired_generated": [],
    }


def _dump(payload: dict) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def sync(root: Path, *, write: bool = False) -> dict:
    root = Path(root).resolve()
    rules = load_rules(root)
    portable_path = root / "packaging" / "portable-files.json"
    source_path = root / "packaging" / "source-files.json"
    prune_missing = bool(write and (root / ".git").exists())
    portable_text = _dump(build_portable_manifest(root, rules))
    source_text = _dump(build_source_manifest(root, rules, prune_missing=prune_missing))

    drifted: list[str] = []
    for rel, path, expected in (
        ("packaging/portable-files.json", portable_path, portable_text),
        ("packaging/source-files.json", source_path, source_text),
    ):
        current = path.read_text(encoding="utf-8") if path.is_file() else ""
        if current != expected:
            drifted.append(rel)
            if write:
                path.write_text(expected, encoding="utf-8")
    return {
        "ok": write or not drifted,
        "drifted": drifted,
        "application_files": len(discover_application_files(root, rules)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="Regenerate source-files.json and portable-files.json.")
    mode.add_argument("--check", action="store_true", help="Fail if manifests drift from package-rules.json.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    result = sync(args.root, write=args.write)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
