#!/usr/bin/env python3
"""Extract, audit, sync, prune, and validate VWA i18n strings across Python & QML sources.

Validates:
  1. JSON syntax & intra-file/cross-module duplicate-key absence in
     assets/i18n/{en,ja}/*.json (and absence of legacy en.json/ja.json/additions.json).
  2. Exact module & key parity between en/<mod>.json and ja/<mod>.json.
  3. Non-empty translations, rejection of unfilled "__TODO__" sentinels, and
     placeholder parity ({0}, {1}, %1, %s, ...) between Chinese source keys and
     English/Japanese translations.
  4. Coverage of Python tr(...) and QML t(...), qsTr(...) and legacy
     translation calls, with optional CI limits (--max-missing-en / -ja).
  5. Detection of fragment-concatenation i18n anti-patterns in QML.
  6. Unused-key auditing/pruning (--audit-unused / --prune-unused) and automatic
     missing-key scaffolding (--sync).
"""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
import json
from pathlib import Path
import re
import sys
from typing import Any

SUPPORTED_LANGUAGES = ("en", "ja")
DOMAIN_MODULES = (
    "common",
    "preparation",
    "tuning",
    "chorus",
    "mixdown",
    "delivery",
    "settings",
    "updater",
)
LEGACY_FILES = ("en.json", "ja.json", "additions.json")
TODO_SENTINEL = "__TODO__"

_CJK_RE = re.compile(r'[\u4e00-\u9fff]')
_FORMAT_PLACEHOLDER_RE = re.compile(r'\{(\d+)(?::[^}]*|![^}]*)?\}')
_PRINTF_PLACEHOLDER_RE = re.compile(r'%(?:\d+\$)?[-+#0]*\d*(?:\.\d+)?[sdgfr]')
_QT_ARG_PLACEHOLDER_RE = re.compile(r'%(\d+)')

_QML_TRANSLATION_CALL = r'(?:vwaTr|tr|t|qsTr|quickTranslation\.text|controller\.text)'
_QML_TR_CALL_RE = re.compile(
    rf"""(?<![\w$]){_QML_TRANSLATION_CALL}\s*\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')""",
    re.DOTALL,
)
_QML_TOKEN_RE = re.compile(
    r"""//[^\r\n]*|/\*[\s\S]*?\*/|(?P<literal>"(?:[^"\\\r\n]|\\.)*"|'(?:[^'\\\r\n]|\\.)*')"""
)
# Detects fragment concatenation like vwaTr("A") + x + vwaTr("B")
_QML_CONCAT_ANTIPATTERN_RE = re.compile(
    r"""(?:vwaTr|tr)\s*\([^)\n]+\)\s*\+\s*[^;\n]+\+\s*(?:[A-Za-z_][A-Za-z0-9_]*\.)?(?:vwaTr|tr)\s*\(""",
)


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: set[str] = set()
    dups: list[str] = []
    for key, _ in pairs:
        if key in seen:
            dups.append(key)
        seen.add(key)
    if dups:
        raise ValueError(f"Duplicate JSON keys: {', '.join(sorted(set(dups))[:10])}")
    return dict(pairs)


def _write_json_lf(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


_JS_ESCAPE_RE = re.compile(r'\\(u[0-9a-fA-F]{4}|[nrt\\\'"])')
_JS_SIMPLE_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "'": "'", '"': '"'}


def _unescape_js_string(literal: str) -> str:
    body = literal[1:-1]

    def _replace(match: re.Match[str]) -> str:
        token = match.group(1)
        if token.startswith("u") and len(token) == 5:
            return chr(int(token[1:], 16))
        return _JS_SIMPLE_ESCAPES.get(token, match.group(0))

    return _JS_ESCAPE_RE.sub(_replace, body)


def _placeholder_shape(text: str) -> tuple[list[str], list[str], list[str]]:
    return (
        sorted(_FORMAT_PLACEHOLDER_RE.findall(text)),
        sorted(_PRINTF_PLACEHOLDER_RE.findall(text)),
        sorted(_QT_ARG_PLACEHOLDER_RE.findall(text)),
    )


def _reconstruct_joined_str(node: ast.JoinedStr) -> str:
    parts: list[str] = []
    idx = 0
    for val in node.values:
        if isinstance(val, ast.Constant) and isinstance(val.value, str):
            parts.append(val.value)
        elif isinstance(val, ast.FormattedValue):
            spec = ""
            if isinstance(val.format_spec, ast.JoinedStr):
                spec_parts = [
                    sv.value
                    for sv in val.format_spec.values
                    if isinstance(sv, ast.Constant) and isinstance(sv.value, str)
                ]
                if spec_parts:
                    spec = ":" + "".join(spec_parts)
            parts.append(f"{{{idx}{spec}}}")
            idx += 1
    return "".join(parts)


def file_to_domain(rel: str) -> str:
    if rel.startswith("src/vwa/preparation/") or rel in (
        "src/quick_ui/PreparationPage.qml",
        "src/quick_ui/PreparationSourcesDialog.qml",
        "src/quick_ui/RoformerOnnxBar.qml",
        "src/quick_ui/RoformerRuntimeBar.qml",
        "src/vwa/ui/quick_preparation_sources.py",
    ):
        return "preparation"
    if rel.startswith("src/vwa/tuning/") or rel in (
        "src/quick_ui/TuningPage.qml",
        "src/quick_ui/TuningParameterLane.qml",
        "src/quick_ui/TuningTimeline.qml",
        "src/quick_ui/TuningLyricBatchDialog.qml",
        "src/quick_ui/TuningArrangement.qml",
        "src/quick_ui/TuningInlineDistillCard.qml",
        "src/quick_ui/TuningStyleReferences.qml",
        "src/quick_ui/TuningStylePreview.qml",
        "src/quick_ui/PreparedStyleDialog.qml",
        "src/quick_ui/PreparedImportDialog.qml",
        "src/vwa/ui/quick_tuning.py",
        "src/vwa/ui/quick_tuning_canvas.py",
        "src/vwa/ui/quick_style_board.py",
        "src/vwa/ui/quick_piano_tone.py",
    ):
        return "tuning"
    if rel.startswith("src/vwa/chorus/") or rel in (
        "src/quick_ui/ChorusPage.qml",
        "src/quick_ui/ChorusPairLane.qml",
        "src/quick_ui/ChorusPitchLane.qml",
        "src/quick_ui/ChorusTimeline.qml",
        "src/quick_ui/ChorusWaveform.js",
        "src/vwa/ui/quick_chorus.py",
    ):
        return "chorus"
    if rel.startswith("src/vwa/mixdown/") or rel in (
        "src/quick_ui/MixdownPage.qml",
        "src/quick_ui/MixdownAlignment.qml",
        "src/quick_ui/MixdownEq.qml",
        "src/quick_ui/MixdownMeter.qml",
        "src/vwa/ui/quick_mixdown.py",
        "src/vwa/ui/quick_mixdown_player.py",
    ):
        return "mixdown"
    if rel.startswith("src/vwa/delivery/") or rel.startswith("src/vwa/formats/") or rel in (
        "src/quick_ui/DeliveryPage.qml",
        "src/quick_ui/ProjectConvertPage.qml",
        "src/quick_ui/ProjectConvertReceiptCard.qml",
        "src/vwa/ui/quick_delivery.py",
        "src/vwa/ui/quick_convert.py",
        "src/vwa/ui/quick_media_handoff.py",
    ):
        return "delivery"
    if rel in (
        "src/quick_ui/SettingsPage.qml",
        "src/quick_ui/SettingsPresetLibrary.qml",
        "src/quick_ui/DiagnosticsDialog.qml",
        "src/quick_ui/ResultsPage.qml",
        "src/quick_ui/ShortcutSheetDialog.qml",
        "src/vwa/ui/quick_support.py",
        "src/vwa/ui/quick_results.py",
        "src/vwa/ui/quick_history.py",
        "src/vwa/ui/quick_ux_hub.py",
        "src/vwa/app/gpu_backend.py",
        "src/vwa/app/runtime_devices.py",
        "src/vwa/app/vwa_config.py",
        "src/vwa/app/support_info.py",
        "src/vwa/app/operation_diagnostics.py",
    ):
        return "settings"
    if rel in (
        "src/quick_ui/ComponentsPage.qml",
        "src/vwa/app/component_catalog.py",
        "src/vwa/app/component_health.py",
        "src/vwa/app/component_operations.py",
        "src/vwa/app/optional_components.py",
        "src/vwa/app/feature_components.py",
        "src/vwa/app/updater.py",
        "src/vwa/app/velopack_bridge.py",
        "src/vwa/app/data_migration.py",
        "src/vwa/app/mirror_probe.py",
        "src/vwa/app/http_transfer.py",
        "src/vwa/app/parallel_download.py",
        "src/vwa/state/workspace_settings.py",
    ):
        return "updater"
    return "common"


def _test_file_to_domain(rel: str) -> str:
    name = rel.lower()
    if "tuning" in name or "vpr" in name or "style" in name:
        return "tuning"
    if "chorus" in name:
        return "chorus"
    if "mixdown" in name:
        return "mixdown"
    if "preparation" in name or "chinese_model" in name:
        return "preparation"
    if "delivery" in name or "convert" in name or "midi" in name:
        return "delivery"
    if "preset" in name or "settings" in name:
        return "settings"
    if "updat" in name:
        return "updater"
    return "common"


def route_files_to_domain(files: set[str], fallback: str = "common") -> str:
    domains = {file_to_domain(rel) for rel in files}
    if not domains:
        return fallback
    if len(domains) >= 2:
        return "common"
    dom = next(iter(domains))
    return dom if dom in DOMAIN_MODULES else fallback


def extract_python_strings(src_dir: Path) -> dict[str, set[str]]:
    """Extract literal string first arguments to tr(...) / i18n.tr(...) in src/*.py."""
    by_file: dict[str, set[str]] = defaultdict(set)
    for py_path in sorted(src_dir.rglob("*.py")):
        rel = py_path.relative_to(src_dir.parent).as_posix()
        try:
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            is_tr = (
                (isinstance(func, ast.Name) and func.id in ("tr", "vwaTr"))
                or (isinstance(func, ast.Attribute) and func.attr in ("tr", "vwaTr"))
            )
            if not is_tr:
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                text = first.value
                if _CJK_RE.search(text):
                    by_file[rel].add(text)
    return dict(by_file)


def extract_qml_strings(src_dir: Path, *, include_literals=False) -> tuple[dict[str, set[str]], list[dict[str, Any]]]:
    """Extract literal translation arguments from QML."""
    by_file: dict[str, set[str]] = defaultdict(set)
    concat_hits: list[dict[str, Any]] = []
    for qml_path in sorted(src_dir.rglob("*.qml")):
        rel = qml_path.relative_to(src_dir.parent).as_posix()
        try:
            content = qml_path.read_text(encoding="utf-8")
        except OSError:
            continue
        literals = [match.group(1) for match in _QML_TR_CALL_RE.finditer(content)]
        if include_literals:
            # Text stored in a model, or passed through a ternary, helper or
            # array, can reach the display without a literal call argument.
            literals.extend(match['literal'] for match in _QML_TOKEN_RE.finditer(content) if match['literal'])
        for literal in literals:
            text = _unescape_js_string(literal)
            if _CJK_RE.search(text):
                by_file[rel].add(text)
        for lineno, line in enumerate(content.splitlines(), start=1):
            if _QML_CONCAT_ANTIPATTERN_RE.search(line):
                concat_hits.append({"file": rel, "line": lineno, "snippet": line.strip()[:120]})
    return dict(by_file), concat_hits


def extract_src_constants(src_dir: Path) -> dict[str, set[str]]:
    """Extract all CJK string constants, JoinedStr templates, and JS literals under src/."""
    by_file: dict[str, set[str]] = defaultdict(set)
    for py_path in sorted(src_dir.rglob("*.py")):
        rel = py_path.relative_to(src_dir.parent).as_posix()
        try:
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if _CJK_RE.search(node.value):
                    by_file[rel].add(node.value)
            elif isinstance(node, ast.JoinedStr):
                tmpl = _reconstruct_joined_str(node)
                if _CJK_RE.search(tmpl):
                    by_file[rel].add(tmpl)
    for js_path in sorted(src_dir.rglob("*.js")):
        rel = js_path.relative_to(src_dir.parent).as_posix()
        try:
            content = js_path.read_text(encoding="utf-8")
        except OSError:
            continue
        for match in _QML_TOKEN_RE.finditer(content):
            lit = match.group("literal")
            if lit:
                text = _unescape_js_string(lit)
                if _CJK_RE.search(text):
                    by_file[rel].add(text)
    return dict(by_file)


def load_dynamic_allowlist(root: Path) -> dict[str, str]:
    """Load assets/i18n/dynamic-allowlist.json returning {key: domain}."""
    path = root / "assets" / "i18n" / "dynamic-allowlist.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    raw_keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(raw_keys, dict):
        raise ValueError("dynamic-allowlist.json must contain a 'keys' object")
    out: dict[str, str] = {}
    for k, meta in raw_keys.items():
        if isinstance(k, str):
            dom = meta.get("domain", "common") if isinstance(meta, dict) else "common"
            out[k] = dom if dom in DOMAIN_MODULES else "common"
    return out


def collect_reachable_keys(root: Path) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Collect every reachable CJK string across src, dynamic-allowlist, tests, and config JSONs."""
    src_dir = root / "src"
    key_sources: dict[str, set[str]] = defaultdict(set)
    key_domains: dict[str, set[str]] = defaultdict(set)

    for rel, keys in extract_python_strings(src_dir).items():
        dom = file_to_domain(rel)
        for k in keys:
            key_sources[k].add(rel)
            key_domains[k].add(dom)

    qml_by_file, _ = extract_qml_strings(src_dir, include_literals=True)
    for rel, keys in qml_by_file.items():
        dom = file_to_domain(rel)
        for k in keys:
            key_sources[k].add(rel)
            key_domains[k].add(dom)

    for rel, keys in extract_src_constants(src_dir).items():
        dom = file_to_domain(rel)
        for k in keys:
            key_sources[k].add(rel)
            key_domains[k].add(dom)

    try:
        allowlist = load_dynamic_allowlist(root)
    except Exception:
        allowlist = {}
    for k, dom in allowlist.items():
        key_sources[k].add("assets/i18n/dynamic-allowlist.json")
        key_domains[k].add(dom)

    tests_dir = root / "tests"
    if tests_dir.is_dir():
        for py_path in sorted(tests_dir.rglob("*.py")):
            rel = py_path.relative_to(root).as_posix()
            if rel.startswith("tests/fixtures/"):
                continue
            try:
                tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
            except (OSError, SyntaxError):
                continue
            dom = _test_file_to_domain(rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and _CJK_RE.search(node.value):
                    key_sources[node.value].add(rel)
                    key_domains[node.value].add(dom)

    for folder in ("assets", "components", "packaging"):
        base = root / folder
        if not base.is_dir():
            continue
        for json_path in sorted(base.rglob("*.json")):
            rel = json_path.relative_to(root).as_posix()
            if rel.startswith("assets/i18n/"):
                continue
            try:
                data = json.loads(json_path.read_text(encoding="utf-8-sig"))
            except Exception:
                continue

            def _walk(obj: Any) -> None:
                if isinstance(obj, str) and _CJK_RE.search(obj):
                    key_sources[obj].add(rel)
                    key_domains[obj].add("common")
                elif isinstance(obj, list):
                    for item in obj:
                        _walk(item)
                elif isinstance(obj, dict):
                    for kk, vv in obj.items():
                        _walk(kk)
                        _walk(vv)

            _walk(data)

    return dict(key_sources), dict(key_domains)


def load_domain_catalogs(
    root: Path,
) -> tuple[dict[str, dict[str, dict[str, str]]], dict[str, dict[str, str]], list[str]]:
    """Load and validate split domain catalogs under assets/i18n/{en,ja}/*.json."""
    i18n_dir = root / "assets" / "i18n"
    errors: list[str] = []

    for legacy in LEGACY_FILES:
        legacy_path = i18n_dir / legacy
        if legacy_path.exists():
            errors.append(f"Legacy catalog file must be removed: {legacy_path.relative_to(root).as_posix()}")

    allowlist_path = i18n_dir / "dynamic-allowlist.json"
    if allowlist_path.is_file():
        try:
            load_dynamic_allowlist(root)
        except Exception as exc:
            errors.append(f"Invalid dynamic-allowlist.json: {exc}")

    by_lang_mod: dict[str, dict[str, dict[str, str]]] = {lang: {} for lang in SUPPORTED_LANGUAGES}
    merged: dict[str, dict[str, str]] = {lang: {} for lang in SUPPORTED_LANGUAGES}

    for lang in SUPPORTED_LANGUAGES:
        lang_dir = i18n_dir / lang
        if not lang_dir.is_dir():
            errors.append(f"Missing catalog directory: {lang_dir.relative_to(root).as_posix()}")
            continue
        mod_files = sorted(lang_dir.glob("*.json"))
        if not mod_files:
            errors.append(f"No module JSON files found in: {lang_dir.relative_to(root).as_posix()}")
            continue
        seen_keys: dict[str, str] = {}
        for path in mod_files:
            mod_name = path.stem
            try:
                data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_pairs)
            except Exception as exc:
                errors.append(f"Failed to load {lang}/{path.name}: {exc}")
                continue
            if not isinstance(data, dict):
                errors.append(f"Catalog {lang}/{path.name} is not a JSON object")
                continue
            by_lang_mod[lang][mod_name] = data
            for key, value in data.items():
                if key in seen_keys:
                    errors.append(
                        f"[{lang}] Duplicate key across modules ({seen_keys[key]}.json and {mod_name}.json): {key!r}"
                    )
                else:
                    seen_keys[key] = mod_name
                merged[lang][key] = value

    en_mods = set(by_lang_mod["en"])
    ja_mods = set(by_lang_mod["ja"])
    if en_mods != ja_mods:
        only_en = sorted(en_mods - ja_mods)
        only_ja = sorted(ja_mods - en_mods)
        if only_en:
            errors.append(f"en/ has modules missing from ja/: {only_en}")
        if only_ja:
            errors.append(f"ja/ has modules missing from en/: {only_ja}")

    for mod_name in sorted(en_mods & ja_mods):
        en_keys = set(by_lang_mod["en"][mod_name])
        ja_keys = set(by_lang_mod["ja"][mod_name])
        en_only = sorted(en_keys - ja_keys)
        ja_only = sorted(ja_keys - en_keys)
        if en_only:
            errors.append(
                f"en/{mod_name}.json has {len(en_only)} keys missing from ja/{mod_name}.json (e.g. {en_only[:3]})"
            )
        if ja_only:
            errors.append(
                f"ja/{mod_name}.json has {len(ja_only)} keys missing from en/{mod_name}.json (e.g. {ja_only[:3]})"
            )

    en_total_only = sorted(set(merged["en"]) - set(merged["ja"]))
    ja_total_only = sorted(set(merged["ja"]) - set(merged["en"]))
    if en_total_only:
        errors.append(f"en catalog has {len(en_total_only)} keys missing from ja (e.g. {en_total_only[:3]})")
    if ja_total_only:
        errors.append(f"ja catalog has {len(ja_total_only)} keys missing from en (e.g. {ja_total_only[:3]})")

    for lang in SUPPORTED_LANGUAGES:
        for mod_name, mod_map in sorted(by_lang_mod[lang].items()):
            for src, dst in mod_map.items():
                if not isinstance(dst, str) or not dst.strip():
                    errors.append(f"[{lang}/{mod_name}.json] Empty translation for key: {src!r}")
                    continue
                if dst.strip() == TODO_SENTINEL:
                    errors.append(f"[{lang}/{mod_name}.json] Unfilled {TODO_SENTINEL} placeholder for key: {src!r}")
                    continue
                if _placeholder_shape(src) != _placeholder_shape(dst):
                    errors.append(
                        f"[{lang}/{mod_name}.json] Placeholder mismatch for {src!r} -> {dst!r}: "
                        f"{_placeholder_shape(src)} != {_placeholder_shape(dst)}"
                    )

    return by_lang_mod, merged, errors


def load_catalogs(root: Path) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Load and validate split domain catalogs, returning (merged, errors)."""
    _, merged, errors = load_domain_catalogs(root)
    return merged, errors


def audit_i18n(root: Path) -> dict[str, Any]:
    src_dir = root / "src"
    py_by_file = extract_python_strings(src_dir)
    qml_by_file, concat_hits = extract_qml_strings(src_dir, include_literals=True)
    by_lang_mod, merged, errors = load_domain_catalogs(root)

    all_by_file: dict[str, set[str]] = {}
    all_by_file.update(py_by_file)
    all_by_file.update(qml_by_file)

    all_keys: set[str] = set()
    for keys in all_by_file.values():
        all_keys.update(keys)

    missing_by_lang: dict[str, list[str]] = {}
    missing_by_file: dict[str, dict[str, list[str]]] = {"en": {}, "ja": {}}
    for lang in SUPPORTED_LANGUAGES:
        cat = merged[lang]
        missing_by_lang[lang] = sorted(k for k in all_keys if k not in cat)
        for rel, keys in sorted(all_by_file.items()):
            miss = sorted(k for k in keys if k not in cat)
            if miss:
                missing_by_file[lang][rel] = miss

    return {
        "root": str(root),
        "catalog_counts": {lang: len(merged[lang]) for lang in SUPPORTED_LANGUAGES},
        "module_counts": {
            lang: {mod: len(rows) for mod, rows in sorted(by_lang_mod[lang].items())}
            for lang in SUPPORTED_LANGUAGES
        },
        "extracted_unique_cjk_keys": len(all_keys),
        "extracted_python_files": len(py_by_file),
        "extracted_qml_files": len(qml_by_file),
        "missing_counts": {lang: len(missing_by_lang[lang]) for lang in SUPPORTED_LANGUAGES},
        "missing_by_file": missing_by_file,
        "concat_antipattern_count": len(concat_hits),
        "concat_antipatterns": concat_hits,
        "catalog_errors": errors,
    }


def audit_unused(root: Path) -> dict[str, Any]:
    """Report catalog keys not referenced by extracted strings, src constants/JoinedStr, allowlist, or tests/JSON."""
    by_lang_mod, merged, _ = load_domain_catalogs(root)
    key_sources, _ = collect_reachable_keys(root)
    reachable = set(key_sources)

    unused_by_lang: dict[str, dict[str, list[str]]] = {}
    unused_counts: dict[str, int] = {}
    for lang in SUPPORTED_LANGUAGES:
        mod_map: dict[str, list[str]] = {}
        count = 0
        for mod, rows in sorted(by_lang_mod[lang].items()):
            dead = sorted(k for k in rows if k not in reachable)
            if dead:
                mod_map[mod] = dead
                count += len(dead)
        unused_by_lang[lang] = mod_map
        unused_counts[lang] = count

    all_unused = sorted((set(merged["en"]) | set(merged["ja"])) - reachable)
    return {
        "unused_counts": unused_counts,
        "unused_total_unique": len(all_unused),
        "unused_by_module": unused_by_lang,
        "unused_keys": all_unused,
    }


def prune_unused(root: Path) -> dict[str, Any]:
    """Remove provably unused keys from assets/i18n/{en,ja}/*.json."""
    by_lang_mod, _, _ = load_domain_catalogs(root)
    key_sources, _ = collect_reachable_keys(root)
    reachable = set(key_sources)

    i18n_dir = root / "assets" / "i18n"
    removed_by_module: dict[str, dict[str, int]] = {lang: {} for lang in SUPPORTED_LANGUAGES}
    total_removed = {lang: 0 for lang in SUPPORTED_LANGUAGES}

    for lang in SUPPORTED_LANGUAGES:
        for mod, rows in sorted(by_lang_mod[lang].items()):
            kept = {k: v for k, v in rows.items() if k in reachable}
            removed = len(rows) - len(kept)
            if removed > 0:
                _write_json_lf(i18n_dir / lang / f"{mod}.json", kept)
                removed_by_module[lang][mod] = removed
                total_removed[lang] += removed

    return {"removed_counts": total_removed, "removed_by_module": removed_by_module}


def sync_missing(root: Path) -> dict[str, Any]:
    """Scaffold any missing extracted keys into assets/i18n/{en,ja}/<domain>.json with __TODO__."""
    src_dir = root / "src"
    py_by_file = extract_python_strings(src_dir)
    qml_by_file, _ = extract_qml_strings(src_dir, include_literals=True)

    key_files: dict[str, set[str]] = defaultdict(set)
    for mapping in (py_by_file, qml_by_file):
        for rel, keys in mapping.items():
            for k in keys:
                key_files[k].add(rel)

    by_lang_mod, merged, _ = load_domain_catalogs(root)
    # Ensure standard domain dicts exist in memory when adding new keys.
    for lang in SUPPORTED_LANGUAGES:
        for mod in DOMAIN_MODULES:
            by_lang_mod[lang].setdefault(mod, {})

    added_by_module: dict[str, dict[str, int]] = {lang: defaultdict(int) for lang in SUPPORTED_LANGUAGES}
    dirty_modules: dict[str, set[str]] = {lang: set() for lang in SUPPORTED_LANGUAGES}

    # Build key -> existing module lookup from en/ja so cross-language parity stays in the same module
    existing_mod: dict[str, str] = {}
    for lang in SUPPORTED_LANGUAGES:
        for mod, rows in by_lang_mod[lang].items():
            for k in rows:
                existing_mod.setdefault(k, mod)

    for key in sorted(key_files):
        target_mod = existing_mod.get(key) or route_files_to_domain(key_files[key])
        for lang in SUPPORTED_LANGUAGES:
            if key not in merged[lang]:
                by_lang_mod[lang][target_mod][key] = TODO_SENTINEL
                merged[lang][key] = TODO_SENTINEL
                added_by_module[lang][target_mod] += 1
                dirty_modules[lang].add(target_mod)

    i18n_dir = root / "assets" / "i18n"
    for lang in SUPPORTED_LANGUAGES:
        for mod in sorted(dirty_modules[lang]):
            _write_json_lf(i18n_dir / lang / f"{mod}.json", by_lang_mod[lang][mod])

    return {
        "added_counts": {lang: sum(added_by_module[lang].values()) for lang in SUPPORTED_LANGUAGES},
        "added_by_module": {lang: dict(added_by_module[lang]) for lang in SUPPORTED_LANGUAGES},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract and audit VWA i18n strings and catalogs.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--json", action="store_true", help="Print full machine-readable JSON report.")
    parser.add_argument("--missing", nargs="?", const="*", default=None,
                        help="List missing strings grouped by file (optional substring filter).")
    parser.add_argument("--audit-unused", action="store_true",
                        help="Report catalog keys unused across extracted strings, src constants, allowlist, and tests.")
    parser.add_argument("--prune-unused", action="store_true",
                        help="Remove provably unused keys from assets/i18n/{en,ja}/*.json.")
    parser.add_argument("--sync", action="store_true",
                        help="Add missing extracted keys to assets/i18n/{en,ja}/<domain>.json with __TODO__.")
    parser.add_argument("--check", action="store_true",
                        help="Exit non-zero on catalog integrity errors or ratchet exceedance.")
    parser.add_argument("--max-missing-en", type=int, default=None,
                        help="Fail --check if missing English keys exceed this threshold.")
    parser.add_argument("--max-missing-ja", type=int, default=None,
                        help="Fail --check if missing Japanese keys exceed this threshold.")
    args = parser.parse_args(argv)

    root = args.root.resolve()

    if args.sync:
        sync_res = sync_missing(root)
        if not args.json:
            print(f"VWA i18n sync: added en={sync_res['added_counts']['en']}, ja={sync_res['added_counts']['ja']}")

    if args.prune_unused:
        prune_res = prune_unused(root)
        if not args.json:
            print(
                f"VWA i18n prune: removed en={prune_res['removed_counts']['en']}, "
                f"ja={prune_res['removed_counts']['ja']}"
            )

    report = audit_i18n(root)
    unused_report = audit_unused(root) if args.audit_unused else None
    if unused_report is not None:
        report["unused"] = unused_report

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"VWA i18n audit: catalog(en={report['catalog_counts']['en']}, ja={report['catalog_counts']['ja']}) | "
            f"extracted={report['extracted_unique_cjk_keys']} unique CJK keys "
            f"({report['extracted_python_files']} py, {report['extracted_qml_files']} qml) | "
            f"missing(en={report['missing_counts']['en']}, ja={report['missing_counts']['ja']}) | "
            f"concat_warnings={report['concat_antipattern_count']} | "
            f"catalog_errors={len(report['catalog_errors'])}"
        )
        if report["catalog_errors"]:
            print("Catalog errors:")
            for err in report["catalog_errors"][:30]:
                print(f"  - {err}")
        if args.missing is not None:
            filt = "" if args.missing == "*" else args.missing.lower()
            for rel, keys in report["missing_by_file"]["en"].items():
                if filt and filt not in rel.lower():
                    continue
                print(f"\n[{rel}] ({len(keys)} missing):")
                for k in keys:
                    print(f"  {k!r}")
        if unused_report is not None:
            print(
                f"VWA i18n unused: unique={unused_report['unused_total_unique']} "
                f"(en={unused_report['unused_counts']['en']}, ja={unused_report['unused_counts']['ja']})"
            )
            for mod, keys in unused_report["unused_by_module"]["en"].items():
                print(f"  [{mod}.json] ({len(keys)} unused): {keys[:5]}")

    if args.check:
        failed = False
        if report["catalog_errors"]:
            failed = True
        if args.max_missing_en is not None and report["missing_counts"]["en"] > args.max_missing_en:
            print(
                f"FAIL: missing en keys ({report['missing_counts']['en']}) > max ({args.max_missing_en})",
                file=sys.stderr,
            )
            failed = True
        if args.max_missing_ja is not None and report["missing_counts"]["ja"] > args.max_missing_ja:
            print(
                f"FAIL: missing ja keys ({report['missing_counts']['ja']}) > max ({args.max_missing_ja})",
                file=sys.stderr,
            )
            failed = True
        if unused_report is not None and unused_report["unused_total_unique"] > 0:
            print(
                f"FAIL: unused i18n keys ({unused_report['unused_total_unique']}) > 0",
                file=sys.stderr,
            )
            failed = True
        return 1 if failed else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
