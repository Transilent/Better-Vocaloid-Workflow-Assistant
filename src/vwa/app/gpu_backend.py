"""Unified GPU capability probe and cross-vendor (AMD/NVIDIA/Intel) backend helpers.

Pure Python, zero Qt dependencies. Centralizes DXGI adapter discovery (including
AMD APU 780M/890M shared-memory eligibility) and ONNX Runtime DirectML / WebGPU
provider probing without breaking legacy ``dml`` / ``cuda`` configurations.
"""
from __future__ import annotations

from functools import lru_cache
import sys
from typing import Any

from vwa.app import runtime_devices

VENDOR_AMD = 0x1002
VENDOR_NVIDIA = 0x10DE
VENDOR_INTEL = 0x8086
VENDOR_LABELS = {
    VENDOR_AMD: 'AMD',
    VENDOR_NVIDIA: 'NVIDIA',
    VENDOR_INTEL: 'Intel',
}


def vendor_name(vendor_id: int, adapter_name: str = '') -> str:
    if vendor_id in VENDOR_LABELS:
        return VENDOR_LABELS[vendor_id]
    lowered = str(adapter_name or '').casefold()
    if 'amd' in lowered or 'radeon' in lowered:
        return 'AMD'
    if 'nvidia' in lowered or 'geforce' in lowered or 'rtx' in lowered:
        return 'NVIDIA'
    if 'intel' in lowered:
        return 'Intel'
    return 'Unknown'


def _serialize_adapter(adapter: Any) -> dict[str, Any]:
    vid = int(getattr(adapter, 'vendor_id', 0) or 0)
    name = str(getattr(adapter, 'name', '') or '')
    dedicated = int(getattr(adapter, 'dedicated_vram_bytes', 0) or 0)
    shared = int(getattr(adapter, 'shared_vram_bytes', 0) or 0)
    return {
        'index': int(getattr(adapter, 'index', 0)),
        'name': name,
        'vendor_id': vid,
        'vendor': vendor_name(vid, name),
        'dedicated_vram_bytes': dedicated,
        'shared_vram_bytes': shared,
        'is_software': bool(getattr(adapter, 'is_software', False)),
        'is_apu_eligible': bool(getattr(adapter, 'is_apu_eligible', dedicated >= (1 << 30))),
    }


def _probe_onnxruntime() -> dict[str, Any]:
    try:
        import onnxruntime as ort
    except ImportError as exc:
        return {
            'available': False,
            'webgpu_available': False,
            'dml_available': False,
            'version': '',
            'providers': [],
            'ep_devices': [],
            'error': str(exc),
        }
    providers = list(ort.get_available_providers())
    ep_devices: list[dict[str, Any]] = []
    get_ep_devices = getattr(ort, 'get_ep_devices', None)
    if callable(get_ep_devices):
        try:
            for item in get_ep_devices():
                if getattr(item, 'ep_name', '') != 'WebGpuExecutionProvider':
                    continue
                device = getattr(item, 'device', None)
                meta = dict(getattr(device, 'metadata', None) or {})
                ep_devices.append({
                    'vendor': str(getattr(device, 'vendor', '') or ''),
                    'description': str(meta.get('Description', '') or ''),
                    'discrete': str(meta.get('Discrete', '0')) == '1',
                    'dxgi_adapter_number': meta.get('DxgiAdapterNumber'),
                    'video_memory': str(meta.get('DxgiVideoMemory', '') or ''),
                })
        except RuntimeError:
            ep_devices = []
    webgpu = 'WebGpuExecutionProvider' in providers
    dml = 'DmlExecutionProvider' in providers
    return {
        'available': webgpu or dml,
        'webgpu_available': webgpu,
        'dml_available': dml,
        'version': str(getattr(ort, '__version__', '')),
        'providers': providers,
        'ep_devices': ep_devices,
        'error': '',
    }


def probe_gpu_environment() -> dict[str, Any]:
    """Inspect local GPUs and ONNX Runtime DirectML/WebGPU readiness for diagnostics & UI."""
    dxgi_adapters = [_serialize_adapter(a) for a in runtime_devices.adapters() if not a.is_software]
    ort_info = _probe_onnxruntime()
    preferred_raw = None
    try:
        preferred_raw = runtime_devices.preferred_gpu_adapter()
    except ValueError:
        preferred_raw = None
    preferred = _serialize_adapter(preferred_raw) if preferred_raw is not None else None
    webgpu_ready = bool(
        ort_info['webgpu_available']
        and (preferred is not None or bool(ort_info['ep_devices']) or sys.platform != 'win32')
    )
    dml_ready = bool(ort_info['dml_available'] and preferred is not None)
    has_amd = any(a['vendor'] == 'AMD' for a in dxgi_adapters) or any(
        'amd' in (d['vendor'] + ' ' + d['description']).casefold() for d in ort_info['ep_devices']
    )
    if webgpu_ready:
        recommended = 'webgpu'
    elif dml_ready:
        recommended = 'dml'
    else:
        recommended = 'cpu'
    return {
        'platform': sys.platform,
        'recommended_device': recommended,
        'webgpu_ready': webgpu_ready,
        'dml_ready': dml_ready,
        'has_amd_gpu': has_amd,
        'preferred_adapter': preferred,
        'adapters': dxgi_adapters,
        'onnxruntime': ort_info,
    }


def recommend_roformer_onnx() -> dict[str, Any]:
    """Recommend experimental BS-RoFormer ONNX only for AMD GPUs without NVIDIA CUDA dGPU.

    VRAM tiers (only 10s FP16 and 20s FP16 are offered):
      - >= 11 GiB dedicated VRAM -> ``fp16`` (20s FP16)
      - <= 10 GiB dedicated VRAM or APU -> ``fp16_10s`` (10s FP16)
    """
    try:
        hardware = [_serialize_adapter(a) for a in runtime_devices.adapters() if not a.is_software]
    except (OSError, RuntimeError, ValueError):
        hardware = []
    amd = [a for a in hardware if a['vendor'] == 'AMD']
    nvidia_discrete = [a for a in hardware if a['vendor'] == 'NVIDIA' and a['dedicated_vram_bytes'] >= (2 << 30)]
    max_dedicated_bytes = max((a['dedicated_vram_bytes'] for a in hardware), default=0)
    max_dedicated_gib = round(max_dedicated_bytes / float(1 << 30), 1)
    if amd and not nvidia_discrete:
        best_amd = max(amd, key=lambda a: (a['dedicated_vram_bytes'], a['shared_vram_bytes']))
        amd_vram_gib = round(best_amd['dedicated_vram_bytes'] / float(1 << 30), 1)
        precision = 'fp16' if best_amd['dedicated_vram_bytes'] >= (11 << 30) else 'fp16_10s'
        tier_label = '20s FP16' if precision == 'fp16' else '10s FP16'
        return {
            'recommend_onnx': True,
            'has_amd_gpu': True,
            'has_nvidia_discrete': False,
            'recommended_precision': precision,
            'gpu_name': best_amd['name'],
            'vram_gib': amd_vram_gib,
            'max_dedicated_vram_gib': max_dedicated_gib,
            'reason': f"检测到 AMD 显卡（{best_amd['name']} · 独立显存 {amd_vram_gib:.1f} GiB），推荐下载实验性 {tier_label}。",
        }
    if nvidia_discrete:
        best_nv = max(nvidia_discrete, key=lambda a: a['dedicated_vram_bytes'])
        nv_vram_gib = round(best_nv['dedicated_vram_bytes'] / float(1 << 30), 1)
        precision = 'fp16' if best_nv['dedicated_vram_bytes'] >= (11 << 30) else 'fp16_10s'
        return {
            'recommend_onnx': False,
            'has_amd_gpu': bool(amd),
            'has_nvidia_discrete': True,
            'recommended_precision': precision,
            'gpu_name': best_nv['name'],
            'vram_gib': nv_vram_gib,
            'max_dedicated_vram_gib': max_dedicated_gib,
            'reason': f"当前检测到 NVIDIA 独显（{best_nv['name']}），推荐安装「高质分离与去混响套装」（Mel-Band RoFormer 三轨 · WebGPU 加速）。",
        }
    precision = 'fp16' if max_dedicated_bytes >= (11 << 30) else 'fp16_10s'
    return {
        'recommend_onnx': False,
        'has_amd_gpu': False,
        'has_nvidia_discrete': False,
        'recommended_precision': precision,
        'gpu_name': hardware[0]['name'] if hardware else '',
        'vram_gib': max_dedicated_gib,
        'max_dedicated_vram_gib': max_dedicated_gib,
        'reason': '未检测到 AMD 显卡；默认不启用，仅供实验性测试。',
    }


def adapter_choices() -> list[dict[str, Any]]:
    """Return UI-friendly GPU adapter choices with real hardware names when available."""
    rows: list[dict[str, Any]] = [{'label': '自动选择', 'value': 'auto'}]
    hardware = [a for a in runtime_devices.adapters() if not a.is_software]
    if hardware:
        for adapter in hardware:
            vram_gib = adapter.dedicated_vram_bytes / float(1 << 30)
            shared_gib = adapter.shared_vram_bytes / float(1 << 30)
            if vram_gib >= 0.5:
                mem_label = f"{vram_gib:.1f} GiB"
            elif shared_gib >= 0.5:
                mem_label = f"共享 {shared_gib:.1f} GiB"
            else:
                mem_label = f"{vram_gib:.1f} GiB"
            label = f"{adapter.index}: {adapter.name} ({mem_label})"
            rows.append({'label': label, 'value': int(adapter.index)})
        return rows
    for index in range(8):
        rows.append({'label': f'适配器 {index}', 'value': index})
    return rows


@lru_cache(maxsize=1)
def detect_hardware_adapters() -> tuple[dict[str, Any], ...]:
    """Cached lightweight DXGI-only hardware GPU list (zero ONNX/PyTorch imports)."""
    try:
        items = runtime_devices.adapters()
    except (OSError, RuntimeError, ValueError, AttributeError):
        return ()
    return tuple(_serialize_adapter(a) for a in (items or ()) if not getattr(a, 'is_software', False))


def describe_shell_accelerator(
    gpu_preference: str = 'auto',
    *,
    cuda_ready: bool = False,
    adapters: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    webgpu_runtime_ready: bool = False,
) -> dict[str, Any]:
    """Summarize the effective compute accelerator for shell status, settings, and pills."""
    pref = str(gpu_preference or 'auto').strip().lower()
    if pref not in ('auto', 'cuda', 'webgpu', 'dml', 'cpu'):
        pref = 'auto'
    if pref == 'cpu':
        return {'label': 'CPU', 'badge': 'CPU', 'gpu_active': False, 'gpu_name': '', 'vendor': ''}

    hardware = list(detect_hardware_adapters() if adapters is None else adapters)
    hardware = [row for row in hardware if not row.get('is_software')]
    nvidia = [row for row in hardware if row.get('vendor') == 'NVIDIA']
    best_nv = max(
        nvidia,
        key=lambda a: (int(a.get('dedicated_vram_bytes') or 0), int(a.get('shared_vram_bytes') or 0)),
        default=None,
    )
    best = max(
        hardware,
        key=lambda a: (int(a.get('dedicated_vram_bytes') or 0), int(a.get('shared_vram_bytes') or 0)),
        default=None,
    )

    if best is None and not cuda_ready:
        return {'label': 'CPU', 'badge': 'CPU', 'gpu_active': False, 'gpu_name': '', 'vendor': ''}

    def _vendor_prefix(adapter: dict[str, Any] | None) -> str:
        raw = str((adapter or {}).get('vendor') or '').strip()
        return '' if raw in ('', 'Unknown') else raw

    if pref == 'cuda' and (cuda_ready or best_nv is not None):
        chosen = best_nv or best
        return {
            'label': 'NVIDIA CUDA',
            'badge': 'CUDA',
            'gpu_active': True,
            'gpu_name': str((chosen or {}).get('name') or ''),
            'vendor': 'NVIDIA',
        }

    if pref == 'webgpu':
        vendor = _vendor_prefix(best)
        label = f'{vendor} WebGPU / DirectML'.strip() if vendor else 'WebGPU / DirectML'
        return {
            'label': label,
            'badge': 'WebGPU',
            'gpu_active': True,
            'gpu_name': str((best or {}).get('name') or ''),
            'vendor': vendor,
        }

    if pref == 'dml':
        vendor = _vendor_prefix(best)
        label = f'{vendor} DirectML'.strip() if vendor else 'DirectML'
        return {
            'label': label,
            'badge': 'DirectML',
            'gpu_active': True,
            'gpu_name': str((best or {}).get('name') or ''),
            'vendor': vendor,
        }

    # pref == 'auto', or pref == 'cuda' on a non-NVIDIA machine (AMD/Intel GPU present)
    if pref == 'auto' and cuda_ready:
        chosen = best_nv or best
        return {
            'label': 'NVIDIA CUDA',
            'badge': 'CUDA',
            'gpu_active': True,
            'gpu_name': str((chosen or {}).get('name') or ''),
            'vendor': 'NVIDIA',
        }

    vendor = _vendor_prefix(best)
    if webgpu_runtime_ready:
        label = f'{vendor} WebGPU / DirectML'.strip() if vendor else 'WebGPU / DirectML'
        badge = 'WebGPU'
    else:
        label = f'{vendor} DirectML'.strip() if vendor else 'DirectML'
        badge = 'DirectML'
    return {
        'label': label,
        'badge': badge,
        'gpu_active': True,
        'gpu_name': str((best or {}).get('name') or ''),
        'vendor': vendor,
    }
