"""Declarative capability & language component bundles over atomic VWA components.

Bundles never duplicate weights or create monolithic archives: each bundle
projects real-time delta readiness, honest remaining download size, disk
preflight headroom, and an ordered queue of missing atomic component IDs for
``component_operations.install()``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping


@dataclass(frozen=True)
class ComponentBundleSpec:
    id: str
    group: str
    group_label: str
    title: str
    badge: str
    summary: str
    components: tuple[str, ...]
    # Core transcription components are only shown as sub-chips when missing
    # (e.g. Core portable edition), keeping JPN/Full cards crisp and focused.
    implicit_core: tuple[str, ...] = ()


BUNDLES: tuple[ComponentBundleSpec, ...] = (
    ComponentBundleSpec(
        id='hq_separation',
        group='capability',
        group_label='能力套件',
        title='高质分离与去混响套装',
        badge='推荐',
        summary='一步三轨人声分离（Duality+KARA2）+ 高混响自动去混响分析（FoxJoy），显著提升扒谱与音高纯度。',
        components=('duality_kara2', 'dereverb_foxjoy'),
    ),
    ComponentBundleSpec(
        id='harmony_refine',
        group='capability',
        group_label='能力套件',
        title='双段精修和声扩展',
        badge='高阶',
        summary='在三轨分离基础上叠加 BS-RoFormer ONNX 和声精修，共用同一份 WebGPU 运行库，专治多层叠唱。',
        components=('duality_kara2', 'roformer_onnx'),
    ),
    ComponentBundleSpec(
        id='lang_zh_en_yue',
        group='language',
        group_label='语言包',
        title='中 / 英 / 粤歌词识别包',
        badge='语言',
        summary='安装 Qwen3-ASR 1.7B 与原生加速引擎；Core 精简版将同时补齐扒谱与对齐核心模型。',
        components=('chinese', 'tifa', 'game', 'rmvpe'),
        implicit_core=('tifa', 'game', 'rmvpe'),
    ),
    ComponentBundleSpec(
        id='lang_ja',
        group='language',
        group_label='语言包',
        title='日语歌词识别与读音包',
        badge='语言',
        summary='包含日语按拍听写（RomajiASR）与汉字读音（kashi-g2p）；JPN/完整版已内置，Core 版可一键补齐。',
        components=('romaji_asr', 'kashi_g2p', 'tifa', 'game', 'rmvpe'),
        implicit_core=('tifa', 'game', 'rmvpe'),
    ),
)

BUNDLE_BY_ID: dict[str, ComponentBundleSpec] = {spec.id: spec for spec in BUNDLES}
BUNDLE_IDS: tuple[str, ...] = tuple(spec.id for spec in BUNDLES)

_STATUS_TEXT = {
    'ready': '已就绪',
    'partial': '部分就绪',
    'missing': '未安装',
    'damaged': '需要修复',
}


def _shared_webgpu_wheel_bytes() -> int:
    try:
        from vwa.preparation import ort_webgpu_runtime

        if ort_webgpu_runtime.status().get('ready'):
            return 0
        return int(ort_webgpu_runtime.wheel_spec().get('bytes') or 0)
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        return 0


def _nonneg_int(value: Any) -> int:
    return value if type(value) is int and value >= 0 else 0


def project_bundle(
    spec: ComponentBundleSpec,
    by_id: Mapping[str, Mapping[str, Any]],
    *,
    shared_wheel_bytes: int | None = None,
) -> dict[str, Any]:
    """Project one bundle's readiness, delta download bytes, and install queue."""
    ready_ids: list[str] = []
    missing_ids: list[str] = []
    damaged_ids: list[str] = []
    installable_ids: list[str] = []
    items: list[dict[str, Any]] = []

    download_bytes = 0
    reserve_bytes = 0
    free_bytes: int | None = None

    for cid in spec.components:
        row = by_id.get(cid)
        if not row:
            continue
        row_status = str(row.get('status') or 'missing')
        is_ready = row_status == 'ready'
        if is_ready:
            ready_ids.append(cid)
        else:
            missing_ids.append(cid)
            if row_status in ('damaged', 'error'):
                damaged_ids.append(cid)
            if row.get('can_install'):
                installable_ids.append(cid)
                dl = _nonneg_int(row.get('download_bytes'))
                if cid == 'chinese':
                    dl = max(0, dl - _nonneg_int(row.get('installed_bytes')))
                download_bytes += dl
                res = _nonneg_int(row.get('reserve_space')) or _nonneg_int(row.get('required_bytes')) or dl
                if cid == 'chinese':
                    res = max(dl, res - _nonneg_int(row.get('installed_bytes')))
                reserve_bytes += res
                row_free = row.get('free_space')
                if row_free is None:
                    row_free = (row.get('health') or {}).get('volume', {}).get('free_bytes')
                if type(row_free) is int and row_free >= 0:
                    free_bytes = row_free if free_bytes is None else min(free_bytes, row_free)

        # Hide implicit core dependencies from chip list once already satisfied so
        # JPN/Full cards stay focused on the language models themselves.
        if cid in spec.implicit_core and is_ready:
            continue
        items.append({
            'id': cid,
            'title': str(row.get('title') or cid),
            'status': row_status,
            'status_text': str(row.get('status_text') or _STATUS_TEXT.get(row_status, '')),
            'download_bytes': _nonneg_int(row.get('download_bytes')),
            'can_install': bool(row.get('can_install')),
        })

    # Deduplicate shared onnxruntime-webgpu wheel when both RoFormer ONNX
    # weights are queued together on a fresh machine.
    if 'duality_kara2' in installable_ids and 'roformer_onnx' in installable_ids:
        dedup = _shared_webgpu_wheel_bytes() if shared_wheel_bytes is None else max(0, int(shared_wheel_bytes))
        if dedup > 0:
            download_bytes = max(0, download_bytes - dedup)
            reserve_bytes = max(download_bytes, reserve_bytes - dedup)

    total = len(ready_ids) + len(missing_ids)
    if total > 0 and not missing_ids:
        status = 'ready'
    elif damaged_ids:
        status = 'damaged'
    elif ready_ids:
        status = 'partial'
    else:
        status = 'missing'

    low_space = type(free_bytes) is int and reserve_bytes > 0 and free_bytes < reserve_bytes
    return {
        'id': spec.id,
        'group': spec.group,
        'group_label': spec.group_label,
        'title': spec.title,
        'badge': spec.badge,
        'summary': spec.summary,
        'components': list(spec.components),
        'ready_ids': ready_ids,
        'missing_ids': missing_ids,
        'installable_ids': installable_ids,
        'status': status,
        'status_text': _STATUS_TEXT[status],
        'installed_count': len(ready_ids),
        'total_count': total,
        'download_bytes': download_bytes,
        'reserve_bytes': reserve_bytes,
        'free_bytes': free_bytes,
        'low_space': low_space,
        'can_install': bool(installable_ids),
        'items': items,
    }


def project_bundles(
    rows: Iterable[Mapping[str, Any]],
    *,
    shared_wheel_bytes: int | None = None,
) -> list[dict[str, Any]]:
    """Project all capability & language bundles from current component catalog rows."""
    by_id = {str(row['id']): row for row in rows if isinstance(row, Mapping) and row.get('id')}
    if not by_id:
        return []
    dedup = _shared_webgpu_wheel_bytes() if shared_wheel_bytes is None else shared_wheel_bytes
    return [project_bundle(spec, by_id, shared_wheel_bytes=dedup) for spec in BUNDLES]


def bundle_for_missing(missing_ids: Iterable[str]) -> str:
    """Return a bundle ID when a missing set clearly maps to a multi-item bundle."""
    missing = set(missing_ids)
    if not missing:
        return ''
    if {'duality_kara2', 'roformer_onnx'} <= missing:
        return 'harmony_refine'
    if {'duality_kara2', 'dereverb_foxjoy'} <= missing:
        return 'hq_separation'
    if 'chinese' in missing and len(missing & {'tifa', 'game', 'rmvpe'}) >= 1:
        return 'lang_zh_en_yue'
    if len(missing & {'romaji_asr', 'kashi_g2p'}) >= 2 or (
        bool(missing & {'romaji_asr', 'kashi_g2p'}) and bool(missing & {'tifa', 'game', 'rmvpe'})
    ):
        return 'lang_ja'
    return ''


__all__ = [
    'BUNDLES',
    'BUNDLE_BY_ID',
    'BUNDLE_IDS',
    'ComponentBundleSpec',
    'bundle_for_missing',
    'project_bundle',
    'project_bundles',
]
