"""Bounded stereo excerpts using the production separation stages."""
from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import subprocess
from time import perf_counter

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from vwa.app.common import DATA_ROOT, fingerprint, load_config, resolve_tools
from vwa.app.vwa_io import exclusive_sidecar, resilient_tempdir
from vwa.mixdown.mixdown_metering import StreamingMeter
from vwa.preparation import separation_artifacts as stages

RATE = 44100
MODELS = ('dual', 'duality', 'roformer_onnx', 'duality_karaoke')


def _ensure_readable_audio(audio_path, cache_root=None):
    """Return a soundfile-readable mono/stereo path, decoding containers or multichannel (>2ch) via ffmpeg."""
    path = Path(audio_path)
    needs_ffmpeg = False
    try:
        info = sf.info(path)
        if info.channels <= 2:
            return path
        needs_ffmpeg = True
    except (sf.LibsndfileError, RuntimeError):
        if not path.is_file():
            raise
        needs_ffmpeg = True
    if not needs_ffmpeg:
        return path
    try:
        ffmpeg = resolve_tools(load_config(resolve_paths=False)).get('ffmpeg')
    except (OSError, ValueError, KeyError, TypeError):
        ffmpeg = ''
    if not ffmpeg or not Path(ffmpeg).is_file():
        # If soundfile can read multichannel audio directly without FFmpeg, let read_stereo downmix in-memory.
        try:
            if sf.info(path).channels > 2:
                return path
        except (sf.LibsndfileError, RuntimeError):
            pass
        raise ValueError('该音频格式暂无法直接试听，请检查 FFmpeg 或改用 WAV/FLAC/MP3。')
    stat = path.stat()
    key = fingerprint([str(path.resolve()), stat.st_size, stat.st_mtime_ns])
    root = Path(cache_root or DATA_ROOT / 'cache/separation_audition') / '_decoded'
    root.mkdir(parents=True, exist_ok=True)
    decoded = root / f'{key}.wav'
    with exclusive_sidecar(root / f'{key}.lock', blocking=True, timeout=None):
        if not decoded.is_file():
            tmp = root / f'.{key}.part.wav'
            cmd = [
                str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-y',
                '-i', str(path), '-map', '0:a:0', '-vn',
                '-ar', str(RATE), '-ac', '2', '-c:a', 'pcm_f32le', str(tmp),
            ]
            kwargs = {'check': True, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.PIPE}
            if os.name == 'nt':
                kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            try:
                subprocess.run(cmd, **kwargs)
                tmp.replace(decoded)
            except (OSError, subprocess.SubprocessError) as ff_exc:
                tmp.unlink(missing_ok=True)
                raise ValueError('无法解码该本地音频以供试听，请检查文件是否损坏。') from ff_exc
    sf.info(decoded)
    return decoded


def audition_window(audio_path, start_sec=0., duration_sec=15., pad_sec=3., chunk_sec=None):
    info = sf.info(audio_path)
    if (not all(math.isfinite(x) for x in (start_sec, duration_sec, pad_sec))
            or start_sec < 0 or pad_sec < 0 or start_sec >= info.duration
            or (chunk_sec is not None and (not math.isfinite(chunk_sec) or chunk_sec <= 0))):
        raise ValueError('Invalid audition window')
    end = min(info.duration, start_sec + min(30., max(3., duration_sec)))
    left, right = max(0., start_sec - pad_sec), end + pad_sec
    if chunk_sec:
        left = math.floor(left / chunk_sec) * chunk_sec
        right = math.ceil(right / chunk_sec) * chunk_sec
    return dict(start_sec=start_sec, duration_sec=end - start_sec, padded_start_sec=left,
                padded_end_sec=min(info.duration, right), sample_rate=RATE)


def suggest_audition_window(audio_path, duration_sec=15., *, cache_dir=None):
    """Rank sustained vocal-band activity and spectral change in half-second blocks."""
    readable = _ensure_readable_audio(audio_path, cache_root=cache_dir)
    scores = []
    with sf.SoundFile(readable) as f:
        size = max(1, f.samplerate // 2)
        previous = None
        for block in f.blocks(blocksize=size, fill_value=0, always_2d=True):
            spectrum = np.abs(np.fft.rfft(block.mean(axis=1) * np.hanning(size)))
            band = spectrum[60:2000]
            unit = band / (np.linalg.norm(spectrum) + 1e-10)
            flux = 0. if previous is None else np.linalg.norm(np.maximum(unit - previous, 0))
            scores.append(np.linalg.norm(unit) * (1 + flux) * min(1., block.std() * 100))
            previous = unit
    length = min(len(scores), round(2 * min(30., max(3., duration_sec))))
    start = int(np.argmax(np.convolve(scores, np.ones(length), 'valid'))) / 2
    return audition_window(readable, start, duration_sec)


def read_stereo(path, start, duration):
    """Read only the requested interval, on the pipeline's stereo 44.1 kHz timeline."""
    source = _ensure_readable_audio(path)
    with sf.SoundFile(source) as f:
        rate = f.samplerate
        f.seek(round(start * rate))
        data = f.read(round((start + duration) * rate) - f.tell(), dtype='float32', always_2d=True)
    if not len(data):
        raise ValueError('Expected non-empty audio')
    bad = int(np.count_nonzero(~np.isfinite(data)))
    if bad:
        if bad / data.size >= 0.01:
            raise ValueError('Expected finite mono or stereo audio')
        data = np.nan_to_num(data, nan=0.0, posinf=0.0, neginf=0.0)
    if data.shape[1] > 2:
        left = data[:, 0::2].mean(axis=1)
        right = data[:, 1::2].mean(axis=1)
        data = np.stack([left, right], axis=1).astype('float32', copy=False)
    if rate != RATE:
        divisor = math.gcd(rate, RATE)
        data = resample_poly(data, RATE // divisor, rate // divisor, axis=0)
    count = round(duration * RATE)
    if count < 1 or len(data) < count - max(2, math.ceil(RATE / rate)):
        raise ValueError('Incomplete audio interval')
    if len(data) < count:
        data = np.pad(data, ((0, count - len(data)), (0, 0)))
    return np.broadcast_to(data[:count], (count, 2))


def _matched_stems(paths, offset, frames, output):
    output.mkdir(parents=True, exist_ok=True)
    stems = {}
    target = -18.
    for key, path in paths.items():
        audio, _ = sf.read(path, start=offset, frames=frames, always_2d=True, dtype='float32')
        if len(audio) != frames or not np.isfinite(audio).all():
            raise ValueError('Invalid separated excerpt')
        raw = output / (key + '.wav')
        sf.write(raw, audio, RATE, subtype='FLOAT')
        meter = StreamingMeter(RATE, measure_peak=False)
        meter.observe(audio)
        lufs = meter.report()['integrated_lufs']
        peak = 20 * math.log10(max(1e-12, float(np.abs(audio).max())))
        if lufs is not None:
            target = min(target, lufs - peak - 1., lufs + 24.)
        power = np.add.reduceat((audio ** 2).mean(axis=1), np.arange(0, frames, 882))
        stems[key] = dict(path=str(output / (key + '-matched.wav')), raw_path=str(raw),
                          lufs=lufs, peak_dbfs=peak, active_ratio=float(np.mean(power > 882e-5)))
    for stem in stems.values():
        gain = target - stem['lufs'] if stem['lufs'] is not None else 0.
        stem['trim_db'] = min(gain, -1. - stem['peak_dbfs'])
        audio, _ = sf.read(stem['raw_path'], always_2d=True, dtype='float32')
        audio *= 10 ** (stem['trim_db'] / 20)
        n = min(frames // 2, RATE // 100)
        if n:
            ramp = np.linspace(0., 1., n)[:, None]
            audio[:n] *= ramp
            audio[-n:] *= ramp[::-1]
        sf.write(stem['path'], audio, RATE, subtype='PCM_16')
    return stems


def run_separation_audition(audio_path, start_sec=0., duration_sec=15., *, pad_sec=3., chunk_sec=None,
                            separator_model='dual', partition_policy='repair', cache_dir=None,
                            runner=None, options=None, registry=None):
    """Injected runner(source_wav, output_dir, model) writes vocals/lead/backing and returns telemetry."""
    started = perf_counter()
    from vwa.preparation.pipeline import separate

    if (separator_model not in (*MODELS, 'roformer') and
            (registry is None or separator_model not in registry.presets or not registry.presets[separator_model].candidate)):
        raise ValueError('Invalid separator model')
    policy = stages.normalize_partition_policy(partition_policy)
    options = options or {}
    readable = _ensure_readable_audio(audio_path, cache_root=cache_dir)
    window = audition_window(readable, start_sec, duration_sec, pad_sec, chunk_sec)
    left = window['padded_start_sec']
    audio = read_stereo(readable, left, window['padded_end_sec'] - left)
    identity = 'production'
    if runner is not None:
        identity = ['injected', getattr(runner, 'cache_id', repr(runner))]
    processing = {key: options[key] for key in ('separation_device', 'dml_adapter', 'cpu_threads',
                                              'roformer_device', 'separation_flow') if key in options}
    # Local plans can share immutable first stages. Keep audition WAVs per preset.
    shared = registry and not runner and (registry.presets[separator_model].candidate
                                         or separator_model in ('duality', 'duality_karaoke'))
    group = 'local-plans' if shared else separator_model
    signature = fingerprint([hashlib.sha256(audio.tobytes()).hexdigest(), window, group,
                             identity, processing])
    job = Path(cache_dir or DATA_ROOT / 'cache/separation_audition') / signature
    source = job / 'audio/source.wav'
    source.parent.mkdir(parents=True, exist_ok=True)
    tools = {} if runner else load_config(resolve_paths=False)
    tools.update({k: options[k] for k in ('separation_device', 'dml_adapter', 'cpu_threads') if k in options})
    request = dict(voice_mode=separator_model, partition_policy=policy, tools=tools,
                   roformer_device=options.get('roformer_device', 'auto'),
                   separation_flow=options.get('separation_flow', 'cascade'), suppress_shared_notes=False)

    def raw_stage(root, sha, frames):
        files = ('vocals.wav', 'lead.wav', 'backing.wav')
        sig = fingerprint([signature, sha])
        cached = stages.load_stage_cache(root, 'pass1', sig, files, frames)
        if cached:
            return cached[0], cached[1], True, 0.
        with resilient_tempdir(root) as scratch:
            before = perf_counter()
            report = runner(source, Path(scratch), separator_model) or {}
            seconds = perf_counter() - before
            directory, _ = stages.commit_stage_cache(root, 'pass1', sig, scratch, files, report, frames)
        return directory, report, False, seconds

    with exclusive_sidecar(job / '.lock', blocking=True, timeout=None):
        # libsndfile includes a timestamp in FLOAT WAV headers. Preserve the
        # original file hash across runs, checking decoded samples for corruption.
        try:
            saved, rate = sf.read(source, always_2d=True, dtype='float32')
            valid = rate == RATE and np.array_equal(saved, audio)
        except (OSError, RuntimeError):
            valid = False
        if not valid:
            sf.write(source, audio, RATE, subtype='FLOAT')
        from vwa.preparation.separation_plan import build_separation_plan
        plan = build_separation_plan(separator_model, request, registry=registry)
        paths, report, computed, elapsed = separate(job, request, audition=True, plan=plan,
                                                    raw_stage=raw_stage if runner else None)
        offset = round((start_sec - left) * RATE)
        frames = min(len(audio) - offset, round(window['duration_sec'] * RATE))
        clips = job / 'clips'
        if shared:
            clips /= fingerprint(separator_model)
        stems = _matched_stems(dict(source=source, **paths), offset, frames, clips / policy)
    chorus = report.get('chorus', {})
    cold = sum(row.get('cold_load_sec', 0.) for stage, row in [('pass1', report), ('pass2', chorus)]
               if stage in computed)
    inference = max(0., elapsed - cold) if computed else 0.
    total = perf_counter() - started
    device = dict(initial_provider=report.get('initial_provider', report.get('provider')),
                  final_provider=(chorus or report).get('final_provider', (chorus or report).get('provider')),
                  fallback_reason=report.get('fallback_reason') or chorus.get('fallback_reason', ''))
    device.update(report.get('device_telemetry', {}))
    fields = ('initial_provider', 'final_provider', 'fallback_chunk', 'fallback_reason',
              'completed_cpu_chunks', 'completed_gpu_chunks', 'cold_load_sec', 'inference_sec')
    device['stages'] = {name: {key: row[key] for key in fields if key in row}
                        for name, row in (('pass1', report), ('pass2', chorus)) if row}
    timings = dict(cold_load_sec=cold, inference_sec=inference, postprocess_sec=max(0., total - cold - inference),
                   total_sec=total, reused_separation=not computed)
    peaks = [row['ola_peak_buffer_frames'] for row in (report, chorus) if 'ola_peak_buffer_frames' in row]
    if peaks:
        timings['ola_peak_buffer_frames'] = max(peaks)
    return dict(window=window, stems=stems, partition_policy=policy, separator_model=separator_model,
                device_telemetry=device, timings=timings)
