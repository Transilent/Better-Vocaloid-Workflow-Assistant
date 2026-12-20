"""Isolated streaming ONNX execution for declared stereo separators."""
from __future__ import annotations

if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from contextlib import ExitStack
from dataclasses import asdict, replace
import mmap

from vwa.app.common import cancelled, load_config
from vwa.app.multi_file_commit import FileTransactionError, commit_file_pair
from vwa.preparation.separation_registry import SeparationModelSpec, validate_model_spec
from vwa.preparation.separation_spectrogram import SPECTROGRAM_ADAPTERS, RollingOverlapAdd, load_roformer_audio_config


def inspect_onnx_contract(model_path, *, packages_dir=None):
    """Read CPU session metadata. Operator names are heuristic flags only."""
    if packages_dir:
        sys.path.insert(0, str(packages_dir))
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    session = ort.InferenceSession(str(model_path), sess_options=opts, providers=['CPUExecutionProvider'])

    def describe(nodes):
        return [dict(name=node.name, shape=node.shape, dtype=node.type) for node in nodes]

    sensitive = ('Split', 'Concat', 'Einsum', 'ScatterND', 'DFT', 'STFT', 'GridSample', 'Loop')
    with open(model_path, 'rb') as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as graph:
        flags = [op for op in sensitive if graph.find(bytes((34, len(op))) + op.encode()) >= 0]
    return dict(inputs=describe(session.get_inputs()), outputs=describe(session.get_outputs()),
                webgpu_sensitive_ops=flags, operator_scan='heuristic')


def validate_onnx_contract(session, spec):
    validate_model_spec(spec)
    adapter = SPECTROGRAM_ADAPTERS[spec.adapter](spec)
    for nodes, shape in ((session.get_inputs(), adapter.input_shape), (session.get_outputs(), adapter.output_shape)):
        if len(nodes) != 1 or nodes[0].type not in ('tensor(float)', 'tensor(float16)'):
            raise ValueError('Expected a single float32 or float16 tensor')
        actual = nodes[0].shape
        if actual is None or len(actual) != len(shape) or any(
            isinstance(a, int) and a != b for a, b in zip(actual, shape)
        ):
            raise ValueError(f'{nodes[0].name} has shape {actual}, expected {shape}')
    return adapter


def _output_names(spec, merge, input_kind):
    if spec.adapter == 'duality_mask_2stem':
        return ('vocals', 'instrumental') if merge else ('vocals', 'instrumental', 'lead', 'backing')
    if 'vocals' in spec.output_stems and (input_kind == 'mix' or 'lead' not in spec.output_stems):
        return ('vocals', 'instrumental')
    if 'lead' not in spec.output_stems and 'backing' not in spec.output_stems:
        raise ValueError('Missing target stem')
    return ('lead', 'backing')


def _worker_run_onnx(source, directory, job, spec_dict, model_path, packages_dir, device, *,
                     config_path=None, merge=False, input_kind='vocals'):
    directory, job, model_path = Path(directory), Path(job), Path(model_path)
    cancelled(job)
    if device not in ('auto', 'webgpu', 'cpu'):
        raise ValueError('Invalid ONNX device')
    fields = load_roformer_audio_config(config_path) if config_path else {}
    fields.update(spec_dict)
    if 'output_stems' in fields:
        fields['output_stems'] = tuple(fields['output_stems'])
    spec = validate_model_spec(SeparationModelSpec(**fields))
    if packages_dir:
        sys.path.insert(0, str(packages_dir))
    from vwa.state.progress_state import publish
    import numpy as np
    import onnxruntime as ort
    import soundfile as sf
    from vwa.app.runtime_devices import create_session, session_threads

    request_file = job / 'request.json'
    request = json.loads(request_file.read_text(encoding='utf-8')) if request_file.is_file() else {}
    tools = dict(request.get('tools') or {})

    def _make_options():
        opts = ort.SessionOptions()
        opts.enable_mem_pattern = False
        opts.enable_cpu_mem_arena = False
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session_threads(opts, default=6)
        return opts

    requested = 'cpu' if device == 'cpu' else 'webgpu'
    load_started = time.monotonic()
    _, session = create_session(
        model_path,
        _make_options(),
        tools,
        requested,
        label=spec.model_id,
        allow_cpu_fallback=(device == 'auto'),
        options_factory=_make_options,
    )
    cold_load = time.monotonic() - load_started
    active_providers = session.get_providers()
    active_provider = active_providers[0] if active_providers else 'CPUExecutionProvider'
    initial_provider = active_provider
    fallback_chunk = None
    fallback_reason = ''
    completed_gpu_chunks = 0
    completed_cpu_chunks = 0
    if device == 'webgpu' and active_provider != 'WebGpuExecutionProvider':
        raise RuntimeError('当前环境无法使用 WebGPU，请改选“自动”或“CPU”。')


    # Installed 10s and 20s exports share a YAML. Only their fixed time axis varies.
    if spec.model_id == 'bs_roformer_karaoke_onnx' and len(session.get_inputs()) == 1:
        shape = session.get_inputs()[0].shape
        hop = spec.stft_hop_length
        if shape and len(shape) == 4 and isinstance(shape[3], int) and shape[3] > 1 and shape[3] != spec.chunk_size // hop + 1:
            spec = replace(spec, chunk_size=(shape[3] - 1) * hop)
    adapter = validate_onnx_contract(session, spec)
    if hasattr(session, 'disable_fallback'):
        session.disable_fallback()
    ola = RollingOverlapAdd(spec.chunk_size, spec.num_overlap)
    duality = spec.adapter == 'duality_mask_2stem'
    names = _output_names(spec, merge, input_kind)
    directory.mkdir(parents=True, exist_ok=True)
    pending = [directory / f'{name}.pending.wav' for name in names]
    started = time.monotonic()
    inference_sec = 0.
    max_error = 0.
    preserve_pending = False

    def run_chunk(targets, feed, idx):
        nonlocal inference_sec
        run_started = time.monotonic()
        try:
            output = session.run(targets, feed)[0]
        finally:
            inference_sec += time.monotonic() - run_started
        if not np.isfinite(output).all():
            raise ValueError(f'Non-finite ONNX output from {active_provider} at chunk {idx}')
        return output

    def infer(segment):
        nonlocal session, active_provider, fallback_chunk, fallback_reason, completed_cpu_chunks, completed_gpu_chunks
        cancelled(job)
        idx = completed_gpu_chunks + completed_cpu_chunks
        tensor, context = adapter.pack(segment)
        meta = session.get_inputs()[0]
        feed = {meta.name: tensor.astype(np.float16 if meta.type == 'tensor(float16)' else np.float32, copy=False)}
        targets = [session.get_outputs()[0].name]
        try:
            output = run_chunk(targets, feed, idx)
        except Exception as error:
            if device != 'auto' or active_provider == 'CPUExecutionProvider':
                raise
            cancelled(job)
            fallback_chunk = idx
            fallback_reason = f'{type(error).__name__}: {error}'
            print(f'{spec.model_id} CPU fallback at chunk {idx}: {fallback_reason}', flush=True)
            _, session = create_session(model_path, _make_options(), tools, 'cpu', label=spec.model_id)
            validate_onnx_contract(session, spec)
            active_provider = session.get_providers()[0]
            output = run_chunk(targets, feed, idx)
        if output.shape != adapter.output_shape:
            raise ValueError(f'Unexpected output shape {output.shape}')
        result = adapter.unpack(output.astype(np.float32, copy=False), context)
        if active_provider == 'CPUExecutionProvider':
            completed_cpu_chunks += 1
        else:
            completed_gpu_chunks += 1
        publish(job, 'separation', spec.model_id, idx + 1, total)
        print(f'{spec.model_id} {idx + 1}/{total}', flush=True)
        return result

    try:
        with ExitStack() as stack:
            audio = stack.enter_context(sf.SoundFile(str(source)))
            if audio.samplerate != 44100 or audio.channels != 2 or not len(audio):
                raise ValueError('Expected 44.1 kHz stereo audio')
            frames = len(audio)
            total = len(ola.starts(frames))
            original = stack.enter_context(sf.SoundFile(str(source)))
            writers = {name: stack.enter_context(sf.SoundFile(str(path), 'w', 44100, 2, 'FLOAT'))
                       for name, path in zip(names, pending)}
            for start, stems in ola.run(audio, infer):
                cancelled(job)
                if start != original.tell():
                    raise RuntimeError('Discontinuous audio')
                mix = original.read(len(next(iter(stems.values()))), dtype='float32')
                for i in range(0, len(names), 2):
                    a, b = names[i:i + 2]
                    if i:
                        mix = stems['vocals']
                    primary = stems[a] if a in stems else mix - stems[b]
                    residual = mix - primary if a in stems else stems[b]
                    if not np.isfinite(primary).all() or not np.isfinite(residual).all():
                        raise ValueError('Non-finite residual audio')
                    writers[a].write(primary)
                    writers[b].write(residual)
                    max_error = max(max_error, float(np.abs(primary + residual - mix).max()))
            if original.tell() != frames:
                raise RuntimeError('Incomplete output')
        cancelled(job)
        transaction = commit_file_pair(pending, [directory / f'{name}.wav' for name in names])
    except FileTransactionError as error:
        preserve_pending = error.preserve_staging
        raise
    finally:
        if not preserve_pending:
            for path in pending:
                path.unlink(missing_ok=True)

    method = 'original_mix_to_lead_and_remainder' if input_kind == 'mix' else 'total_vocals_then_karaoke'
    if duality:
        method = 'duality_single_pass_vocals' if merge else 'duality_single_pass_3stem'
    elif names[0] == 'vocals':
        method = 'mix_to_vocals'
    return dict(model=model_path.name, engine='onnx-webgpu', method=method, provider=active_provider,
                sha256=spec.sha256, precision=spec.precision, experimental=spec.status != 'production',
                cold_load_sec=cold_load, inference_sec=inference_sec,
                initial_provider=initial_provider, final_provider=active_provider,
                fallback_chunk=fallback_chunk, fallback_reason=fallback_reason, completed_gpu_chunks=completed_gpu_chunks,
                completed_cpu_chunks=completed_cpu_chunks, input_kind=input_kind, sample_rate=44100, samples=frames,
                timeline_offset_seconds=0, batch_size=1, tta=False, output_normalization=False,
                chunk_size=spec.chunk_size, overlap_size=ola.border, ola_peak_buffer_frames=ola.peak_buffer_frames,
                processing_seconds=round(time.monotonic() - started, 2), sum_max_error=max_error,
                transaction=transaction, chorus_transaction=transaction if len(names) == 4 else None,
                maximum_model_depth=1, model_invocations=1)


def run_isolated_onnx_step(source, directory, job, spec, device='auto', *, packages_dir=None,
                           merge=False, input_kind='vocals', report_name='separation-onnx-report.json'):
    if not packages_dir:
        from vwa.preparation import ort_webgpu_runtime
        packages_dir = ort_webgpu_runtime.require_ready()
    report_file = Path(job) / 'temp' / report_name
    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.unlink(missing_ok=True)
    payload = dict(source=str(source), directory=str(directory), job=str(job), spec_dict=asdict(spec),
                   model_path=str(spec.model_path), packages_dir=str(packages_dir), device=device,
                   merge=merge, input_kind=input_kind)
    cmd = [load_config()['python'], '-B', '-u', str(Path(__file__).resolve()),
           '--worker-spec', json.dumps(payload), '--report', str(report_file)]
    from vwa.app.process_control import assign_process_job, terminate_tree
    import queue
    import threading

    env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    process = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    tail: list[str] = []
    out_q: queue.Queue[bytes | None] = queue.Queue()

    def _drain() -> None:
        try:
            if process.stdout is not None:
                for raw_line in process.stdout:
                    out_q.put(raw_line)
        finally:
            out_q.put(None)

    reader = threading.Thread(target=_drain, name='vwa-separation-onnx-stdout', daemon=True)
    try:
        assign_process_job(process)
        reader.start()
        while True:
            cancelled(job)
            try:
                raw_line = out_q.get(timeout=0.05)
            except queue.Empty:
                continue
            if raw_line is None:
                break
            line = raw_line.decode('utf-8', errors='replace').rstrip('\r\n')
            if line:
                print(line, flush=True)
                tail.append(line)
                if len(tail) > 40:
                    tail.pop(0)
        reader.join(timeout=1.0)
        while process.poll() is None:
            cancelled(job)
            time.sleep(.05)
        code = process.wait()
    finally:
        if process.poll() is None:
            terminate_tree(process)
            try:
                process.wait(timeout=5)
                # A forcibly stopped worker cannot run its own staging cleanup.
                for name in _output_names(spec, merge, input_kind):
                    (Path(directory) / f'{name}.pending.wav').unlink(missing_ok=True)
            except subprocess.TimeoutExpired:
                pass
        if process.stdout is not None:
            try:
                process.stdout.close()
            except OSError:
                pass
    cancelled(job)
    if code != 0 or not report_file.is_file():
        detail = '\n'.join(tail[-12:])
        raise RuntimeError(f'{spec.model_id} failed ({code}) {detail}')
    return json.loads(report_file.read_text(encoding='utf-8'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker-spec', required=True)
    parser.add_argument('--report', required=True)
    args = parser.parse_args()
    result = _worker_run_onnx(**json.loads(args.worker_spec))
    Path(args.report).write_text(json.dumps(result), encoding='utf-8')
