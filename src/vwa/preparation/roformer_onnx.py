"""Isolated BS-RoFormer ONNX (WebGPU / CPU) experimental karaoke separator.

Credits: ONNX export and cross-vendor WebGPU validation contributed by AU-ki.
Runs in an isolated child process so ``onnxruntime-webgpu==1.27.0`` never
collides with the main process's ``onnxruntime-directml`` installation.
"""
from __future__ import annotations

if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from vwa.app.common import cancelled, file_hash
from vwa.app.vwa_io import cached_file_hash, file_hash as _RAW_FILE_HASH
from vwa.preparation.separation_onnx import _worker_run_onnx, run_isolated_onnx_step
from vwa.preparation.separation_registry import MODELS
from vwa.preparation.separation_spectrogram import (  # noqa: F401
    DEFAULT_CHUNK_SIZE, DEFAULT_NUM_OVERLAP, DEFAULT_STFT_N_FFT, DEFAULT_STFT_HOP, DEFAULT_STFT_WIN,
    DEFAULT_DIM_FREQS_IN, _SafeTupleLoader, _overlap_window, RoformerSpectrogram, DualitySpectrogram,
    load_roformer_audio_config,
)


def resolve_installed_model(environment: Path, spec: dict[str, Any]) -> tuple[Path, str, str]:
    """Strictly load the ONNX weight matching ``installed.json['precision']``."""
    receipt_path = Path(environment) / 'installed.json'
    if not receipt_path.is_file():
        raise ValueError('BS-RoFormer ONNX 缺少安装收据，请重新安装实验组件。')
    receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
    precision = receipt.get('precision')
    weights = spec.get('weights') if isinstance(spec, dict) else None
    if not isinstance(weights, dict) or precision not in weights:
        raise ValueError('BS-RoFormer ONNX 安装收据中的精度无效。')
    item = weights[precision]
    model_path = Path(environment) / item['name']
    if not model_path.is_file():
        raise FileNotFoundError(f"缺少 ONNX 模型文件：{item['name']}")
    expected_sha = str(item.get('sha256') or '').strip().lower()
    hasher = cached_file_hash if file_hash is _RAW_FILE_HASH else file_hash
    if expected_sha and hasher(model_path) != expected_sha:
        raise ValueError('BS-RoFormer ONNX 权重 SHA-256 校验失败，请重新安装实验组件。')
    cfg_item = spec.get('config') or {}
    cfg_path = Path(environment) / cfg_item.get('name', 'config.yaml')
    if cfg_item.get('sha256') and (not cfg_path.is_file() or hasher(cfg_path) != cfg_item['sha256']):
        raise ValueError('BS-RoFormer ONNX 配置文件 SHA-256 校验失败，请重新安装实验组件。')
    return model_path, precision, expected_sha


def _installed(environment):
    from vwa.preparation import ort_webgpu_runtime, roformer_onnx_component

    model, precision, sha = resolve_installed_model(environment, roformer_onnx_component.manifest())
    config = environment / 'config.yaml'
    spec = replace(MODELS['bs_roformer_karaoke_onnx'], model_path=str(model), precision=precision,
                   sha256=sha, config_path=str(config), **load_roformer_audio_config(config))
    packages = ort_webgpu_runtime.packages_dir(ort_webgpu_runtime.RUNTIME_ROOT)
    if packages is None:
        packages = ort_webgpu_runtime.legacy_packages(environment)
    if packages is None:
        packages = ort_webgpu_runtime.require_ready()
    return spec, packages


def _worker_separate_duality(source: Path, directory: Path, job: Path, model_path: Path,
                             packages_dir: Path, device: str, *, merge: bool = False) -> dict[str, Any]:
    return _worker_run_onnx(source, directory, job, asdict(MODELS['duality_kara2']), model_path,
                            packages_dir, device, merge=merge, input_kind='mix')


def _worker_separate(source: Path, directory: Path, job: Path, environment: Path,
                     device: str, input_kind: str) -> dict[str, Any]:
    spec, packages = _installed(environment)
    return _worker_run_onnx(source, directory, job, asdict(spec), spec.model_path, packages, device,
                            input_kind=input_kind)


def separate_duality_3stem(source, directory, job, device: str = 'auto', *, merge: bool = False) -> dict[str, Any]:
    """Run single-pass 3-stem Mel-Band RoFormer Duality+KARA2 in an isolated WebGPU subprocess."""
    if device not in ('auto', 'webgpu', 'cpu'):
        raise ValueError('Duality+KARA2 的设备请选择自动、WebGPU 或 CPU。')
    from vwa.preparation import roformer_onnx_component

    model_path = roformer_onnx_component.duality_require_ready()
    spec = replace(MODELS['duality_kara2'], model_path=str(model_path))
    return run_isolated_onnx_step(source, directory, job, spec, device, merge=merge, input_kind='mix',
                                  report_name='duality-onnx-report.json')


def separate_vocals(source, directory, job, device: str = 'auto', *, input_kind: str = 'vocals') -> dict[str, Any]:
    """Run BS-RoFormer ONNX in an isolated child process so DirectML stays unaffected."""
    if input_kind not in ('vocals', 'mix'):
        raise ValueError('分离输入类型无效。')
    if device not in ('auto', 'webgpu', 'cpu'):
        raise ValueError('BS-RoFormer ONNX 的设备请选择自动、WebGPU 或 CPU。')
    from vwa.preparation.roformer_onnx_component import use_ready
    with use_ready() as environment:
        spec, packages = _installed(environment)
        return run_isolated_onnx_step(source, directory, job, spec, device, packages_dir=packages,
                                      input_kind=input_kind, report_name='roformer-onnx-report.json')


def run_pipeline_separation(mode: str, job: Path, request: dict[str, Any],
                            report: dict[str, Any], *, merge=False,
                            source_wav: Path | None = None,
                            output_dir: Path | None = None,
                            vocals_wav: Path | None = None) -> None:
    """Run the selected separator and retain only the requested stems."""
    independent = not merge and request.get('separation_flow', 'cascade') == 'independent'
    resolved_source = (
        Path(source_wav) if source_wav is not None
        else job / ('audio/source.wav' if independent else 'audio/vocals.wav')
    )
    resolved_out = Path(output_dir) if output_dir is not None else (job / 'audio')
    resolved_out.mkdir(parents=True, exist_ok=True)
    resolved_vocals = Path(vocals_wav) if vocals_wav is not None else (job / 'audio/vocals.wav')
    separator = separate_vocals
    if mode != 'roformer_onnx':
        from vwa.preparation.roformer import separate_vocals as separator
    device = request.get('roformer_device', 'auto')
    if merge:
        import soundfile as sf
        from vwa.app.common import native_path
        from vwa.app.vwa_io import resilient_tempdir

        with resilient_tempdir(resolved_out, prefix='merged-vocals-') as scratch:
            target = Path(scratch)
            report['chorus'] = separator(resolved_source, target, job, device, input_kind='vocals')
            pending = target / 'vocals.wav'
            with (sf.SoundFile(str(target / 'lead.wav')) as lead,
                  sf.SoundFile(str(target / 'backing.wav')) as backing):
                if (lead.frames, lead.samplerate, lead.channels) != (backing.frames, backing.samplerate, backing.channels):
                    raise ValueError('主唱和和声的长度或格式不一致，无法合并。')
                with sf.SoundFile(str(pending), 'w', lead.samplerate, lead.channels, 'FLOAT') as output:
                    for block in lead.blocks(blocksize=65536, dtype='float32', always_2d=True):
                        cancelled(job)
                        output.write(block + backing.read(len(block), dtype='float32', always_2d=True))
            cancelled(job)
            pending.replace(native_path(resolved_out / 'vocals.wav'))
        report.update(method='merged_vocals', maximum_model_depth=2, model_invocations=2)
        return
    target = job / 'temp/direct-lead' if independent else resolved_out
    report['chorus'] = separator(resolved_source, target, job, device, input_kind='mix' if independent else 'vocals')
    if independent:
        from vwa.preparation.roformer import combine_independent
        report['combination'] = combine_independent(resolved_vocals, target / 'lead.wav', resolved_out, job)
        for name in ('lead.wav', 'backing.wav'):
            try:
                (target / name).unlink(missing_ok=True)
            except OSError:
                pass
        try:
            target.rmdir()
        except OSError:
            pass
    report.update(
        method='independent_original_mix' if independent else 'cascaded_vocals',
        maximum_model_depth=1 if independent else 2,
        model_invocations=2,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--worker-duality', action='store_true')
    parser.add_argument('--source', required=True)
    parser.add_argument('--directory', required=True)
    parser.add_argument('--job', required=True)
    parser.add_argument('--environment', required=True)
    parser.add_argument('--model', default='')
    parser.add_argument('--merge', action='store_true')
    parser.add_argument('--device', default='auto')
    parser.add_argument('--input-kind', default='vocals')
    parser.add_argument('--report', required=True)
    args = parser.parse_args()
    if args.worker_duality:
        result = _worker_separate_duality(
            Path(args.source), Path(args.directory), Path(args.job),
            Path(args.model), Path(args.environment), args.device, merge=bool(args.merge),
        )
        Path(args.report).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    elif args.worker:
        result = _worker_separate(
            Path(args.source), Path(args.directory), Path(args.job),
            Path(args.environment), args.device, args.input_kind,
        )
        Path(args.report).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
