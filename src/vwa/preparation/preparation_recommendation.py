"""Local preparation plan using existing execution choices and component receipts."""
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import shutil

from vwa.app import component_operations, gpu_backend, runtime_devices
from vwa.app.common import ROOT, output_directory
from vwa.preparation.preparation_languages import PROFILES, QWEN_FEATURE

_GIB = 1024**3
_OUTPUT_HEADROOM = 512 * 1024**2


@dataclass(frozen=True)
class Resources:
    ram: int | None = None
    output_free: int | None = None
    install_free: int | None = None
    vendor: str = ''
    vram: int | None = None
    shared: int | None = None
    dml: bool | None = None
    cuda: bool = False
    amd_onnx: bool = False
    precision: str = ''
    preference: str = 'auto'


def _free_bytes(path):
    path = Path(path)
    if path.drive.startswith(('\\\\', '//')) or (
            os.name == 'nt' and path.anchor and ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4):
        return None
    try:
        for parent in (path, *path.parents):
            if parent.is_dir():
                return shutil.disk_usage(parent).free
    except OSError:
        pass
    return None


def _cuda_128_driver():
    if os.name != 'nt':
        return False
    try:
        driver = ctypes.WinDLL('nvcuda.dll')
        version, devices = ctypes.c_int(), ctypes.c_int()
        return (driver.cuInit(0) == 0 and driver.cuDriverGetVersion(ctypes.byref(version)) == 0
                and version.value >= 12080 and driver.cuDeviceGetCount(ctypes.byref(devices)) == 0
                and devices.value > 0)
    except (OSError, AttributeError):
        return False


def local_resources(draft, preference):
    """Inspect local metadata and system capacity, without opening models."""
    try:
        gpu = gpu_backend.probe_gpu_environment()
    except (OSError, RuntimeError, ValueError, AttributeError):
        gpu = {}
    preferred = gpu.get('preferred_adapter') or {}
    requested = draft.fields['dml_adapter']
    adapter = preferred if requested == 'auto' else next(
        (row for row in gpu.get('adapters', ()) if row['index'] == requested), {})
    vram = adapter.get('dedicated_vram_bytes')
    shared = adapter.get('shared_vram_bytes')
    vendor = adapter.get('vendor', '')
    nvidia = [row for row in gpu.get('adapters', ()) if row['vendor'] == 'NVIDIA']
    cuda_headroom = max((row['dedicated_vram_bytes'] for row in nvidia), default=0) >= 6 * _GIB
    try:
        onnx = gpu_backend.recommend_roformer_onnx()
    except (OSError, RuntimeError, ValueError, AttributeError):
        onnx = {}
    # ONNX chooses its packaged WebGPU runtime and preferred local precision itself.
    amd = bool(adapter and adapter == preferred and vendor == 'AMD' and onnx.get('recommend_onnx'))
    ram = runtime_devices.available_memory() or None
    return Resources(
        ram, _free_bytes(draft.fields['output_directory'] or output_directory()), _free_bytes(ROOT),
        vendor, vram, shared, bool(adapter and gpu.get('dml_ready')) if gpu.get('onnxruntime', {}).get('version') else None,
        bool(cuda_headroom and preference in ('auto', 'cuda') and _cuda_128_driver()),
        amd, onnx.get('recommended_precision', ''), preference,
    )


def _higher_quality(resources):
    if (resources.ram or 0) < 8 * _GIB:
        return None
    if resources.cuda:
        return ('roformer', 'cuda', '', '需要支持 CUDA 12.8 的驱动、至少 6 GiB 专用显存及 8 GiB 可用内存。')
    if (resources.preference in ('auto', 'webgpu') and resources.amd_onnx
            and resources.precision in ('fp16', 'fp16_10s')
            and (resources.vram or 0) >= (11 if resources.precision == 'fp16' else 4) * _GIB):
        return ('roformer_onnx', 'webgpu', resources.precision, '需要兼容的 AMD WebGPU 驱动及 8 GiB 可用内存。')
    return ('roformer', 'cpu', '', '建议至少有 8 GiB 可用内存；该方案在 CPU 上运行。')


def _component_ready(rows, key):
    row = rows.get(key, {})
    return row.get('status') == 'ready' and (key != 'builtin' or row.get('can_use', True))


def _alternative(candidate, rows, resources):
    if candidate is None:
        return {}
    component, device, precision, condition = candidate
    row = rows.get(component, {})
    health = row.get('health') or {}
    if device == 'webgpu':
        installed = precision in health.get('installed_precisions', ())
        size_matches = health.get('target_precision') == precision
    else:
        installed = device in health.get('installed_runtimes', ())
        size_matches = health.get('target_runtime') == device
    download = row.get('download_bytes') if size_matches else None
    reserve = row.get('required_bytes') if size_matches else None
    if not installed and not (type(download) is int and download > 0 and type(reserve) is int and reserve >= download):
        return {}
    return {'component': component, 'device': device, 'precision': precision, 'condition': condition,
            'title': row.get('title') or component, 'installed': installed,
            'download': 0 if installed else download, 'reserve': 0 if installed else reserve,
            'space_ok': installed or (resources.install_free is not None and resources.install_free >= reserve)}


def _plan_inputs(draft, language):
    data = draft.fields
    project = data['target'] != 'separation'
    active_language = language if language in PROFILES else data['language']
    core, lyric = ['ffmpeg'], []
    if project:
        core.append('rmvpe')
        if data['project_formats']:
            core.append('export_engine')
        if data['recognize_lyrics']:
            lyric = ['tifa', 'romaji_asr', 'kashi_g2p'] if active_language == 'ja' else ['tifa', QWEN_FEATURE]
    return active_language, core, lyric


def recommend(draft, language, priority, resources, catalog):
    if language not in (*PROFILES, 'mixed', 'unsure') or priority not in ('speed', 'balanced', 'quality'):
        raise ValueError('请选择有效的推荐偏好。')
    rows = {row['id']: row for row in catalog}
    data = draft.fields
    importing = draft.voice_mode == 'import'
    project = data['target'] != 'separation'
    active_language, required, lyric_components = _plan_inputs(draft, language)
    missing_lyrics = [key for key in lyric_components if not _component_ready(rows, key)]
    changes, reasons = {}, []
    if project:
        changes['language'] = active_language
        if language in ('mixed', 'unsure'):
            reasons.append('当前引擎按单一语言处理。保留当前语言和分轨方式。')
        if missing_lyrics:
            changes['recognize_lyrics'] = False
            reasons.append('歌词组件未齐，本方案保留音符输出并关闭本次歌词识别与对齐。')

    use_dml = resources.preference != 'cpu' and resources.dml and (
        (resources.vram or 0) >= 2 * _GIB or ((resources.shared or 0) >= 4 * _GIB and (resources.ram or 0) >= 4 * _GIB))
    core_device = 'dml' if use_dml else 'cpu'
    if project:
        changes['midi_device'] = core_device
    if use_dml:
        reasons.append('本机已知 DirectML 可用，资源满足此方案的保守筛选条件。')
    elif resources.dml is None or resources.ram is None:
        reasons.append('部分硬件信息未知，按 CPU 路径规划。')
    else:
        reasons.append('本次采用 CPU 路径，依据当前设备设置和可用资源。')

    quality = {} if importing else _alternative(_higher_quality(resources), rows, resources)
    separator = ''
    if not importing:
        available = quality and quality['installed']
        legacy = draft.voice_mode in ('roformer', 'roformer_onnx')
        accelerated_quality = available and quality['device'] != 'cpu'
        use_quality = available and (priority == 'quality' or (priority == 'balanced' and accelerated_quality)
                                     or not _component_ready(rows, 'builtin'))
        separator = quality['component'] if use_quality else 'builtin'
        if legacy:
            # Historical requests may encode a separator in voice_mode.
            separator = draft.voice_mode
            use_quality = bool(available and quality['component'] == separator)
        if not legacy:
            changes['separator_model'] = 'dual' if separator == 'builtin' else separator
        if use_quality:
            changes['roformer_device'] = quality['device']
            reasons.append('选用已安装的 BS-RoFormer 分离路径，实际效果随素材而异。')
            quality = {}
        elif separator == 'builtin':
            changes['separation_device'] = core_device
            required.append('builtin')
            reasons.append('Karaoke 2 使用内置分离，所需组件较少。')
        else:
            required.append(separator)
            reasons.append('当前分离模式需要适用的运行库和已知设备条件。')

    missing = [key for key in required if not _component_ready(rows, key)]
    if separator in ('roformer', 'roformer_onnx') and 'roformer_device' not in changes and separator not in missing:
        missing.append(separator)
    disk_blocked = resources.output_free is not None and resources.output_free < _OUTPUT_HEADROOM
    if disk_blocked:
        reasons.append('输出盘可用空间少于 512 MiB。')
    if project and not data['project_formats']:
        reasons.append('请选择至少一种工程格式后再运行。')
    return {
        'changes': changes, 'core_device': core_device, 'separator': separator, 'reasons': reasons,
        'missing': [rows.get(key, {}).get('title') or key for key in missing],
        'missing_lyrics': [rows.get(key, {}).get('title') or key for key in missing_lyrics]
        if 'recognize_lyrics' in changes else [],
        'alternative': quality,
        'can_apply': not missing and not disk_blocked and (not project or bool(data['project_formats'])),
    }


def probe_recommendation(draft, language, priority, preference, check):
    resources = local_resources(draft, preference)
    _language, core, lyric = _plan_inputs(draft, language)
    alternate = None
    if draft.voice_mode != 'import':
        core.append('builtin')
        alternate = _higher_quality(resources)
    rows = component_operations.preparation_catalog((*core, *lyric), alternate=alternate, check=check)
    return resources, recommend(draft, language, priority, resources, rows)
