"""Keep native runtime working directories and caches inside Vocaloid Workflow Assistant."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys
import tempfile

from vwa.app.common import DATA_ROOT, ROOT, load_config, native_path
from vwa.app.vwa_paths import component_directory

_DLL_HANDLES: list[object] = []


@dataclass(frozen=True)
class StageContext:
    """Explicit runtime environment context injected into Vocal2Midi execution stages."""

    root: Path
    data_root: Path
    ffmpeg_dir: Path
    numba_cache_dir: Path
    temp_dir: Path
    qwen_bin_dir: Path | None = None
    pitch_only: bool = False


def configure_llama_layout(llama, source):
    """Contain the legacy loader shim and reject incompatible upstream layouts."""
    import inspect
    source = Path(source).resolve()
    if not source.is_dir():
        raise FileNotFoundError('Qwen ASR 本地运行库缺失，请检查或恢复运行库。')
    if getattr(llama, '_vwa_layout', None) == str(source):
        return
    loader = getattr(llama, 'load_model', None)
    if not callable(loader) or not callable(getattr(llama, 'init_llama_lib', None)):
        raise RuntimeError('Qwen ASR 加载接口不兼容，请使用助手配套的运行库。')
    # Prefer native Windows DLL directory registration alongside contract-checked layout.
    if os.name == 'nt' and hasattr(os, 'add_dll_directory'):
        try:
            _DLL_HANDLES.append(os.add_dll_directory(str(source)))
        except OSError:
            pass
    # This portable runtime does not read a DLL-directory environment variable.
    # Check its contract before applying the process-local compatibility shim.
    names = getattr(getattr(loader, '__code__', None), 'co_names', ())
    if ('model_path' not in inspect.signature(loader).parameters
            or 'relpath' not in names or '__file__' not in names):
        raise RuntimeError('Qwen ASR 路径接口已改变，需要更新助手的运行时适配层。')
    llama._vwa_original_file = getattr(llama, '_vwa_original_file', llama.__file__)
    llama.__file__ = str(source.parent / 'llama.py')
    llama.relpath = lambda path, start: str(Path(path).resolve())
    llama._vwa_layout = str(source)


def validate_backend_contract():
    """Fail before inference if a runtime update removes a required hook."""
    from inference.API import game_api, lfa_api, rmvpe_api, ustx_api
    import inference.pipeline.auto_lyric_hybrid as hybrid
    import inference.pipeline.lyric_alignment as alignment
    required = [(game_api, name) for name in ('extract_vowel_boundaries', '_find_word_nucleus_start')]
    required += [(hybrid, name) for name in ('_run_game_stage', '_export_outputs')]
    required += [(alignment, 'run_tifa_fa'),
                 (lfa_api.LyricMatcher, 'align_lyric_with_asr'),
                 (rmvpe_api.RmvpeTranscriber, 'infer'), (ustx_api, '_build_pitd_curve')]
    missing = [name for module, name in required if not callable(getattr(module, name, None))]
    if not isinstance(getattr(game_api, '_NON_SINGABLE_WORD_TOKENS', None), (set, frozenset, list, tuple)):
        missing.append('_NON_SINGABLE_WORD_TOKENS')
    if missing:
        raise RuntimeError('Vocal2Midi 运行库接口不兼容：'+', '.join(missing)+'。请使用助手配套运行库。')
    return {'schema': 1, 'checked_hooks': len(required)+1}


def qwen_bin(root):
    try:
        return component_directory('qwen_runtime')
    except FileNotFoundError:
        # Preserve custom backend layouts outside the managed runtime.
        local = Path(root) / 'inference/qwen3asr_dml/bin'
        adjacent = Path(root).parent / 'vocal2midi/inference/qwen3asr_dml/bin'
        return adjacent if not local.is_dir() and (adjacent / 'llama.dll').is_file() else local


def configure_stage_context(root, *, pitch_only=False) -> StageContext:
    """Configure runtime isolation and return an explicit StageContext."""
    root = Path(root).resolve()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    ffmpeg = Path(load_config()['ffmpeg']).parent
    os.environ['PATH'] = str(ffmpeg) + os.pathsep + os.environ.get('PATH', '')
    cache = DATA_ROOT / 'cache/numba'
    cache.mkdir(parents=True, exist_ok=True)
    os.environ['NUMBA_CACHE_DIR'] = native_path(cache)
    os.environ['V2M_PORTABLE_ROOT'] = str(root)
    os.environ['VOCALFLOW_V2M_ROOT'] = str(root)
    os.environ['VOCALFLOW_V2M_PITCH_ONLY'] = '1' if pitch_only else '0'
    temp = Path(os.environ.get('TMP', str(DATA_ROOT / 'cache/v2m-temp'))).resolve()
    if not (temp.is_relative_to(DATA_ROOT) or temp.is_relative_to(ROOT)):
        temp = DATA_ROOT / 'cache/v2m-temp'
    temp.mkdir(parents=True, exist_ok=True)
    os.environ['TMP'] = os.environ['TEMP'] = str(temp)
    tempfile.tempdir = str(temp)
    if pitch_only:
        return StageContext(
            root=root,
            data_root=DATA_ROOT,
            ffmpeg_dir=ffmpeg,
            numba_cache_dir=cache,
            temp_dir=temp,
            qwen_bin_dir=None,
            pitch_only=True,
        )
    source = qwen_bin(root)
    os.environ['PATH'] = str(source) + os.pathsep + os.environ.get('PATH', '')
    from inference.qwen3asr_dml import llama
    configure_llama_layout(llama, source)
    return StageContext(
        root=root,
        data_root=DATA_ROOT,
        ffmpeg_dir=ffmpeg,
        numba_cache_dir=cache,
        temp_dir=temp,
        qwen_bin_dir=source,
        pitch_only=False,
    )


def configure(root, *, pitch_only=False):
    return configure_stage_context(root, pitch_only=pitch_only)
