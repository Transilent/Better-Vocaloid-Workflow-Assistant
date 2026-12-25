"""Local preparation plan using existing execution choices and component receipts."""
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import shutil

from vwa.app import component_operations, gpu_backend, runtime_devices
from vwa.app.common import ROOT, output_directory
from vwa.preparation.preparation_languages import PROFILES, QWEN_FEATURE
from vwa.preparation.workflow import requires_world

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
    from vwa.app.vwa_paths import effective_components_root
    return Resources(
        ram, _free_bytes(draft.fields['output_directory'] or output_directory()), _free_bytes(effective_components_root(ROOT)),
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
    if component == 'duality_kara2':
        installed = row.get('status') == 'ready'
        size_matches = True
    elif device == 'webgpu':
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
        if requires_world(data):
            core.extend(('export_engine', 'expression'))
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

    candidate = None
    if not importing:
        candidate = _preferred_roformer_candidate(resources) if 'duality_kara2' in rows else _higher_quality(resources)
    quality = {} if importing else _alternative(candidate, rows, resources)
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
            changes['separator_model'] = (
                'dual' if separator == 'builtin'
                else ('duality' if separator == 'duality_kara2' else separator)
            )
        if use_quality:
            changes['roformer_device'] = 'auto' if separator == 'duality_kara2' and quality['device'] != 'cpu' else quality['device']
            if separator == 'duality_kara2':
                reasons.append('选用已安装的 Mel-Band RoFormer 高质三轨分离，一步输出干净主唱/和声/伴奏。')
            else:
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
        alternate = _preferred_roformer_candidate(resources)
    rows = component_operations.preparation_catalog((*core, *lyric), alternate=alternate, check=check)
    return resources, recommend(draft, language, priority, resources, rows)


def _preferred_roformer_candidate(resources):
    """Select the ideal modern RoFormer ONNX component (Duality+KARA2) for this machine."""
    if resources.preference == 'cpu':
        return ('duality_kara2', 'cpu', '', '推荐安装「高质分离与去混响套装」（约 320 MB，CPU/GPU 通用）以获得干净三轨与精准音高。')
    return ('duality_kara2', 'webgpu', '', '推荐安装「高质分离与去混响套装」（约 320 MB，WebGPU 全显卡加速）以获得干净三轨与精准音高。')


def _detect_installed_roformer(row_map, resources):
    """Return (separator_model, device, precision) for the best installed high-quality separator."""
    duality = row_map.get('duality_kara2') or {}
    if duality.get('status') == 'ready':
        dev = 'cpu' if resources.preference == 'cpu' else 'auto'
        return ('duality', dev, '')

    onnx = row_map.get('roformer_onnx') or {}
    onnx_health = onnx.get('health') or {}
    precisions = list(onnx_health.get('installed_precisions') or ())
    if not precisions and onnx.get('status') == 'ready':
        prec = onnx_health.get('target_precision') or resources.precision or 'fp16_10s'
        precisions = [prec]
    if precisions:
        chosen = resources.precision if resources.precision in precisions else precisions[0]
        return ('roformer_onnx', 'cpu' if resources.preference == 'cpu' else 'webgpu', chosen)

    rf = row_map.get('roformer') or {}
    rf_health = rf.get('health') or {}
    runtimes = list(rf_health.get('installed_runtimes') or ())
    if not runtimes and rf.get('status') == 'ready':
        rt = rf_health.get('ready_runtime') or rf_health.get('runtime') or ('cuda' if resources.cuda else 'cpu')
        if rt in ('cuda', 'cpu'):
            runtimes = [rt]
    if runtimes:
        if 'cuda' in runtimes:
            if resources.preference == 'cpu' or not resources.cuda:
                return ('roformer', 'cpu', '')
            return ('roformer', 'cuda', '')
        if 'cpu' in runtimes:
            return ('roformer', 'cpu', '')
    return None


def probe_recommendation_cards(draft, language, preference, check, *, cache=None):
    """Probe hardware/components once and build 3 scene cards using Wave 3/4 components.

    Separation rule:
    - Prefer installed Duality+KARA2 (and Duality+BS-RoFormer ONNX for 'quality' when both are installed).
    - Fall back to already-installed legacy RoFormer ONNX / PyTorch if present.
    - Otherwise temporarily default to built-in Karaoke 2 and expose a one-click banner for
      the modern 'hq_separation' bundle (Duality+KARA2 + FoxJoy de-reverb, ~320 MB).
    """
    active_lang = language if language in PROFILES else draft.fields['language']
    cache = {} if cache is None else cache
    resource_key = (preference, draft.fields['dml_adapter'], draft.fields['output_directory'])
    if cache.get('resource_key') != resource_key:
        resources = local_resources(draft, preference)
        cache.clear()
        cache.update(resource_key=resource_key, resources=resources)
    else:
        resources = cache['resources']
    _language, core, lyric = _plan_inputs(draft, active_lang)
    importing = draft.voice_mode == 'import'
    project = draft.fields['target'] != 'separation'
    preferred_bs = None if importing else _preferred_roformer_candidate(resources)
    if not importing:
        core.append('builtin')
    if project:
        core.append('dereverb_foxjoy')
    core_key = tuple(core), preferred_bs
    if cache.get('core_key') != core_key:
        core_rows = component_operations.preparation_catalog(core, alternate=preferred_bs, check=check)
        core_map = {row['id']: row for row in core_rows}
        # Also probe sibling RoFormer ONNX (for duality_karaoke upgrade or legacy installs)
        # and legacy PyTorch RoFormer without blocking on missing optional items.
        for fallback_alt in (
            ('roformer_onnx', 'webgpu', resources.precision or 'fp16_10s', ''),
            ('roformer', 'cuda' if resources.cuda else 'cpu', '', ''),
        ):
            for row in component_operations.preparation_catalog((), alternate=fallback_alt, check=check):
                core_map.setdefault(row['id'], row)
        installed_bs = None if importing else _detect_installed_roformer(core_map, resources)
        cache.update(core_key=core_key, core_map=core_map, installed_bs=installed_bs)
    else:
        core_map, installed_bs = cache['core_map'], cache['installed_bs']
    lyric_rows = component_operations.preparation_catalog(lyric, check=check)
    row_map = {**core_map, **{row['id']: row for row in lyric_rows}}

    foxjoy_ready = _component_ready(row_map, 'dereverb_foxjoy')
    world_ready = _component_ready(row_map, 'expression')
    duality_ready = _component_ready(row_map, 'duality_kara2')
    onnx_ready = bool((row_map.get('roformer_onnx') or {}).get('status') == 'ready'
                      or ((row_map.get('roformer_onnx') or {}).get('health') or {}).get('installed_precisions'))

    # Always offer the modern 3-stem Duality+KARA2 + FoxJoy upgrade banner when Duality is not yet installed,
    # even if retired legacy PyTorch BS-RoFormer is present on disk.
    bs_banner = {}
    if not importing and not duality_ready and preferred_bs is not None:
        comp_id, dev, prec, cond = preferred_bs
        comp_row = row_map.get(comp_id) or {}
        fox_row = row_map.get('dereverb_foxjoy') or {}
        use_bundle = comp_id == 'duality_kara2' and not foxjoy_ready and bool(fox_row.get('can_install', True))
        download = int(comp_row.get('download_bytes') or 0) + (int(fox_row.get('download_bytes') or 0) if use_bundle else 0)
        reserve = int(comp_row.get('required_bytes') or 0) + (int(fox_row.get('required_bytes') or 0) if use_bundle else 0)
        bs_banner = {
            'component': comp_id,
            'bundle_id': 'hq_separation' if use_bundle else '',
            'device': dev,
            'precision': prec,
            'title': '高质分离与去混响套装' if use_bundle else (comp_row.get('title') or '高质三轨分离'),
            'condition': cond,
            'download': download,
            'reserve': reserve,
            'space_ok': resources.install_free is None or reserve <= 0 or resources.install_free >= reserve,
        }

    missing_lyric_ids = [key for key in lyric if not _component_ready(row_map, key)]
    use_dml = resources.preference != 'cpu' and resources.dml and (
        (resources.vram or 0) >= 2 * _GIB or ((resources.shared or 0) >= 4 * _GIB and (resources.ram or 0) >= 4 * _GIB))
    core_device = 'dml' if use_dml else 'cpu'
    disk_blocked = resources.output_free is not None and resources.output_free < _OUTPUT_HEADROOM
    tier_steps = {'speed': 8, 'balanced': 16, 'quality': 32}

    from vwa.app.component_bundles import bundle_for_missing
    missing_lyric_bundle = bundle_for_missing(missing_lyric_ids)

    modern_sep = installed_bs if (installed_bs is not None and installed_bs[0] in ('duality', 'roformer_onnx')) else None

    cards = {}
    for priority in ('speed', 'balanced', 'quality'):
        changes = {}
        # dereverb_foxjoy is optional (gracefully skipped if missing), never blocks can_apply
        required = [k for k in core if k != 'dereverb_foxjoy']
        if project:
            changes['language'] = active_lang
            changes['midi_device'] = core_device
            changes['midi_steps'] = tier_steps[priority]
            changes['analysis_dereverb'] = priority != 'speed'
            if priority == 'speed':
                changes['expression_tier'] = 'pitch_only'
                changes['svp_version'] = 'sv1_compat'
            elif priority == 'balanced':
                changes['expression_tier'] = 'pitch_only'
            elif priority == 'quality':
                changes['expression_tier'] = 'full_reference' if world_ready else 'pitch_only'
            if missing_lyric_ids:
                changes['recognize_lyrics'] = False

        separator = ''
        card_banner = {}
        if not importing:
            legacy = draft.voice_mode in ('roformer', 'roformer_onnx', 'duality', 'duality_karaoke')
            if priority == 'speed':
                # 极速出谱始终走轻快内置分离，避免拖入重型模型。
                separator = 'builtin'
                if not legacy:
                    changes['separator_model'] = 'dual'
                changes['separation_device'] = core_device
            elif priority == 'balanced':
                if modern_sep is not None:
                    bs_comp, bs_dev, _bs_prec = modern_sep
                    separator = bs_comp
                    if not legacy:
                        changes['separator_model'] = bs_comp
                    changes['roformer_device'] = bs_dev
                    required = [k for k in required if k != 'builtin']
                else:
                    separator = 'builtin'
                    if not legacy:
                        changes['separator_model'] = 'dual'
                    changes['separation_device'] = core_device
                if bs_banner:
                    card_banner = bs_banner
            else:
                # 精细精修优先和声精修 (duality_karaoke) -> 高质三轨 (duality) -> 经典两段 ONNX -> 旧版 PyTorch -> 内置
                chosen = modern_sep or installed_bs
                if chosen is not None:
                    bs_comp, bs_dev, _bs_prec = chosen
                    if bs_comp == 'duality' and onnx_ready and draft.voice_mode != 'single':
                        bs_comp = 'duality_karaoke'
                    separator = bs_comp
                    if not legacy:
                        changes['separator_model'] = bs_comp
                    changes['roformer_device'] = bs_dev
                    required = [k for k in required if k != 'builtin']
                else:
                    separator = 'builtin'
                    if not legacy:
                        changes['separator_model'] = 'dual'
                    changes['separation_device'] = core_device
                if bs_banner:
                    card_banner = bs_banner

        missing = [key for key in required if not _component_ready(row_map, key)]
        missing_install_id = ''
        missing_install_title = ''
        missing_install_bytes = 0
        if missing_lyric_ids:
            missing_install_id = missing_lyric_ids[0]
            missing_install_title = (row_map.get(missing_install_id) or {}).get('title') or missing_install_id
            missing_install_bytes = sum(int((row_map.get(k) or {}).get('download_bytes') or 0) for k in missing_lyric_ids)

        cards[priority] = {
            'changes': changes,
            'core_device': core_device,
            'separator': separator,
            'bs_installed': separator not in ('', 'builtin'),
            'foxjoy_ready': foxjoy_ready,
            'bs_banner': card_banner,
            'missing': [row_map.get(key, {}).get('title') or key for key in missing],
            'missing_lyrics': [row_map.get(key, {}).get('title') or key for key in missing_lyric_ids]
            if 'recognize_lyrics' in changes else [],
            'missing_lyric_ids': list(missing_lyric_ids),
            'missing_install_id': missing_install_id,
            'missing_install_bundle': missing_lyric_bundle,
            'missing_install_title': missing_install_title,
            'missing_install_bytes': missing_install_bytes,
            'can_apply': not missing and not disk_blocked and (not project or bool(draft.fields['project_formats'])),
        }
    return resources, active_lang, cards
