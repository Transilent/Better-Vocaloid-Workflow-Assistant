"""One adapter and CPU-thread policy for the assistant's ONNX DirectML/WebGPU/CPU engines."""

from functools import lru_cache
import importlib.util
import logging
import os
import sys

from vwa.app.common import ROOT, environment_value

_LOG = logging.getLogger(__name__)


def available_memory():
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ('length', ctypes.c_ulong),
            ('load', ctypes.c_ulong),
            *[(name, ctypes.c_ulonglong) for name in (
                'total_phys', 'avail_phys', 'total_page', 'avail_page',
                'total_virtual', 'avail_virtual', 'extended',
            )],
        ]

    info = MemoryStatus()
    info.length = ctypes.sizeof(info)
    if os.name != 'nt' or not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
        return 0  # Keep the original release policy when no reliable budget exists.
    return info.avail_phys


def validate(adapter='auto', threads=0):
    if adapter != 'auto' and (type(adapter) is not int or adapter < 0):
        raise ValueError('DirectML 显卡选择无效。')
    if type(threads) is not int or not 0 <= threads <= 64:
        raise ValueError('CPU 线程数应为自动或 1–64。')


def prepare_environment(tools):
    adapter, threads = tools.get('dml_adapter', 'auto'), tools.get('cpu_threads', 0)
    validate(adapter, threads)
    adapter_value = None if adapter == 'auto' else str(adapter)
    thread_value = str(threads) if threads else None
    for key in ('VWA_GPU_ADAPTER', 'VWA_DML_ADAPTER', 'BVWA_DML_ADAPTER'):
        if adapter_value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = adapter_value
    for key in ('VWA_CPU_THREADS', 'BVWA_CPU_THREADS'):
        if thread_value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = thread_value


@lru_cache(maxsize=1)
def device_module():
    from vwa.app.vwa_paths import app_resource
    path = app_resource('dependencies/vocal2midi2/inference/device_utils.py')
    if not path.is_file():
        parent_candidate = ROOT.parent / 'dependencies/vocal2midi2/inference/device_utils.py'
        if parent_candidate.is_file():
            path = parent_candidate
    spec = importlib.util.spec_from_file_location('_vwa_device_probe', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def adapters():
    return device_module()._enumerate_dxgi_adapters()


def preferred_gpu_adapter():
    module = device_module()
    module.select_preferred_gpu_adapter.cache_clear()
    return module.select_preferred_gpu_adapter()


def providers(tools, device, label='MDX'):
    prepare_environment(tools)
    module = device_module()
    module.select_preferred_gpu_adapter.cache_clear()
    return module.resolve_onnx_providers(device, label=label)


def _is_software_adapter_name(name):
    lowered = str(name or '').strip().lower()
    return any(token in lowered for token in (
        'microsoft basic render',
        'warp',
        'swiftshader',
        'llvmpipe',
        'software',
    ))


def _has_hardware_gpu_adapter(module):
    if sys.platform != 'win32':
        return True
    try:
        adapter = module.select_preferred_gpu_adapter()
    except Exception:
        adapter = None
    if adapter is not None:
        return not _is_software_adapter_name(getattr(adapter, 'name', ''))
    try:
        items = module._enumerate_dxgi_adapters()
    except Exception as exc:
        _LOG.debug('DXGI adapter enumeration failed: %s', exc)
        return False
    return any(
        not getattr(item, 'is_software', False) and not _is_software_adapter_name(getattr(item, 'name', ''))
        for item in (items or ())
    )


def create_session(model_path, options, tools, device, label='MDX', *, allow_cpu_fallback=False, options_factory=None):
    prepare_environment(tools)
    module = device_module()
    module.select_preferred_gpu_adapter.cache_clear()
    normalized = str(device or 'auto').strip().lower()

    def _fresh_options():
        if callable(options_factory):
            return options_factory()
        import onnxruntime as ort
        fresh = ort.SessionOptions()
        session_threads(fresh, default=6)
        return fresh

    if allow_cpu_fallback and normalized == 'webgpu' and not _has_hardware_gpu_adapter(module):
        import onnxruntime as ort
        print(f'[{label}] 未检测到可用硬件 GPU，已自动回退至 CPUExecutionProvider。', flush=True)
        return 'cpu', ort.InferenceSession(str(model_path), sess_options=_fresh_options(), providers=['CPUExecutionProvider'])

    try:
        return module.create_onnx_session(model_path, sess_options=options, device=device, label=label)
    except Exception as exc:
        if not allow_cpu_fallback or normalized == 'cpu':
            raise
        import onnxruntime as ort
        print(f'[{label}] {normalized.upper()} 初始化失败（{exc}），已自动回退至 CPUExecutionProvider。', flush=True)
        return 'cpu', ort.InferenceSession(str(model_path), sess_options=_fresh_options(), providers=['CPUExecutionProvider'])


def session_threads(options, default=0):
    threads = int(environment_value('VWA_CPU_THREADS', default))
    if threads:
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
    return options
