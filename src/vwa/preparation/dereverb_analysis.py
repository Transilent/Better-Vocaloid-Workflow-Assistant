"""Non-destructive analysis-only vocal de-reverb via Reverb_HQ_By_FoxJoy.onnx (DirectML/CPU).

Produces ``job/temp/analysis/<voice>_dry.wav`` strictly for acoustic analysis
(RMVPE + SwiftF0 + GAME + TiFA). Never overwrites user delivery stems
(``audio/lead.wav`` / ``audio/vocals.wav``), preserving phase coherence and
original vocal timbre for audition and mixdown.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import time
from typing import Any

from vwa.app import component_health
from vwa.app.common import COMPONENTS_ROOT, ROOT, SidecarBusy, atomic_json, cancelled as job_cancelled, exclusive_sidecar, file_hash
from vwa.app.optional_components import cancelled as check_cancelled, download, remove_owned_tree, replace_verified_tree
from vwa.preparation.download_sources import normalize_component_source, pinned_component_item

COMPONENT = COMPONENTS_ROOT / 'dependencies/optional/dereverb-foxjoy'
UNIFIED_DIR = COMPONENTS_ROOT / 'dependencies/models/dereverb'

MODEL_SPEC = {
    'name': 'Reverb_HQ_By_FoxJoy.onnx',
    'bytes': 66780123,
    'sha256': '233bb5c6aaa365e568659a0a81211746fa881f8f47f82d9e864fce1f7692db80',
    'url': 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22/components/models/Reverb_HQ_By_FoxJoy.onnx',
    'mirrors': [
        {
            'id': 'modelscope',
            'url': 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22/components/models/Reverb_HQ_By_FoxJoy.onnx',
            'priority': 1,
            'region': 'cn',
        },
        {
            'id': 'modelscope',
            'url': 'https://modelscope.cn/models/pengzhendong/uvr-mdx-net/resolve/a08e65a10d6e95e75d24cc72d4693a3cfbc2822f/Reverb_HQ_By_FoxJoy.onnx',
            'priority': 5,
            'region': 'cn',
        },
    ],
}
META_SPEC = {
    'name': 'model_data.json',
    'bytes': 11972,
    'sha256': 'f833d288216a2a24d440fcb2960fdd1bb5dd2be8e968c3da0596f6c32c3476d2',
    'url': 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22/components/models/model_data.json',
    'mirrors': [
        {
            'id': 'modelscope',
            'url': 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22/components/models/model_data.json',
            'priority': 1,
            'region': 'cn',
        },
        {
            'id': 'modelscope',
            'url': 'https://modelscope.cn/models/pengzhendong/uvr-mdx-net/resolve/a08e65a10d6e95e75d24cc72d4693a3cfbc2822f/model_data/model_data.json',
            'priority': 5,
            'region': 'cn',
        },
    ],
}
DEREVERB_ADAPTER_VERSION = 1


def _candidate_dirs(root=None) -> tuple[Path, ...]:
    if root is not None:
        base = Path(root)
        return (base / 'current', base)
    return (
        UNIFIED_DIR,
        COMPONENT / 'current',
        ROOT / 'dependencies/models/dereverb',
        ROOT / 'dependencies/optional/dereverb-foxjoy/current',
    )


def resolve_files(root=None) -> tuple[Path, Path] | None:
    """Locate valid FoxJoy ONNX weights and UVR MDX metadata."""
    for folder in _candidate_dirs(root):
        model = folder / MODEL_SPEC['name']
        meta = folder / META_SPEC['name']
        try:
            if (model.is_file() and model.stat().st_size == MODEL_SPEC['bytes']
                    and meta.is_file() and meta.stat().st_size == META_SPEC['bytes']):
                return model, meta
        except OSError:
            continue
    return None


def status(root=None) -> dict[str, Any]:
    files = resolve_files(root)
    if files is None:
        return {
            'ready': False,
            'bytes': MODEL_SPEC['bytes'] + META_SPEC['bytes'],
            'installed_bytes': 0,
            'model_path': '',
            'meta_path': '',
        }
    model, meta = files
    return {
        'ready': True,
        'bytes': MODEL_SPEC['bytes'] + META_SPEC['bytes'],
        'installed_bytes': model.stat().st_size + meta.stat().st_size,
        'model_path': str(model),
        'meta_path': str(meta),
    }


def available(root=None) -> bool:
    return bool(status(root)['ready'])


def full_verify(root=None, progress=None, check=None) -> dict[str, Any]:
    callback = progress if callable(progress) else (lambda _d, _t, _m: None)
    files = resolve_files(root)
    if files is None:
        return {
            'component': 'dereverb_foxjoy',
            'level': 'full',
            'verified': False,
            'state': 'corrupt',
            'errors': [{'path': MODEL_SPEC['name'], 'message': '缺少 FoxJoy 去混响模型或参数表。'}],
            'corrupted': [],
        }
    model, meta = files
    total = MODEL_SPEC['bytes'] + META_SPEC['bytes']
    corrupted = []
    done = 0
    for path, spec in ((model, MODEL_SPEC), (meta, META_SPEC)):
        if check and check():
            return {'component': 'dereverb_foxjoy', 'level': 'full', 'verified': False, 'state': 'cancelled'}
        callback(done, total, f"正在校验 {spec['name']}")
        if file_hash(path, check=check) != spec['sha256']:
            corrupted.append({'path': spec['name'], 'message': 'SHA-256 校验不匹配。'})
        done += spec['bytes']
    callback(total, total, 'FoxJoy 去混响模型校验完成')
    ok = not corrupted
    return {
        'component': 'dereverb_foxjoy',
        'level': 'full',
        'verified': ok,
        'state': 'verified' if ok else 'corrupt',
        'errors': [],
        'corrupted': corrupted,
    }


@contextmanager
def _component_lock(root=None):
    owned = Path(COMPONENT if root is None else root)
    lock_path = component_health.component_lock_path(owned)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive_sidecar(lock_path):
            yield owned
    except SidecarBusy:
        raise RuntimeError('FoxJoy 去混响模型正在安装、校验或卸载，请稍后重试。') from None


def install(progress=print, check=None, root=None, *, force: bool = False, source: str = 'auto') -> dict[str, Any]:
    owned = Path(COMPONENT if root is None else root)
    source = normalize_component_source(source)
    with _component_lock(owned):
        if not force and available(owned):
            progress(1, 1, 'FoxJoy 去混响模型已就绪')
            return status(owned)
        items = (MODEL_SPEC, META_SPEC)
        total = sum(i['bytes'] for i in items)
        from vwa.app.optional_components import cached_download_bytes
        reusable = cached_download_bytes(owned / 'downloads', items)
        needed = max(total * 3 + 128 * 1024**2 - reusable, 64 * 1024**2)
        if shutil.disk_usage(owned).free < needed:
            raise OSError('磁盘空间不足，安装 FoxJoy 去混响模型至少需要 350 MB 空间。')
        stage = owned / 'staging'
        backup = owned / 'previous'
        dest = owned / 'current'
        remove_owned_tree(stage, owned)
        stage.mkdir(parents=True, exist_ok=True)
        completed = 0
        downloads = []
        try:
            for idx, item in enumerate(items):
                check_cancelled(check)

                def update(done, count, message, base=completed, number=idx + 1):
                    progress(base + done, total, f'{message} · 文件 {number}/{len(items)}')

                dl_path = download(pinned_component_item(item), owned / 'downloads', update, check, source=source)
                downloads.append(dl_path)
                shutil.copyfile(dl_path, stage / item['name'])
                completed += item['bytes']
            check_cancelled(check)
            atomic_json(stage / 'installed.json', {
                'component': 'dereverb_foxjoy',
                'files': {i['name']: i['sha256'] for i in items},
            })
            replace_verified_tree(stage, dest, backup, owned, lambda d: resolve_files(d) is not None)
            for p in downloads:
                p.unlink(missing_ok=True)
            remove_owned_tree(owned / 'downloads', owned)
            progress(total, total, 'FoxJoy 去混响模型安装完成')
            return status(owned)
        finally:
            remove_owned_tree(stage, owned)


def should_dereverb(dry_vocal_health: dict[str, Any] | None) -> tuple[bool, str]:
    """Decide whether analysis-only de-reverb should run from dry_vocal_health."""
    if not isinstance(dry_vocal_health, dict):
        return False, 'missing_health'
    clarity = str(dry_vocal_health.get('clarity') or '').strip().lower()
    side_mid_db = dry_vocal_health.get('side_mid_db')
    if clarity in ('light_reverb', 'heavy_reverb'):
        return True, f'clarity:{clarity}'
    if isinstance(side_mid_db, (int, float)) and float(side_mid_db) > -18.0:
        return True, f'side_mid_db:{float(side_mid_db):.1f}'
    return False, f'clean:{clarity or "unknown"}'


def dereverb_for_analysis(
    source_wav: Path,
    out_dry_wav: Path,
    job: Path,
    tools: dict[str, Any] | None = None,
    *,
    root=None,
    log=print,
) -> dict[str, Any]:
    """Run Reverb_HQ_By_FoxJoy.onnx (DirectML/CPU) to produce an analysis-only dry vocal WAV."""
    import numpy as np
    import onnxruntime as ort
    import soundfile as sf
    from vwa.app.runtime_devices import providers, session_threads
    from vwa.preparation.mdx import Transform

    files = resolve_files(root)
    if files is None:
        raise FileNotFoundError('未找到 FoxJoy 去混响模型，请先在“模型与组件”中安装。')
    model_path, meta_path = files
    source_wav = Path(source_wav)
    out_dry_wav = Path(out_dry_wav)
    if source_wav.resolve() == out_dry_wav.resolve():
        raise ValueError('分析去混响严禁覆盖原始交付人声轨。')

    audio, sr = sf.read(str(source_wav), dtype='float32', always_2d=True)
    if sr != 44100 or audio.shape[1] != 2 or not len(audio):
        raise ValueError('去混响分析需要有效的 44.1 kHz 双声道 WAV。')
    bad_in = int(np.count_nonzero(~np.isfinite(audio)))
    if bad_in:
        if bad_in / max(1, audio.size) >= 0.01:
            raise ValueError('去混响分析输入包含大量无效采样。')
        log(f'提示：FoxJoy 输入 {source_wav.name} 含 {bad_in} 个稀疏非有限采样，已自动清洗为 0。', flush=True)
        audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)

    with model_path.open('rb') as stream:
        stream.seek(-min(model_path.stat().st_size, 10000 * 1024), 2)
        fp = hashlib.md5(stream.read()).hexdigest()
    registry = json.loads(meta_path.read_text(encoding='utf-8'))
    if fp not in registry:
        raise ValueError('FoxJoy 去混响参数库与模型不匹配。')
    params = registry[fp]
    n_fft = int(params['mdx_n_fft_scale_set'])
    bins = int(params['mdx_dim_f_set'])
    frames = 2 ** int(params['mdx_dim_t_set'])
    compensate = float(params['compensate'])
    primary_stem = str(params.get('primary_stem') or 'No Reverb')

    transform = Transform(n_fft)
    opts = ort.SessionOptions()
    opts.enable_mem_pattern = False
    opts.enable_cpu_mem_arena = False
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    cfg = dict(tools or {})
    effective_device, selected = providers(cfg, cfg.get('separation_device', 'dml'))
    session_threads(opts, default=4)
    try:
        session = ort.InferenceSession(str(model_path), sess_options=opts, providers=selected)
    except Exception as exc:
        if effective_device != 'cpu':
            log(f'FoxJoy DirectML 初始化失败（{exc}），自动切换 CPU 继续。', flush=True)
            effective_device = 'cpu'
            session = ort.InferenceSession(str(model_path), sess_options=opts, providers=['CPUExecutionProvider'])
        else:
            raise

    in_name = session.get_inputs()[0].name
    chunk = transform.hop * (frames - 1)
    trim = n_fft // 2
    generation = chunk - 2 * trim
    pad_end = generation + trim - (len(audio) % generation)
    scale = max(float(np.abs(audio).max()), 1e-8)
    padded = np.pad(audio.T / scale, ((0, 0), (trim, pad_end)))
    result = np.zeros_like(padded)
    divider = np.zeros(padded.shape[-1], dtype=np.float32)
    step = max(1, int(chunk * 0.5))
    positions = list(range(0, padded.shape[-1], step))

    started = time.monotonic()
    active_provider = session.get_providers()[0]
    log(f'分析专用去混响（FoxJoy · {active_provider}）：开始处理 {source_wav.name}（交付人声保持原样）……', flush=True)
    for idx, start in enumerate(positions):
        job_cancelled(job)
        size = min(chunk, padded.shape[-1] - start)
        wave = np.pad(padded[:, start:start + size], ((0, 0), (0, chunk - size)))
        tensor = transform.forward(wave, bins)
        tensor[:, :, :3, :] = 0
        try:
            pred = session.run(None, {in_name: tensor})[0]
        except Exception as exc:
            if effective_device != 'cpu':
                log(f'FoxJoy DirectML 推理中断（{exc}），切换 CPU 继续。', flush=True)
                effective_device = 'cpu'
                session = ort.InferenceSession(str(model_path), sess_options=opts, providers=['CPUExecutionProvider'])
                active_provider = session.get_providers()[0]
                pred = session.run(None, {in_name: tensor})[0]
            else:
                raise
        est = transform.inverse(pred)[:, :size]
        win = np.hanning(size).astype(np.float32)
        result[:, start:start + size] += est * win
        divider[start:start + size] += win
        from vwa.state.progress_state import publish
        publish(job, 'separation', '分析去混响（FoxJoy）', idx + 1, len(positions))

    primary = (result[:, trim:trim + len(audio)] / divider[trim:trim + len(audio)] * scale * compensate).T
    secondary = audio - primary
    dry = primary if 'no ' in primary_stem.lower() else secondary
    bad_out = int(np.count_nonzero(~np.isfinite(dry)))
    if bad_out:
        if bad_out / max(1, dry.size) >= 0.01:
            raise RuntimeError('FoxJoy 去混响产生了大量无效采样。')
        log(f'提示：FoxJoy 输出含 {bad_out} 个稀疏非有限采样，已自动清洗为 0。', flush=True)
        dry = np.nan_to_num(dry, nan=0.0, posinf=0.0, neginf=0.0)

    out_dry_wav.parent.mkdir(parents=True, exist_ok=True)
    pending = out_dry_wav.with_name(out_dry_wav.stem + '.pending.wav')
    try:
        sf.write(str(pending), dry.astype(np.float32, copy=False), sr, subtype='FLOAT')
        job_cancelled(job)
        pending.replace(out_dry_wav)
    finally:
        pending.unlink(missing_ok=True)

    elapsed = round(time.monotonic() - started, 2)
    log(f'分析去混响完成（{elapsed:.1f}s · {active_provider}），已写入 {out_dry_wav.name}。', flush=True)
    return {
        'status': 'applied',
        'model': model_path.name,
        'model_sha256': MODEL_SPEC['sha256'],
        'adapter_version': DEREVERB_ADAPTER_VERSION,
        'provider': active_provider,
        'primary_stem': primary_stem,
        'source_sha256': file_hash(source_wav),
        'output_sha256': file_hash(out_dry_wav),
        'processing_seconds': elapsed,
    }


def maybe_prepare_analysis_vocal(
    job: Path,
    request: dict[str, Any],
    report: dict[str, Any],
    *,
    root=None,
) -> dict[str, Any]:
    """Run non-destructive FoxJoy analysis de-reverb when enabled, needed, and installed."""
    job = Path(job)
    if not request.get('analysis_dereverb', True):
        return {'status': 'skipped', 'reason': 'disabled_by_user'}
    if not available(root):
        return {'status': 'skipped', 'reason': 'model_not_installed'}
    need, reason = should_dereverb(report.get('dry_vocal_health'))
    if not need:
        return {'status': 'skipped', 'reason': reason}
    voice = 'vocals' if request.get('voice_mode', 'single') == 'single' else 'lead'
    source_wav = job / 'audio' / f'{voice}.wav'
    if not source_wav.is_file():
        return {'status': 'skipped', 'reason': 'source_vocal_missing'}
    rel_out = f'temp/analysis/{voice}_dry.wav'
    out_wav = job / rel_out
    receipt = dereverb_for_analysis(source_wav, out_wav, job, request.get('tools'), root=root)
    receipt.update(voice=voice, output=rel_out, trigger_reason=reason)
    return receipt
