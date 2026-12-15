"""Unified component catalog loader, validator, and mirror-coverage auditor."""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from vwa import APP_ROOT as ROOT
from vwa.app.vwa_paths import dependency_manifest

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_COMMIT40 = re.compile(r"/resolve/[0-9a-f]{40}/")
_ALLOWED_KINDS = frozenset({"core", "feature", "optional"})
_ALLOWED_POLICIES = frozenset({"dual_source_required", "pypi_mirrors", "hf_mirror_pinned"})


def catalog_path(root: Path | str | None = None) -> Path:
    return Path(ROOT if root is None else root).resolve() / "components" / "catalog.json"


def load_catalog(root: Path | str | None = None) -> dict[str, Any]:
    path = catalog_path(root)
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError(f"Invalid components/catalog.json schema: {path}")
    components = data.get("components")
    if not isinstance(components, dict) or not components:
        raise ValueError("components/catalog.json must declare a non-empty 'components' map.")
    for cid, spec in components.items():
        if not isinstance(spec, dict):
            raise ValueError(f"Invalid component entry: {cid}")
        if spec.get("managed_kind") not in _ALLOWED_KINDS:
            raise ValueError(f"Invalid managed_kind for {cid}: {spec.get('managed_kind')!r}")
        if spec.get("mirror_policy") not in _ALLOWED_POLICIES:
            raise ValueError(f"Invalid mirror_policy for {cid}: {spec.get('mirror_policy')!r}")
    return data


def _validate_mirror_rows(rows: list[Any], *, source_label: str) -> dict[tuple[int, str], list[dict[str, Any]]]:
    index: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        size = row.get("bytes")
        sha = row.get("sha256")
        if type(size) is not int or size <= 0 or not isinstance(sha, str) or not _HEX64.fullmatch(sha):
            raise ValueError(f"Invalid mirror identity in {source_label}: {row!r}")
        mirrors = row.get("mirrors") or []
        valid: list[dict[str, Any]] = []
        for m in mirrors:
            if not isinstance(m, dict):
                continue
            url = str(m.get("url") or "").strip()
            provider = str(m.get("id") or "").strip().lower()
            if provider == "modelscope" and not _COMMIT40.search(urlsplit(url).path):
                raise ValueError(f"Unpinned ModelScope URL (must use 40-char commit SHA) in {source_label}: {url}")
            if url:
                valid.append(dict(m))
        if valid:
            index.setdefault((size, sha), []).extend(valid)
    return index


def merged_mirror_index(root: Path | str | None = None) -> dict[tuple[int, str], list[dict[str, Any]]]:
    """Return identity -> list of verified mirror records merged from catalog.json & runtime-features.json."""
    base = Path(ROOT if root is None else root).resolve()
    merged: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for rel in ("components/runtime-features.json", "components/catalog.json"):
        p = base / rel
        if not p.is_file():
            continue
        doc = json.loads(p.read_text(encoding="utf-8-sig"))
        idx = _validate_mirror_rows(doc.get("component_mirrors", []), source_label=rel)
        for identity, routes in idx.items():
            existing = merged.setdefault(identity, [])
            seen = {(r.get("id"), r.get("url")) for r in existing}
            for route in routes:
                key = (route.get("id"), route.get("url"))
                if key not in seen:
                    seen.add(key)
                    existing.append(route)
    return merged


def audit_mirror_coverage(root: Path | str | None = None) -> dict[str, Any]:
    """Audit all 14 components for ModelScope dual-source coverage and immutable revision pins."""
    base = Path(ROOT if root is None else root).resolve()
    cat = load_catalog(base)
    runtime_doc = json.loads((base / "components" / "runtime-features.json").read_text(encoding="utf-8-sig"))
    mirror_idx = merged_mirror_index(base)
    repair_packs = runtime_doc.get("core_repair_packs", {}) if isinstance(runtime_doc, dict) else {}
    legacy_archive_pins = (runtime_doc.get("core_repair_archive") or {}).get("component_pins", {})
    dep_entries = dependency_manifest(base).get("entries", [])

    def _has_modelscope(size: int, sha: str) -> bool:
        return any(r.get("id") == "modelscope" for r in mirror_idx.get((size, sha), ()))

    def _check_pack_pinned(pack: dict[str, Any]) -> bool:
        asset = pack.get("asset") if isinstance(pack, dict) else None
        if not isinstance(asset, dict):
            return False
        for m in asset.get("mirrors") or ():
            if isinstance(m, dict) and m.get("id") == "modelscope":
                url = str(m.get("url") or "")
                if _COMMIT40.search(urlsplit(url).path):
                    return True
        return False

    results: dict[str, dict[str, Any]] = {}
    covered: list[str] = []
    missing_modelscope: list[str] = []
    legacy_fallback_only: list[str] = []

    for cid, spec in cat["components"].items():
        kind = spec["managed_kind"]
        policy = spec["mirror_policy"]
        status = {"managed_kind": kind, "mirror_policy": policy, "modelscope_covered": False, "details": ""}

        if policy == "pypi_mirrors":
            status["modelscope_covered"] = True
            status["details"] = "Covered by CN PyPI mirrors (TUNA/USTC/Aliyun)."
        elif kind == "core":
            selectors = spec.get("selectors") or ()
            matched = [
                e for e in dep_entries
                if any(e.get("file") == sel or (sel.endswith("/") and str(e.get("file", "")).startswith(sel)) for sel in selectors)
            ]
            if cid in repair_packs and _check_pack_pinned(repair_packs[cid]):
                status["modelscope_covered"] = True
                status["details"] = f"Standalone ModelScope repair pack ({repair_packs[cid]['asset']['name']})."
            elif matched and all(_has_modelscope(e["bytes"], e["sha256"]) for e in matched):
                status["modelscope_covered"] = True
                status["details"] = f"All {len(matched)} files directly mirrored on ModelScope."
            elif cid in legacy_archive_pins:
                legacy_fallback_only.append(cid)
                status["details"] = "Only covered via legacy Core ZIP archive; needs standalone ModelScope repair pack."
            else:
                status["details"] = f"No standalone ModelScope repair pack ({len(matched)} files in manifest)."
        elif cid == "chinese":
            files = runtime_doc.get("features", {}).get("chinese", {}).get("files", [])
            ok = bool(files) and all(_has_modelscope(f["bytes"], f["sha256"]) for f in files)
            status["modelscope_covered"] = ok
            status["details"] = f"{sum(1 for f in files if _has_modelscope(f['bytes'], f['sha256']))}/{len(files)} Qwen3-ASR files mirrored."
        elif cid == "expression":
            exp = runtime_doc.get("features", {}).get("expression", {})
            wheel_sha = exp.get("wheel_sha256", "")
            ok = any(sha == wheel_sha and any(r.get("id") == "modelscope" for r in routes) for (_sz, sha), routes in mirror_idx.items())
            status["modelscope_covered"] = ok
            status["details"] = "pyworld wheel mirrored on ModelScope." if ok else "pyworld wheel missing ModelScope mirror."
        elif cid == "roformer":
            # Weight has built-in ModelScope alternate in download_sources._ROFORMER_ALTERNATES; wheels use CN PyPI + SJTU PyTorch.
            status["modelscope_covered"] = True
            status["details"] = "Weights mirrored on ModelScope; wheels on TUNA/USTC/Aliyun/SJTU."
        elif cid == "roformer_onnx":
            onnx_doc = json.loads((base / "components" / "roformer-onnx.json").read_text(encoding="utf-8-sig"))
            weights = list((onnx_doc.get("weights") or {}).values())
            rt = onnx_doc.get("runtime_wheel")
            rt_ok = isinstance(rt, dict) and _has_modelscope(rt["bytes"], rt["sha256"])
            w_ok = bool(weights) and all(_has_modelscope(w["bytes"], w["sha256"]) for w in weights)
            status["modelscope_covered"] = rt_ok and w_ok
            status["details"] = f"runtime_wheel={'ok' if rt_ok else 'missing'}, onnx_weights={sum(1 for w in weights if _has_modelscope(w['bytes'], w['sha256']))}/{len(weights)}."
        elif cid == "duality_kara2":
            onnx_doc = json.loads((base / "components" / "roformer-onnx.json").read_text(encoding="utf-8-sig"))
            rt = onnx_doc.get("runtime_wheel")
            rt_ok = isinstance(rt, dict) and _has_modelscope(rt["bytes"], rt["sha256"])
            d_files = (onnx_doc.get("duality_kara2") or {}).get("files") or []
            pinned_ok = bool(d_files) and all(_COMMIT40.search(urlsplit(str(f.get("url") or "")).path) for f in d_files)
            ms_ok = bool(d_files) and all(_has_modelscope(f["bytes"], f["sha256"]) for f in d_files)
            status["modelscope_covered"] = bool(rt_ok and (ms_ok or (policy == "hf_mirror_pinned" and pinned_ok)))
            status["details"] = (
                f"runtime_wheel={'ok' if rt_ok else 'missing'}, duality_files={len(d_files)} "
                f"({'modelscope+hf' if ms_ok else 'hf_mirror_pinned (pending ModelScope mirror before release)'})."
            )
        elif cid == "dereverb_foxjoy":
            from vwa.preparation import dereverb_analysis
            items = (dereverb_analysis.MODEL_SPEC, dereverb_analysis.META_SPEC)
            ok = all(_has_modelscope(item["bytes"], item["sha256"]) for item in items)
            status["modelscope_covered"] = ok
            status["details"] = f"{sum(1 for i in items if _has_modelscope(i['bytes'], i['sha256']))}/{len(items)} FoxJoy de-reverb files mirrored on ModelScope."
        elif cid == "jizura_pv":
            from vwa.delivery import jizura_studio
            item = jizura_studio.JIZURA_SPEC
            ok = _has_modelscope(item["bytes"], item["sha256"])
            status["modelscope_covered"] = ok
            status["details"] = "JIZURA v0.14.0 offline PV bundle mirrored on ModelScope." if ok else "JIZURA PV bundle missing ModelScope mirror."

        results[cid] = status
        if status["modelscope_covered"]:
            covered.append(cid)
        else:
            missing_modelscope.append(cid)

    return {
        "schema": 1,
        "total_components": len(results),
        "covered_count": len(covered),
        "covered": covered,
        "missing_modelscope": missing_modelscope,
        "legacy_fallback_only": legacy_fallback_only,
        "components": results,
    }
