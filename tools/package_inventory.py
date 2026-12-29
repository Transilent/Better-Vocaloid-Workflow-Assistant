"""Canonical Qt Quick runtime file list and portable-files.json application entry selection."""
from __future__ import annotations

from collections.abc import Iterable
import json
from pathlib import Path, PurePosixPath

SOURCE_MANIFEST = "packaging/portable-files.json"

REQUIRED_QT_FILES = (
    "PySide6/QtCore.pyd",
    "PySide6/QtGui.pyd",
    "PySide6/QtNetwork.pyd",
    "PySide6/Qt6Network.dll",
    "PySide6/Qt6OpenGL.dll",
    "PySide6/opengl32sw.dll",
    "PySide6/QtQml.pyd",
    "PySide6/QtQuick.pyd",
    "PySide6/QtQuickControls2.pyd",
    "PySide6/Qt6Core.dll",
    "PySide6/Qt6Gui.dll",
    "PySide6/Qt6Qml.dll",
    "PySide6/Qt6Quick.dll",
    "PySide6/plugins/platforms/qwindows.dll",
    "PySide6/qml/QtQml/qmldir",
    "PySide6/qml/QtQuick/qmldir",
    "PySide6/qml/QtQuick/Window/qmldir",
    "PySide6/qml/QtQuick/Layouts/qmldir",
    "PySide6/qml/QtQuick/Templates/qmldir",
    "PySide6/qml/QtQuick/Controls/qmldir",
    "PySide6/qml/QtQuick/Controls/Basic/qmldir",
    "PySide6/qml/QtQuick/Dialogs/qmldir",
    "PySide6/qml/QtQuick/Effects/qmldir",
    "PySide6/qml/QtQuick/Shapes/qmldir",
    "shiboken6/shiboken6.abi3.dll",
)

QUICK_APP_NAMES = {
    "应用平面.py",
    "application_plane.py",
    "application-plane.py",
    "quick_app.py",
}

FORBIDDEN_TARGET_ROOTS = {
    ".git",
    "cache",
    "jobs",
    "publish-packages",
    "quality-test",
    "user-presets",
    "work",
}


class CandidateError(RuntimeError):
    """A packaging inventory input or invariant is not suitable for distribution."""


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise CandidateError(f"Cannot read JSON {path}: {exc}") from exc


def clean_relative(value, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise CandidateError(f"{label} must be a non-empty relative path")
    if "\\" in value or ":" in value:
        raise CandidateError(f"{label} must use a canonical POSIX path without a drive or ADS: {value}")
    parts = value.split("/")
    if value.startswith("/") or any(part in ("", ".", "..") for part in parts):
        raise CandidateError(f"{label} escapes or is not canonical: {value}")
    if any(ord(character) < 32 for character in value):
        raise CandidateError(f"{label} contains a control character")
    normalized = PurePosixPath(*parts).as_posix()
    if normalized != value:
        raise CandidateError(f"{label} is not canonical: {value}")
    return value


def checked_target(value, label: str = "destination") -> str:
    target = clean_relative(value, label)
    if target.split("/", 1)[0].casefold() in FORBIDDEN_TARGET_ROOTS:
        raise CandidateError(f"{label} points at private/runtime state: {target}")
    return target


def load_source_inventory(source_root: Path):
    path = source_root / SOURCE_MANIFEST
    data = _read_json(path)
    if data.get("format") != 1 or not isinstance(data.get("entries"), list):
        raise CandidateError("packaging/portable-files.json must use format 1 and an entries array")
    entries = []
    destinations = {}
    for index, entry in enumerate(data["entries"]):
        if not isinstance(entry, dict):
            raise CandidateError(f"portable-files entry {index} is not an object")
        target = checked_target(entry.get("file"), f"portable-files[{index}].file")
        source = clean_relative(entry.get("source"), f"portable-files[{index}].source")
        folded = target.casefold()
        if folded in destinations:
            raise CandidateError(f"Duplicate portable destination: {target}")
        destinations[folded] = target
        entries.append((target, source))
    return path, entries


def select_application_entries(entries: Iterable[tuple[str, str]]):
    selected = {}
    for target, source in entries:
        target_path = PurePosixPath(target)
        wanted = False
        if source == "src/launch.py" or source.startswith(("src/vwa/", "src/quick_ui/")):
            if target != source:
                raise CandidateError(f"Application source must retain its relative path: {source}")
            wanted = True
        if source.startswith("assets/") or source.startswith("components/"):
            wanted = True
        if target in {"config.json", "dependencies/manifest.json", "version.json", "packaging/migration-rules.json"}:
            wanted = True
        upper_name = target_path.name.upper()
        if upper_name.startswith(("LICENSE", "NOTICE", "COPYING", "THIRD_PARTY")):
            wanted = True
        if wanted:
            selected[target] = source
    if "src/launch.py" not in selected:
        raise CandidateError("portable-files.json must contain src/launch.py")
    if "config.json" not in selected:
        raise CandidateError("portable-files.json must provide the default config.json mapping")
    if "dependencies/manifest.json" not in selected:
        raise CandidateError("portable-files.json must preserve dependencies/manifest.json")
    if not any(source.startswith("assets/") for source in selected.values()):
        raise CandidateError("portable-files.json selected no assets")
    if not any(source.startswith("components/") for source in selected.values()):
        raise CandidateError("portable-files.json selected no components")
    quick_apps = [
        (target, source) for target, source in selected.items()
        if source.startswith("src/")
        and (
            PurePosixPath(target).name.casefold() in {name.casefold() for name in QUICK_APP_NAMES}
            or PurePosixPath(source).name.casefold() in {name.casefold() for name in QUICK_APP_NAMES}
        )
    ]
    if not quick_apps:
        raise CandidateError(
            "portable-files.json must map the Quick application plane "
            "(应用平面.py, application_plane.py, or quick_app.py) from src/"
        )
    qml = [
        (target, source) for target, source in selected.items()
        if PurePosixPath(target).suffix.casefold() == ".qml"
        and (target.startswith("quick_ui/") or source.startswith("src/quick_ui/"))
    ]
    if not qml:
        raise CandidateError("portable-files.json must map at least one src/quick_ui/*.qml file")
    return selected, quick_apps, qml
