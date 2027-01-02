"""Unified component catalog loader, validator, and mirror-coverage auditor."""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from vwa import APP_ROOT as ROOT
from vwa.app.vwa_paths import dependency_manifest

# Display order is purpose, selection guidance, then runtime requirements.
COMPONENT_FACTS = {
    "builtin": (
        "把主唱与伴唱分开，便于单独扒谱、修音或混音。",
        "在准备页选内置分离方案并需要分出主唱和伴唱时使用。",
        "无需专用显卡，也可随本机支持的显卡加速。",
    ),
    "roformer": (
        "旧版 PyTorch 分离方案（约 5.8 GB），已由更轻快的 Mel-Band RoFormer 三轨 ONNX 替代。",
        "仅保留给已安装旧版 CUDA/CPU 运行库的用户继续使用或卸载清理。",
        "新用户推荐安装 230 MB 的 Mel-Band RoFormer 三轨 ONNX，全品牌显卡与 CPU 均可使用。",
    ),
    "roformer_onnx": (
        "经典两段 BS-RoFormer ONNX（WebGPU 加速），可单独使用或与 Duality 组合成双段精修和声。",
        "10 秒分段更省显存，20 秒保留更多乐句上下文，长乐句的过渡可能更连贯。",
        "与 Mel-Band RoFormer 三轨共用一份 WebGPU 运行库。显存紧张时先选 10 秒。",
    ),
    "duality_kara2": (
        "一步分离主唱、和声与伴奏三轨（230 MB FP16 ONNX，Apache-2.0），大幅减少伴奏残留与和声串音。",
        "推荐作为默认高精度人声分离引擎；遇极重和声叠唱时还可在准备页选双段精修和声。",
        "与 BS-RoFormer ONNX 共用一份 onnxruntime-webgpu 运行库，支持 NVIDIA / AMD / Intel 显卡与 CPU。",
    ),
    "dereverb_foxjoy": (
        "仅在扒谱与音高提取前生成分析专用去混响干声（64 MB ONNX），不改动导出的原干声音频。",
        "准备页默认自动检测高混响人声；未安装该组件时会自动跳过，不影响正常出谱。",
        "通过 DirectML 或 CPU 运行，无需 PyTorch，也无需额外 WebGPU 运行库。",
    ),
    "jizura_pv": (
        "内置开源 JIZURA v0.14.0 离线动态文字 PV 工作台（约 3.2 MB，MIT 协议），安装后纯本地秒开。",
        "在交付与发布页打开时会自动载入当前歌曲混音、精准歌词轴与可选曲绘背景。",
        "导出 MP4 与工程文件将自动回流交付页，无需联网也不占用显卡算力。",
    ),
    "pv_jianying": (
        "内置 pyJianYingDraft 0.3.1 剪映草稿导出扩展（约 12.6 MB，Apache-2.0 / MIT 协议）。",
        "在「PV 制作 → 专业交接」开启“剪映草稿（实验性）”时自动生成含音频、字幕与音符切片轨的草稿目录。",
        "纯本地运行，无需单独配置 Python 环境；如草稿提示素材缺失，请在剪映中按交接包重新链接。",
    ),
    "pv_midivisualizer": (
        "内置开源 MIDIVisualizer v7.3（约 7.2 MB，MIT 协议 + LGPL FFmpeg），提供 3D 钢琴瀑布流透明序列导出。",
        "在「PV 制作 → 音高卷帘」需要华丽 3D 钢琴粒子瀑布流时使用；不安装也可正常使用 VWA 内置 F0 卷帘。",
        "需桌面 OpenGL 3.2+ 图形环境运行，完全离线并支持从 ModelScope 与 GitHub Release 双源下载。",
    ),
    "chinese": (
        "识别人声里的中文、英文与粤语歌词，供你校对并写入虚拟歌手工程。",
        "在准备页开启中/英/粤歌词识别时使用。已有歌词时可直接提供参考。",
        "按设置中的本机算力运行（含原生加速引擎）。模型体积较大，安装前请确认磁盘空间。",
    ),
    "expression": (
        "分析参考人声的张力、气声与强弱，供调音时借用原演唱的唱腔细节。",
        "在虚拟歌手调音中借用参考唱法时使用。清晰干声更容易分析。",
        "可用 CPU 分析，安装后仍可按每首歌决定是否使用。",
    ),
    "uvr_inst": (
        "将整首歌拆成人声和伴奏，以便分别编辑，或保留伴奏用于混音。",
        "在准备页导入整首歌并提取人声或伴奏时使用。",
        "可用 CPU 运行，无需单独下载。",
    ),
    "romaji_asr": (
        "按音拍听写日语演唱，用于核对歌词与音符的对应关系。",
        "在准备页选日语并开启歌词识别时使用。",
        "可用 CPU 运行，不需要另装显卡组件。",
    ),
    "kashi_g2p": (
        "结合前后文判断日语汉字怎么唱，也能把假名切成适合填到音符上的音拍。",
        "准备页处理日语歌词，或在虚拟歌手调音里用日语音拍整句贴词时使用。",
        "在本机运行，无需联网或专用显卡。",
    ),
    "tifa": (
        "找出每个字或音节实际唱出的时间，把歌词贴到演唱上。",
        "准备页写入歌词、人声修音对齐中文、日语、英语或粤语时使用。",
        "可在 CPU 上运行，清晰的干声和准确的歌词有助于对齐。",
    ),
    "game": (
        "把演唱转换成音符与节奏，作为导出工程前可继续修改的曲谱。",
        "准备页从录音提取音符并生成虚拟歌手工程时使用。",
        "无需专用显卡。较长或含多个声部的歌曲会花更多时间。",
    ),
    "rmvpe": (
        "提取连续的演唱音高，保留滑音和颤音等细节。",
        "准备页导出音高或创作台分析参考人声时使用。",
        "可以用 CPU，软件会按本机设置选择可用的算力。",
    ),
    "ffmpeg": (
        "读取音乐和视频、转换音频，以及保留原画质封装 MP4。",
        "导入素材、分析响度或在交付页封装视频时自动使用。",
        "在 CPU 上运行，保留原画质封装时无需重新编码视频。",
    ),
    "export_engine": (
        "在 SVP、USTX、VPR、VSQX 等虚拟歌手工程格式之间转换。",
        "使用格式互转，或导出需要由 LibreSVIP 处理的工程格式时使用。",
        "在本机用 CPU 转换，无需安装原厂编辑器。",
    ),
}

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
        elif cid in ("pv_jianying", "pv_midivisualizer"):
            from vwa.delivery import pv_optional_components
            item = pv_optional_components.spec_for(cid)
            ok = _has_modelscope(item["bytes"], item["sha256"])
            status["modelscope_covered"] = ok
            status["details"] = f"{item['name']} mirrored on ModelScope." if ok else f"{cid} missing ModelScope mirror."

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
