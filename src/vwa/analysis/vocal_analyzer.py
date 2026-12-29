"""Shared acoustic features and content-addressed vocal pitch analysis."""
from __future__ import annotations

if __package__ in (None, ''):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from threading import Lock
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING
import json
import math
import os
import sys
from zipfile import BadZipFile

from vwa.app.vwa_io import cached_file_hash, exclusive_sidecar
from vwa.app.vwa_paths import ROOT, app_resource, effective_components_root, effective_data_root, native_path, resolve_component_path

if TYPE_CHECKING:
    import numpy as np

FORMAT_VERSION = 2
RICH_PITCH_FIELDS = (
    'rmvpe_salience',
    'rmvpe_second_midi',
    'rmvpe_second_salience',
    'swift_midi',
    'swift_confidence',
    'rms_db',
)
FRAME = .01
ENERGY_HOP = .02
ENERGY_WINDOW = .06
PERCEPTUAL_WINDOW = .03
FEATURE_RATE = 8000


@dataclass
class PitchResult:
    time_step_seconds: float
    midi_pitch: np.ndarray
    voiced_mask: np.ndarray


def copy_rich_pitch_attrs(source, target):
    """Preserve optional rich dual-model pitch arrays across dataclass copies."""
    if source is None or target is None:
        return target
    expected = len(getattr(target, 'midi_pitch', ()))
    for field in RICH_PITCH_FIELDS:
        value = getattr(source, field, None)
        if value is not None:
            try:
                if len(value) == expected:
                    setattr(target, field, value)
            except TypeError:
                pass
    return target


def _compute_frame_rms_db(waveform_16k, frame_count: int, hop: int = 160, win: int = 480):
    import numpy as np

    if frame_count <= 0:
        return np.zeros(0, dtype=np.float32)
    x = np.asarray(waveform_16k, dtype=np.float64)
    half = win // 2
    padded = np.pad(x, (half, half + hop), mode='constant')
    sq_cumsum = np.concatenate(([0.0], np.cumsum(padded * padded)))
    centers = np.arange(frame_count, dtype=np.int64) * hop + half
    starts = np.maximum(0, centers - half)
    ends = np.minimum(len(padded), starts + win)
    counts = np.maximum(1, ends - starts)
    rms = np.sqrt(np.maximum(0.0, (sq_cumsum[ends] - sq_cumsum[starts]) / counts))
    return (20.0 * np.log10(np.maximum(rms, 1e-7))).astype(np.float32)


def _extract_second_peak(salience):
    """Vectorized 2nd salience peak at least +-15 bins (300 cents) from argmax."""
    import numpy as np

    n_frames, n_bins = salience.shape
    if n_frames == 0:
        empty = np.zeros(0, dtype=np.float32)
        return empty, empty
    cents_map = np.linspace(0.0, 7180.0, n_bins, dtype=np.float64) + 1997.3794084376191
    primary = np.argmax(salience, axis=1)
    masked = salience.copy()
    bin_idx = np.arange(n_bins)[None, :]
    masked[np.abs(bin_idx - primary[:, None]) <= 15] = 0.0
    sec_idx = np.argmax(masked, axis=1)
    sec_sal = masked[np.arange(n_frames), sec_idx].astype(np.float32)
    sec_midi = np.full(n_frames, np.nan, dtype=np.float32)
    valid = sec_sal > 0.01
    for i in np.flatnonzero(valid):
        c = int(sec_idx[i])
        lo = max(0, c - 4)
        hi = min(n_bins, c + 5)
        w = masked[i, lo:hi]
        wsum = float(np.sum(w))
        if wsum > 1e-8:
            cents = float(np.sum(w * cents_map[lo:hi]) / wsum)
            hz = 10.0 * (2.0 ** (cents / 1200.0))
            sec_midi[i] = float(69.0 + 12.0 * math.log2(max(hz, 1.0) / 440.0))
    return sec_midi, sec_sal


def rich_rmvpe_infer(runner, waveform, sample_rate, original_infer, cancel_checker=None):
    """Run RMVPE once to capture salience/2nd-peak/RMS plus built-in SwiftF0."""
    import numpy as np

    x16 = prepare_audio(waveform, sample_rate)
    has_live_session = (
        getattr(runner, 'session', None) is not None
        and callable(getattr(runner, '_inference_salience', None))
        and callable(getattr(runner, '_salience_to_f0', None))
        and callable(getattr(runner, '_f0_to_interpolated_midi', None))
    )
    if not has_live_session or x16.size == 0:
        return original_infer(runner, x16, 16000, cancel_checker=cancel_checker)

    if cancel_checker and cancel_checker():
        raise InterruptedError('音高提取已取消。')
    clipped = np.clip(np.asarray(x16, dtype=np.float32), -1.0, 1.0)
    salience = runner._inference_salience(clipped, cancel_checker=cancel_checker)
    f0_hz = runner._salience_to_f0(salience, getattr(runner, 'threshold', 0.03))
    voiced_mask = f0_hz > 0
    midi_pitch = runner._f0_to_interpolated_midi(f0_hz)

    from inference.API.rmvpe_api import HOP_LENGTH, RmvpeResult, SAMPLE_RATE

    step = HOP_LENGTH / SAMPLE_RATE
    result = RmvpeResult(time_step_seconds=step, midi_pitch=midi_pitch, voiced_mask=voiced_mask)
    n_frames = len(midi_pitch)
    if salience.ndim == 2 and len(salience) == n_frames:
        result.rmvpe_salience = np.max(salience, axis=1).astype(np.float32)
        sec_midi, sec_sal = _extract_second_peak(salience)
        result.rmvpe_second_midi = sec_midi
        result.rmvpe_second_salience = sec_sal
    result.rms_db = _compute_frame_rms_db(clipped, n_frames, hop=HOP_LENGTH)

    try:
        from vwa.analysis import swift_f0_runner

        times = np.arange(n_frames, dtype=np.float64) * step
        sw = swift_f0_runner.detect_on_grid(clipped, SAMPLE_RATE, times, cancel_checker=cancel_checker)
        if sw is not None:
            result.swift_midi, result.swift_confidence = sw
    except InterruptedError:
        raise
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        # Graceful fallback: RMVPE salience + RMS still work if SwiftF0 is unavailable.
        _ = exc
    return result


def cache_directory(path):
    explicit = os.environ.get('VWA_CAS_CACHE_DIR', '').strip()
    if explicit:
        return Path(explicit) / 'analysis'
    if any(os.environ.get(flag) == '1' for flag in ('BVWA_TESTING', 'VWA_TESTING')):
        return None
    for parent in Path(path).resolve().parents:
        if (parent / 'project.vwa.json').is_file():
            return parent / 'cache/analysis'
    return effective_data_root(ROOT) / 'cache/analysis'


def _identity(path, check):
    import soundfile as sf

    path = Path(path).resolve()
    info = sf.info(native_path(path))
    if not info.frames or not info.samplerate:
        raise ValueError('音频没有可读取的采样。')
    sha = cached_file_hash(path, check=lambda: (check(), False)[1])
    return path, info, sha


def _target(identity, cache):
    path, info, sha = identity
    folder = Path(cache) if cache is not None else cache_directory(path)
    return folder / f'{sha[:16]}-{info.samplerate}.npz' if folder is not None else None


def _read(target, identity, keys=None):
    import numpy as np

    if target is None or not target.is_file():
        return {}
    try:
        with np.load(native_path(target), allow_pickle=False) as archive:
            if (archive['format_version'].item(), archive['sha256'].item()) == (FORMAT_VERSION, identity[2]):
                return {key: archive[key] for key in archive.files if keys is None or key in keys}
    except (OSError, ValueError, KeyError, EOFError, BadZipFile):
        pass
    return {}


@contextmanager
def _acquire(target, suffix, check):
    if target is None:
        yield
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_sidecar(target.with_suffix(suffix), blocking=True, cancel=check):
        yield


def _publish(target, identity, features):
    import numpy as np

    if target is None:
        return
    name = None
    try:
        with NamedTemporaryFile(dir=native_path(target.parent), suffix='.npz', delete=False) as stream:
            name = stream.name
            np.savez_compressed(stream, format_version=FORMAT_VERSION, sha256=identity[2],
                                **{k: v for k, v in features.items() if k not in ('format_version', 'sha256')})
        from vwa.app.vwa_io import replace_file
        replace_file(name, target)
    finally:
        if name:
            Path(name).unlink(missing_ok=True)


def _mono(samples):
    import numpy as np

    if samples.shape[1] == 1:
        return samples[:, 0]
    mean = samples.mean(axis=1)
    powers = np.mean(samples * samples, axis=0)
    return samples[:, int(np.argmax(powers))] if np.mean(mean * mean) < max(powers) * .2 else mean


def _smooth(values, radius):
    import numpy as np

    x = np.arange(-radius, radius + 1)
    kernel = np.exp(-.5 * (x / (radius / 2)) ** 2)
    return np.convolve(np.pad(values, radius, mode='edge'), kernel / kernel.sum(), mode='valid')


def _loudness(audio, rate, check):
    import numpy as np

    length, channels = audio.shape
    hop = max(1, round(rate * ENERGY_HOP))
    half = max(1, round(rate * ENERGY_WINDOW / 2))
    centers = np.arange(0, length, hop, dtype=np.int64)
    batch = max(1, round(10 * rate / hop))
    levels = []
    for i in range(0, len(centers), batch):
        check()
        current = centers[i:i + batch]
        left, right = max(0, int(current[0]) - half), min(length, int(current[-1]) + half + 1)
        block = np.asarray(audio[left:right], dtype=np.float64)
        sums = np.vstack([np.zeros((1, channels)), np.cumsum(block, axis=0)])
        squares = np.vstack([np.zeros((1, channels)), np.cumsum(block * block, axis=0)])
        start = np.maximum(current - half, 0) - left
        end = np.minimum(current + half + 1, length) - left
        counts = (end - start)[:, None]
        means = (sums[end] - sums[start]) / counts
        power = np.maximum(0, (squares[end] - squares[start]) / counts - means * means).mean(axis=1)
        levels.append(10 * np.log10(np.maximum(power, 1e-24)))
    return centers / rate, np.concatenate(levels)


def _wetness(audio):
    import numpy as np

    if audio.shape[1] < 2:
        return -120.
    stride = max(1, len(audio) // 160000)
    stereo = audio[::stride, :2].astype(np.float64)
    mid = .5 * (stereo[:, 0] + stereo[:, 1])
    side = .5 * (stereo[:, 0] - stereo[:, 1])
    voiced = np.abs(mid) > max(1e-4, float(np.percentile(np.abs(mid), 90)) * .08)
    if np.count_nonzero(voiced) < 64:
        return -120.
    middle = float(np.sqrt(np.mean(mid[voiced] ** 2)))
    sides = float(np.sqrt(np.mean(side[voiced] ** 2)))
    return round(20. * float(np.log10(max(sides, 1e-12) / max(middle, 1e-12))), 1)


def expression_signal(audio, rate):
    """Suppress diffuse stereo energy in memory when a centered vocal is present."""
    import numpy as np
    from scipy.ndimage import uniform_filter1d
    from scipy.signal import istft, stft

    audio = audio - audio.mean(axis=0)
    side_mid_db = _wetness(audio)
    if audio.shape[1] != 2 or side_mid_db <= -14. or len(audio) < round(.04 * rate):
        return audio, side_mid_db, False
    mid = audio.mean(axis=1)
    side = .5 * (audio[:, 0] - audio[:, 1])
    mid_power, side_power = np.mean(mid ** 2), np.mean(side ** 2)
    # A polarity reversal or a gain mismatch can also produce strong side energy.
    if mid_power < .03 * side_power or np.mean(mid * side) ** 2 > .8 * mid_power * side_power:
        return audio, side_mid_db, False
    size = 2 * round(.02 * rate)
    _, _, center = stft(mid, nperseg=size, noverlap=3 * size // 4)
    _, _, diffuse = stft(side, nperseg=size, noverlap=3 * size // 4)
    floor = uniform_filter1d(abs(diffuse) ** 2, 3, axis=1, mode='nearest')
    residual = 1. - 1.5 * floor / np.maximum(abs(center) ** 2, 1e-20)
    gain = np.sqrt(np.clip(residual, .01, 1.))
    _, clean = istft(center * gain, nperseg=size, noverlap=3 * size // 4)
    return clean[:len(audio), None], side_mid_db, True


def _k_weighting(rate):
    """BS.1770 shelf and RLB high-pass, bilinear coefficients at the input rate."""
    from vwa.mixdown.mixdown_metering import k_weighting_sos

    return k_weighting_sos(rate)


_REFERENCE = ContextVar('reference_analysis', default=None)
_RECENT = OrderedDict()
_RECENT_LOCK = Lock()


@contextmanager
def reference_analysis(job=None):
    """Scope job writes to the current studio worker. Standalone sessions use memory."""
    token = _REFERENCE.set(Path(job) / 'tuning/.ref_analysis_cache' if job else False)
    try:
        yield
    finally:
        _REFERENCE.reset(token)


def reference_directory():
    return _REFERENCE.get()


def reference_item(digest, kind, options, value=None):
    with _RECENT_LOCK:
        if value is not None:
            entries = _RECENT.setdefault(digest, OrderedDict())
            entries[kind, options] = deepcopy(value)
            entries.move_to_end((kind, options))
            if len(entries) > 8:
                entries.popitem(last=False)
            if len(_RECENT) > 2:
                _RECENT.popitem(last=False)
        if digest in _RECENT:
            _RECENT.move_to_end(digest)
            return deepcopy(_RECENT[digest].get((kind, options)))


def perceptual_loudness_frames(path, cancel=lambda: None):
    directory = reference_directory()
    if directory is None:
        return _loudness_frames(path, cancel)
    import numpy as np

    cancel()
    identity = _identity(path, cancel)
    key = (identity[2], 'loudness', (FORMAT_VERSION, FRAME, PERCEPTUAL_WINDOW, FEATURE_RATE))
    hit = reference_item(*key)
    if hit is not None:
        return hit
    target = directory / (identity[2] + '.loudness.npz') if directory else None
    data = _read(target, identity)
    try:
        t, db = data['times'], data['db']
        meta = json.loads(str(data['metadata']))
        if (str(data['settings']) == repr(key[2]) and t.ndim == 1 and t.shape == db.shape
                and np.isfinite(t).all() and np.isfinite(db).all() and isinstance(meta, dict)):
            return reference_item(*key, (t, db, meta))
    except (KeyError, TypeError, ValueError):
        data = {}
    t, db, meta = _loudness_frames(path, cancel)
    _unchanged(identity, cancel)
    if target:
        target.parent.mkdir(parents=True, exist_ok=True)
        _publish(target, identity, dict(times=t, db=db, settings=repr(key[2]), metadata=json.dumps(meta)))
    return reference_item(*key, (t, db, meta))


def _loudness_frames(path, cancel):
    """Return 10 ms, K-weighted, short-window relative dynamics from a reference."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly, sosfilt

    cancel()
    audio, rate = sf.read(native_path(path), dtype='float64', always_2d=True)
    if not len(audio) or not np.isfinite(audio).all():
        raise ValueError('音频包含无效采样，或读取时文件发生变化。')
    signal, side_mid_db, dereverb = expression_signal(audio, rate)
    cancel()
    analysis_rate = max(rate, FEATURE_RATE)
    if analysis_rate != rate:
        divisor = math.gcd(rate, analysis_rate)
        signal = resample_poly(signal, analysis_rate // divisor, rate // divisor, axis=0)
    weighted = sosfilt(_k_weighting(analysis_rate), signal, axis=0)
    power = np.mean(weighted ** 2, axis=1)
    centers = np.rint(np.arange(0., len(audio) / rate, FRAME) * analysis_rate).astype(int)
    half = round(analysis_rate * PERCEPTUAL_WINDOW / 2)
    start, end = np.maximum(0, centers - half), np.minimum(len(power), centers + half + 1)
    energy = np.r_[0., np.cumsum(power)]
    window_power = (energy[end] - energy[start]) / (end - start)
    db = 10 * np.log10(np.maximum(_smooth(window_power, 2), 1e-24)) - .691
    cancel()
    return np.arange(len(centers)) * FRAME, db, {
        'samplerate': rate, 'channels': audio.shape[1], 'duration_seconds': len(audio) / rate,
        'hop_seconds': FRAME, 'window_seconds': PERCEPTUAL_WINDOW, 'weighting': 'ITU-R BS.1770 K',
        'side_mid_db': side_mid_db, 'dereverb_bypass_applied': dereverb,
    }


def analyze_dry_vocal_health(audio_path, cancel=lambda: None):
    """Summarize signal strength, periodicity, and diffuse decay evidence."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import fftconvolve, resample_poly
    from math import gcd

    cancel()
    audio, rate = sf.read(native_path(audio_path), dtype='float32', always_2d=True)
    if not len(audio) or not np.isfinite(audio).all():
        raise ValueError('Invalid vocal audio')
    _, levels, metadata = perceptual_loudness_frames(audio_path, cancel)
    peak = float(np.percentile(levels, 95))
    floor = float(np.percentile(levels, 10))
    voiced = float(np.mean(levels > max(-55., peak - 30.)))
    side_db = _wetness(audio)
    ratio = float(10 ** (side_db / 20))
    divisor = gcd(rate, 8000)
    mono = resample_poly(audio.mean(axis=1), 8000 // divisor, rate // divisor)
    frame_size, hop = 320, 160
    periodicities, energies = [], []
    for pos in range(0, max(0, len(mono) - frame_size + 1), hop):
        if pos % (hop * 500) == 0:
            cancel()
        frame = mono[pos:pos + frame_size].astype(np.float64)
        frame -= frame.mean()
        energy = float(np.mean(frame * frame))
        energies.append(energy)
        if energy < 1e-8:
            periodicities.append(0.)
            continue
        correlation = fftconvolve(frame, frame[::-1], mode='full')[frame_size - 1:]
        lag_min, lag_max = 8, 114
        # Normalize each lag for the shorter overlap at low fundamentals.
        squares = np.r_[0., np.cumsum(frame * frame)]
        lags = np.arange(lag_min, lag_max + 1)
        norm = np.sqrt(squares[frame_size - lags] * (squares[frame_size] - squares[lags]))
        periodicities.append(float(np.max(correlation[lags] / np.maximum(norm, 1e-12))))
    energies = np.asarray(energies)
    periodicities = np.asarray(periodicities)
    active = energies > max(1e-8, float(np.max(energies, initial=0.)) * .001)
    periodicity = float(np.median(periodicities[active])) if active.any() else 0.
    # Decay frames are well below local peaks but remain above the noise gate.
    if len(energies):
        from scipy.ndimage import maximum_filter1d
        local_peak = maximum_filter1d(energies, size=31, mode='nearest')
        tail = active & (energies < local_peak * .12) & (local_peak > 1e-7)
        tail_ratio = float(tail.sum() / max(1, active.sum()))
    else:
        tail_ratio = 0.
    if peak < -50. or voiced < .05:
        clarity, summary = 'weak_signal', '有效人声偏弱，建议检查分离或素材'
    elif side_db > -10. or (tail_ratio > .35 and periodicity < .995):
        clarity, summary = 'heavy_reverb', '混响较重，建议检查去混响处理'
    # Natural articulation leaves some low-energy decay even in a dry recording.
    elif side_db > -20. or (tail_ratio > .18 and periodicity < .90) or (tail_ratio > .25 and periodicity < .995):
        clarity, summary = 'light_reverb', '轻度混响，整体可用'
    else:
        clarity, summary = 'clean', '干声清晰'
    return {'clarity': clarity, 'wetness_ratio': ratio, 'voiced_ratio': voiced,
            'periodicity': periodicity, 'tail_smear_ratio': tail_ratio,
            'snr_like_db': max(0., peak - floor), 'dereverb_recommended': clarity == 'heavy_reverb',
            'summary_zh': summary, 'side_mid_db': metadata['side_mid_db']}


def expression_note_spans(intervals):
    """Allocate at most 50 ms of lead-in and 120 ms of release around each note."""
    ordered = sorted(enumerate(intervals), key=lambda item: item[1])
    prior_end = 0.
    for position, (index, (start, end)) in enumerate(ordered):
        next_start = ordered[position + 1][1][0] if position + 1 < len(ordered) else end + .24
        # In a shared rest the two extensions meet at a common neutral boundary.
        previous_edge = (prior_end + start) / 2 if position else 0.
        before = min(start, max(start - .05, previous_edge))
        after = max(end, min(end + .12, (end + next_start) / 2))
        yield index, before, start, end, after
        prior_end = max(prior_end, end)


def expression_boundaries(times, level, intervals, gate, hop, *, accepted=None):
    """Trim extensions at the first quiet frame and return a symmetric edge taper."""
    import numpy as np

    inside = np.zeros(len(times), dtype=bool)
    weight = np.zeros(len(times))
    boundaries = []
    accepted = None if accepted is None else set(accepted)
    for _, before, start, end, after in expression_note_spans(intervals):
        if accepted is not None and (start, end) not in accepted:
            continue
        left, onset, release, right = np.searchsorted(times, [before, start, end, after])
        if onset >= release:
            continue
        inside[onset:release] = True
        weight[onset:release] = 1.
        local = level[onset:release]
        local = local[np.isfinite(local)]
        local_gate = max(gate, np.percentile(local, 75) - 30.) if len(local) else gate
        lead_quiet = np.flatnonzero(~(level[left:onset] > local_gate))
        tail = level[release:right]
        previous = np.minimum.accumulate(np.r_[level[release - 1], tail])[:-1]
        # End the decay when the signal falls below the floor or a new attack rises out of it.
        tail_boundary = np.flatnonzero(~(tail > local_gate) | (tail > previous + 7.))
        first = left + lead_quiet[-1] + 1 if len(lead_quiet) else left
        last = release + tail_boundary[0] if len(tail_boundary) else right
        if first < onset:
            edge = max(before, times[first] - hop)
            ramp = np.clip((times[first:onset] - edge) / .03, 0., 1.)
            weight[first:onset] = np.maximum(weight[first:onset], ramp)
            boundaries.append(edge)
        if last > release:
            edge = min(after, times[last - 1] + hop)
            ramp = np.clip((edge - times[release:last]) / .03, 0., 1.)
            weight[release:last] = np.maximum(weight[release:last], ramp)
            boundaries.append(edge)
        elif end < after:
            boundaries.append(end)
    return inside, weight, boundaries


def _activity_boundaries(active):
    import numpy as np

    changes = np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2)
    return changes * FRAME


def _measure(path, info, check):
    import numpy as np
    import soundfile as sf
    import soxr

    audio, rate = sf.read(native_path(path), dtype='float64', always_2d=True)
    if rate != info.samplerate or len(audio) != info.frames or not np.isfinite(audio).all():
        raise ValueError('音频包含无效采样，或读取时文件发生变化。')
    times, db = _loudness(audio, rate, check)
    side_mid_db = _wetness(audio)
    audio = audio.astype(np.float32)
    bins = min(3000, max(24, round(len(audio) / rate * 35)))
    chunk = (len(audio) + bins - 1) // bins
    edges = np.arange(0, len(audio), chunk)
    peaks = np.maximum(np.abs(np.maximum.reduceat(audio, edges, axis=0)),
                       np.abs(np.minimum.reduceat(audio, edges, axis=0))).max(axis=1)
    mono = soxr.resample(_mono(audio), rate, FEATURE_RATE)
    check()
    size, hop = 320, 80
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(mono, (size // 2, size // 2)), size)[::hop]
    energy = np.sqrt(np.mean(windows * windows, axis=1))
    spectrum = np.abs(np.fft.rfft(windows * np.hanning(size), axis=1))
    bands = np.column_stack((spectrum[:, 3:20].mean(axis=1),
                             spectrum[:, 20:65].mean(axis=1), spectrum[:, 65:].mean(axis=1)))
    power = float(np.percentile(energy, 90))
    level = np.log1p(energy * 5 / max(.0005, power))
    edge = np.maximum(0., np.diff(_smooth(level, 2), prepend=0.))
    scaled = np.log1p(bands / np.maximum(np.percentile(bands, 90, axis=0), .001))
    shape = np.column_stack((_smooth(level, 3), _smooth(edge, 4),
                             _smooth(scaled[:, 1], 3), _smooth(scaled[:, 2], 3)))
    active = _smooth(energy, 4) > max(.00035, power * .08)
    return dict(time=times, rms_db=db, energy=energy, shape=shape, active=active,
                peaks=peaks.round(4), side_mid_db=side_mid_db, syllable_bounds=_activity_boundaries(active))


def analyze(path, cancel=lambda: None, *, cache=None):
    """Load or compute the relative loudness, timing cues and stereo wetness once."""
    cancel()
    identity = _identity(path, cancel)
    target = _target(identity, cache)
    data = _read(target, identity)
    if 'rms_db' not in data:
        with _acquire(target, '.lock', cancel):
            data = _read(target, identity)
            if 'rms_db' not in data:
                data.update(_measure(identity[0], identity[1], cancel))
                _unchanged(identity, cancel)
                _publish(target, identity, data)
    return data, identity[1]


def energy_frames(path, cancel=lambda: None, *, window=None):
    """Expose the shared loudness envelope on the established 20 ms grid."""
    import numpy as np

    data, info = analyze(path, cancel)
    rate, length = info.samplerate, info.frames
    times, db = data['time'], data['rms_db']
    hop = max(1, round(rate * ENERGY_HOP))
    half = max(1, round(rate * ENERGY_WINDOW / 2))
    if window is not None:
        start = max(0, math.floor(window[0] * rate / hop) * hop)
        end = min(length, math.ceil(window[1] * rate / hop) * hop + 1)
        if start >= end:
            raise ValueError('所选时间不在参考干声内。')
        first, last = np.searchsorted(times, (start / rate, end / rate))
        times, db = times[first:last], db[first:last]
    return times, db, {'samplerate': rate, 'channels': info.channels, 'duration_seconds': length / rate,
                       'hop_seconds': hop / rate, 'window_seconds': (2 * half + 1) / rate}


def local_energy_gate(
    times,
    db,
    *,
    baseline_db,
    evidence_mask=None,
    window_seconds=6.0,
    stride_seconds=3.0,
    smooth_seconds=0.058,
    local_drop_db=20.0,
    noise_margin_db=8.0,
    max_relax_db=10.0,
    absolute_floor_db=-60.0,
):
    """Compute a conservative, relax-only sliding-window energy floor.

    Operates in physical seconds so 20 ms and 10 ms loudness grids produce
    consistent thresholds. Windows without voiced evidence fall back to
    ``baseline_db`` so quiet instrumental rests never inherit relaxed gates.
    """
    import numpy as np

    t = np.asarray(times, dtype=np.float64)
    y = np.asarray(db, dtype=np.float64)
    n = min(len(t), len(y))
    t = t[:n]
    y = y[:n]
    base = float(baseline_db)
    summary = {
        'applied': False,
        'policy': 'conservative',
        'baseline_db': round(base, 2) if math.isfinite(base) else None,
        'max_relax_db': float(max_relax_db),
        'window_seconds': float(window_seconds),
        'stride_seconds': float(stride_seconds),
        'window_count': 0,
        'relaxed_windows': 0,
        'fallback_windows': 0,
        'min_gate_db': round(base, 2) if math.isfinite(base) else None,
    }
    if n < 3 or not math.isfinite(base) or window_seconds <= 0 or stride_seconds <= 0:
        return np.full(n, base, dtype=np.float64), summary
    finite = np.isfinite(y) & np.isfinite(t)
    if int(finite.sum()) < 3:
        return np.full(n, base, dtype=np.float64), summary

    # Fill any non-finite samples with nearest finite value before edge-padded smoothing.
    filled = y.copy()
    if not finite.all():
        valid_idx = np.flatnonzero(finite)
        filled = np.interp(np.arange(n), valid_idx, y[valid_idx])

    diffs = np.diff(t[finite])
    pos_diffs = diffs[diffs > 1e-6]
    dt = float(np.median(pos_diffs)) if pos_diffs.size else ENERGY_HOP
    kernel_len = max(1, int(round(smooth_seconds / max(dt, 1e-4))))
    if kernel_len % 2 == 0:
        kernel_len += 1
    if kernel_len >= 3:
        # Use a raised Hann kernel (avoiding zero endpoints on tiny kernels).
        kernel = np.hanning(kernel_len + 2)[1:-1]
        kernel = kernel / float(np.sum(kernel))
        pad = kernel_len // 2
        smoothed = np.convolve(np.pad(filled, (pad, pad), mode='edge'), kernel, mode='valid')
    else:
        smoothed = filled

    ev = None
    if evidence_mask is not None:
        ev = np.asarray(evidence_mask, dtype=bool)[:n]
        if len(ev) != n:
            ev = None

    noise_floor = float(np.percentile(smoothed[finite], 2)) + float(noise_margin_db)
    lower_bound = max(noise_floor, float(absolute_floor_db), base - float(max_relax_db))

    t0 = float(t[finite][0])
    t1 = float(t[finite][-1])
    half = float(window_seconds) * 0.5
    if t1 - t0 <= stride_seconds:
        centers = np.asarray([0.5 * (t0 + t1)], dtype=np.float64)
    else:
        count = int(math.floor((t1 - t0) / stride_seconds)) + 1
        centers = t0 + np.arange(count, dtype=np.float64) * float(stride_seconds)
        if centers[-1] < t1 - 1e-6:
            centers = np.append(centers, t1)

    win_gates = np.full(len(centers), base, dtype=np.float64)
    relaxed_windows = 0
    fallback_windows = 0
    for idx, center in enumerate(centers):
        in_win = finite & (t >= center - half) & (t <= center + half)
        if not in_win.any():
            fallback_windows += 1
            continue
        if ev is not None:
            ev_in_win = in_win & ev
            if int(ev_in_win.sum()) < 3:
                fallback_windows += 1
                continue
        local_p90 = float(np.percentile(smoothed[in_win], 90))
        candidate = max(local_p90 - float(local_drop_db), lower_bound)
        gated = min(base, candidate)
        win_gates[idx] = gated
        if gated < base - 1e-3:
            relaxed_windows += 1

    gate = np.interp(t, centers, win_gates)
    gate = np.minimum(base, gate)
    if ev is not None and not ev.any():
        gate = np.full(n, base, dtype=np.float64)
        relaxed_windows = 0
    summary.update({
        'applied': bool(relaxed_windows > 0),
        'window_count': int(len(centers)),
        'relaxed_windows': int(relaxed_windows),
        'fallback_windows': int(fallback_windows),
        'min_gate_db': round(float(np.min(gate)), 2) if n else round(base, 2),
    })
    return gate, summary


def _unchanged(identity, check):
    if cached_file_hash(identity[0], check=lambda: (check(), False)[1]) != identity[2]:
        raise ValueError('分析期间音频文件发生变化，请重新选择。')


def _model_key(model):
    return cached_file_hash(Path(model))


def _pitch_item(target, identity, key):
    import numpy as np

    rich_keys = {f'pitch_{field}' for field in RICH_PITCH_FIELDS}
    data = _read(target, identity, {'pitch_model', 'midi', 'voiced', 'step', *rich_keys})
    try:
        model = data['pitch_model'].item()
        if not isinstance(model, str) or not model or (key is not None and model != key):
            return None
        midi, voiced = data['midi'], np.asarray(data['voiced'], dtype=bool)
        step = float(data['step'].item())
    except (KeyError, ValueError, TypeError):
        return None
    if (midi.ndim != 1 or midi.shape != voiced.shape or midi.dtype.kind not in 'fiu'
            or not .001 <= step <= .1 or not np.isfinite(midi[voiced]).all()):
        return None
    result = PitchResult(step, midi, voiced)
    for field in RICH_PITCH_FIELDS:
        stored = data.get(f'pitch_{field}')
        if stored is not None and stored.ndim == 1 and stored.shape == midi.shape:
            setattr(result, field, np.asarray(stored, dtype=np.float32))
    return result


def reference_pitch(path, cancel, progress=None):
    """Share full tracks between preview, phrase learning and WORLD."""
    cancel()
    identity = _identity(path, cancel)
    directory = reference_directory()
    model = resolve_component_path('dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx')
    version = _model_key(model) if model.is_file() else f'rmvpe-{FORMAT_VERSION}'
    key = (identity[2], 'pitch', version)
    pitch = reference_item(*key)
    if pitch is not None:
        return pitch
    target = _target(identity, directory) if directory else None
    pitch = _pitch_item(target, identity, version)
    if pitch is None:
        pitch = _pitch_item(_target(identity, None), identity, version)
        if pitch is None and progress is not None:
            pitch = infer_pitch(path, cancel, progress)
        if pitch is not None and target:
            _save_pitch(target, identity, version, pitch, cancel)
    cancel()
    return reference_item(*key, pitch)


def cached_rmvpe_pitch(path, cancel=lambda: None, *, cache=None):
    """Read the full-recording RMVPE track without starting a model or writing cache."""
    cancel()
    if cache is None and reference_directory() is not None:
        pitch = reference_pitch(path, cancel)
        if pitch is not None:
            return pitch
    directory = Path(cache) if cache is not None else cache_directory(path)
    if directory is None or not directory.is_dir():
        return None
    try:
        identity = _identity(path, cancel)
    except InterruptedError:
        raise
    except (OSError, RuntimeError, ValueError):
        return None
    pitch = _pitch_item(_target(identity, directory), identity, None)
    if (pitch is None or not math.isclose(pitch.time_step_seconds, FRAME, abs_tol=1e-6)
            or not pitch.voiced_mask.any()
            or abs(len(pitch.midi_pitch) * FRAME - identity[1].duration) > .1):
        return None
    return pitch


def _save_pitch(target, identity, key, result, check):
    import numpy as np

    if target is None:
        return
    _unchanged(identity, check)
    with _acquire(target, '.lock', check):
        data = _read(target, identity)
        midi, voiced = result.midi_pitch, result.voiced_mask
        step = result.time_step_seconds
        hz = np.where(voiced, 440. * np.exp2((midi - 69.) / 12.), 0.)
        semitones = np.rint(np.nan_to_num(midi, nan=-128.))
        edges = np.flatnonzero(np.r_[True, semitones[1:] != semitones[:-1], True]) if len(midi) else np.array([0])
        bounds = np.column_stack((edges[:-1], edges[1:]))
        data.update(pitch_model=key, midi=midi, voiced=voiced, f0=hz, step=step,
                    confidence=np.asarray(voiced, dtype=np.float32),
                    note_bounds=bounds[voiced[bounds[:, 0]]] * step)
        for field in RICH_PITCH_FIELDS:
            value = getattr(result, field, None)
            if value is not None and len(value) == len(midi):
                data[f'pitch_{field}'] = np.asarray(value, dtype=np.float32)
        _publish(target, identity, data)


def prepared_pitch(path, waveform, rate, runner, infer, cancel_checker):
    """Reuse analysis of the same full recording in the preparation worker."""
    def check():
        if cancel_checker and cancel_checker():
            raise InterruptedError('音高提取已取消。')

    check()
    if path is None or not getattr(runner, 'model_path', None) or cache_directory(path) is None:
        return supported_pitch(rich_rmvpe_infer(runner, waveform, rate, infer, cancel_checker=cancel_checker))
    identity = _identity(path, check)
    info = identity[1]
    if abs(len(waveform) / rate - info.duration) > .05:
        return supported_pitch(rich_rmvpe_infer(runner, waveform, rate, infer, cancel_checker=cancel_checker))
    target = _target(identity, None)
    key = _model_key(runner.model_path)
    with _acquire(target, '.pitch.lock', check):
        found = _pitch_item(target, identity, key)
        if found is not None and (getattr(found, 'rmvpe_salience', None) is not None
                                  or getattr(runner, 'session', None) is None):
            return found
        import soundfile as sf

        pcm, original_rate = sf.read(native_path(identity[0]), dtype='float32', always_2d=True)
        result = supported_pitch(rich_rmvpe_infer(runner, pcm, original_rate, infer, cancel_checker=cancel_checker))
        _save_pitch(target, identity, key, result, check)
        return result


def _estimate(paths, work, check, progress):
    import numpy as np
    from contextlib import ExitStack
    from vwa.app.model_batch import model_batch

    if effective_components_root(ROOT) == ROOT and ROOT != Path(__file__).resolve().parents[3]:
        model = ROOT / 'dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx'
        runtime = ROOT / 'dependencies/vocal2midi2'
    else:
        model = resolve_component_path('dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx')
        runtime = app_resource('dependencies/vocal2midi2')
    if not model.is_file() or not runtime.is_dir():
        raise FileNotFoundError('找不到音高分析模型。请安装所需组件后重试。')
    key = _model_key(model)
    identities = {source: _identity(source, check) for source in paths}
    groups = {}
    for source, entry in identities.items():
        groups.setdefault((entry[2], entry[1].samplerate, _target(entry, None)), []).append(source)
    results, missing = {}, []
    with ExitStack() as locks:
        for group_key, group in sorted(groups.items(), key=lambda item: str(item[0])):
            identity = identities[group[0]]
            target = group_key[2]
            locks.enter_context(_acquire(target, '.pitch.lock', check))
            result = _pitch_item(target, identity, key)
            if result is None:
                missing.append((group, identity, target))
            else:
                results.update(dict.fromkeys(group, result))
        if missing:
            spec = {'model': str(model), 'runtime': str(runtime),
                    'paths': [str(identity[0]) for _, identity, _ in missing]}
            with model_batch(__file__, spec, work, check, progress, [paths[group[0]] for group, _, _ in missing],
                             '音高分析失败') as folder:
                for index, (group, identity, target) in enumerate(missing):
                    with np.load(folder / f'{index}.npz', allow_pickle=False) as item:
                        result = PitchResult(float(item['step'].item()), item['midi'], item['voiced'])
                    _save_pitch(target, identity, key, result, check)
                    results.update(dict.fromkeys(group, result))
    return results


def estimate_many(tracks, work, check, progress):
    tracks = tuple(tracks)
    paths = {}
    for track in tracks:
        check()
        track.check_source()
        paths[track.path] = f'提取音高 · {track.name}'
    results = _estimate(paths, work, check, progress) if paths else {}
    curves = {}
    for track in tracks:
        track.check_source()
        result = results[track.path]
        curves[track.id] = (result.midi_pitch, result.time_step_seconds)
    return curves


def infer_pitch(path, cancel, progress, *, window=None):
    """Read a local slice of the shared full-length pitch track."""
    import numpy as np

    path = Path(path).resolve()
    work = effective_data_root(ROOT) / 'cache/analysis-work'
    result = _estimate({path: '正在提取参考人声的音高…'}, work, cancel, lambda _i, text: progress(text))[path]
    if window is None or not len(result.midi_pitch):
        return result
    step = result.time_step_seconds
    grid = window[0] + np.arange(max(0, math.ceil((window[1] - window[0]) / step))) * step
    midi = np.interp(grid, np.arange(len(result.midi_pitch)) * step, result.midi_pitch, left=np.nan, right=np.nan)
    return PitchResult(step, midi, np.isfinite(midi))


def prepare_audio(waveform, sample_rate):
    """Avoid stereo cancellation and hard clipping before the pitch model."""
    import numpy as np
    import soxr
    if type(sample_rate) not in (int, float) or not math.isfinite(sample_rate) or sample_rate < 8000:
        raise ValueError('音高提取需要有效的音频采样率。')
    x = np.asarray(waveform, dtype=np.float32)
    if x.ndim not in (1, 2) or not np.isfinite(x).all():
        raise ValueError('音高提取音频包含无效采样或声道。')
    if not len(x):
        return np.empty(0, dtype=np.float32)
    x = x - np.mean(x, axis=0)
    if x.ndim == 2:
        powers = np.mean(x * x, axis=0)
        average = x.mean(axis=1)
        x = average if np.mean(average * average) >= np.max(powers) * .2 else x[:, np.argmax(powers)]
    if sample_rate != 16000:
        x = soxr.resample(x, float(sample_rate), 16000.0)
    peak = float(np.max(abs(x), initial=0))
    if peak > .98:
        x = x * (.98 / peak)
    return np.ascontiguousarray(x, dtype=np.float32)


def supported_pitch(result):
    """Honor voicing and repair only isolated octave jumps lasting at most 20 ms."""
    import numpy as np
    from dataclasses import replace
    pitch = np.asarray(result.midi_pitch, dtype=np.float32).copy()
    step = result.time_step_seconds
    if pitch.ndim != 1 or not math.isfinite(step) or not .001 <= step <= .1:
        raise ValueError('音高数据或时间步长无效。')
    valid = np.isfinite(pitch) & (pitch >= 0) & (pitch <= 127)
    if result.voiced_mask is not None:
        mask = np.asarray(result.voiced_mask, dtype=bool)
        if mask.shape != pitch.shape:
            raise ValueError('音高与有声标记长度不一致。')
        valid &= mask
    pitch[~valid] = np.nan
    original = pitch.copy()
    for length in range(1, min(2, math.floor(.0200001/step))+1):
        for left in range(1, len(pitch) - length):
            right = left + length
            local = original[left-1:right+1]
            if not np.isfinite(local).all() or abs(local[-1] - local[0]) > .4:
                continue
            reference = np.linspace(local[0], local[-1], length+2)[1:-1]
            delta = local[1:-1] - reference
            # A whole sustained shifted note, semitone ornament or vibrato is
            # not an isolated octave inference error and must remain intact.
            octaves = np.rint(abs(delta) / 12)
            if (np.all((octaves >= 1) & (octaves <= 2)) and np.all(octaves == octaves[0])
                    and np.all(abs(abs(delta) - octaves * 12) < .45)
                    and np.all(np.sign(delta) == np.sign(delta[0]))):
                pitch[left:right] = reference
    return copy_rich_pitch_attrs(result, replace(result, midi_pitch=pitch, voiced_mask=valid))


def verify_acoustic_pitch(path, start, end, expected):
    """Check large disagreements with an independent, weight-free YIN estimate."""
    import numpy as np
    import soundfile as sf
    import librosa
    duration = min(1., end-start)
    if duration < .16:
        return False
    center = (start+end)/2
    with sf.SoundFile(str(path)) as audio:
        audio.seek(max(0,round((center-duration/2)*audio.samplerate)))
        samples=audio.read(round(duration*audio.samplerate),dtype='float32',always_2d=True)
        rate=audio.samplerate
    x=prepare_audio(samples,rate)
    if len(x)<2560:
        return False
    f0=librosa.yin(x,sr=16000,fmin=65,fmax=1400,frame_length=2048,hop_length=160)
    values=69+12*np.log2(np.maximum(f0[3:-3],1e-12)/440)
    return bool(len(values)>=5 and abs(float(np.median(values))-expected)<.45
                and np.percentile(values,90)-np.percentile(values,10)<1.)


def _run(request):
    import numpy as np
    import soundfile as sf

    from vwa.app.runtime_devices import prepare_environment
    from vwa.app.v2m_runtime import configure

    spec = json.loads(request.read_text(encoding='utf-8'))
    configure(Path(spec['runtime']), pitch_only=True)
    prepare_environment({'midi_device': 'cpu', 'cpu_threads': 4, 'dml_adapter': 'auto'})
    from inference.API.rmvpe_api import RmvpeTranscriber

    runner = RmvpeTranscriber(Path(spec['model']), device='cpu', batch_size=1)
    try:
        for index, source in enumerate(spec['paths']):
            (request.parent / 'progress.txt').write_text(str(index), encoding='utf-8')
            audio, rate = sf.read(native_path(source), dtype='float32', always_2d=True)
            result = supported_pitch(runner.infer(prepare_audio(audio, rate), 16000))
            np.savez(request.parent / f'{index}.npz', midi=result.midi_pitch, voiced=result.voiced_mask,
                     step=result.time_step_seconds)
    finally:
        runner.shutdown()


if __name__ == '__main__':
    _run(Path(sys.argv[1]))
