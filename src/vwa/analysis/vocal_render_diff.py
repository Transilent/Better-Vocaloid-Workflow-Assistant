"""Acoustic diff critic comparing a reference vocal stem against a rendered virtual singer vocal.

Qt-free pure NumPy/SciPy module shared by the desktop Render-Diff Critic drawer and
white-box MCP diagnostics. Never imports ``vwa.chorus`` or Qt.
"""
from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np

from vwa.analysis.audio_primitives import resample_audio
from vwa.analysis.phrase_segmenter import format_note_lyrics, segment_vocal_phrases
from vwa.analysis.vocal_structure import note_body_median_pitch, split_long_activity_spans

_LOG = logging.getLogger(__name__)
ANALYSIS_SR = 16000
FRAME_STEP = 0.01  # 10 ms frame grid


def ordered_phone_matches(left: Sequence[tuple], right: Sequence[tuple], radius: float):
    """Find maximum-coverage monotonic phoneme matches and detect competing clock assignments.

    Extracted from ``chorus_precision`` into ``vwa.analysis`` so both Chorus alignment and
    Render-Diff acoustic diagnosis share one verified implementation without reverse imports.
    """
    if not left or not right:
        return (), False
    shifts = np.subtract.outer([row[1] for row in left], [row[1] for row in right])
    allowed = (np.equal.outer([row[0] for row in left], [row[0] for row in right]) & (abs(shifts) <= radius))
    width, length = allowed.shape

    def coverage(mask):
        counts = np.zeros((width + 1, length + 1), dtype=np.int32)
        for i, row in enumerate(mask, 1):
            previous = counts[i - 1]
            counts[i, 1:] = np.maximum.accumulate(np.maximum(previous[1:], previous[:-1] + row))
        return counts

    before = coverage(allowed)
    count = int(before[-1, -1])
    if not count:
        return (), False
    after = coverage(allowed[::-1, ::-1])[::-1, ::-1]
    optimal = allowed & (before[:-1, :-1] + 1 + after[1:, 1:] == count)
    ranks = before[:-1, :-1][optimal]
    deltas = shifts[optimal]
    low, high = np.full(count, np.inf), np.full(count, -np.inf)
    np.minimum.at(low, ranks, deltas)
    np.maximum.at(high, ranks, deltas)
    ambiguous = bool(np.any(high - low >= 0.060))
    matches = []
    i, j = width, length
    while i and j and before[i, j]:
        if allowed[i - 1, j - 1] and before[i, j] == before[i - 1, j - 1] + 1:
            matches.append((left[i - 1], right[j - 1]))
            i -= 1
            j -= 1
        elif before[i - 1, j] >= before[i, j - 1]:
            i -= 1
        else:
            j -= 1
    return tuple(reversed(matches)), ambiguous


def _load_mono_audio(path: str | Path, target_sr: int = ANALYSIS_SR) -> tuple[np.ndarray, int]:
    """Load mono float32 waveform resampled to ``target_sr``."""
    import soundfile as sf

    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f'找不到音频文件：{source}')
    samples, sr = sf.read(source, dtype='float32', always_2d=True)
    mono = np.mean(samples, axis=1, dtype=np.float32) if samples.shape[1] > 1 else samples[:, 0]
    if sr != target_sr and mono.size > 0:
        mono = resample_audio(mono, sr, target_sr)
    return np.asarray(mono, dtype=np.float32), int(target_sr)


def _frame_rms_db(samples: np.ndarray, sr: int, step: float = FRAME_STEP, win: float = 0.03) -> np.ndarray:
    hop = max(1, int(round(sr * step)))
    win_n = max(hop, int(round(sr * win)))
    n_frames = max(0, int(math.ceil(len(samples) / hop)))
    if n_frames == 0:
        return np.zeros(0, dtype=np.float32)
    x = np.asarray(samples, dtype=np.float64)
    half = win_n // 2
    padded = np.pad(x, (half, half + hop), mode='constant')
    sq = np.concatenate(([0.0], np.cumsum(padded * padded)))
    centers = np.arange(n_frames, dtype=np.int64) * hop + half
    starts = np.maximum(0, centers - half)
    ends = np.minimum(len(padded), starts + win_n)
    rms = np.sqrt(np.maximum(0.0, (sq[ends] - sq[starts]) / np.maximum(1, ends - starts)))
    return (20.0 * np.log10(np.maximum(rms, 1e-7))).astype(np.float32)


def _frame_breathiness(samples: np.ndarray, sr: int, step: float = FRAME_STEP) -> np.ndarray:
    """Compute per-frame high-frequency breathiness proxy (3.2–7.5 kHz / full-band energy)."""
    hop = max(1, int(round(sr * step)))
    n_fft = 512
    n_frames = max(0, int(math.ceil(len(samples) / hop)))
    if n_frames == 0:
        return np.zeros(0, dtype=np.float32)
    x = np.asarray(samples, dtype=np.float32)
    pad_right = max(n_fft, (n_frames - 1) * hop + n_fft - len(x) - n_fft // 2 + 1)
    padded = np.pad(x, (n_fft // 2, pad_right), mode='constant')
    # Vectorized strided framing + single batched 2D rfft (50x faster, zero GIL loop contention).
    frames = np.lib.stride_tricks.sliding_window_view(padded, n_fft)[::hop][:n_frames]
    window = np.hanning(n_fft).astype(np.float32)
    spec = np.abs(np.fft.rfft(frames * window[None, :], axis=1)) ** 2
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    high_mask = (freqs >= 3200.0) & (freqs <= min(7500.0, sr * 0.48))
    full_mask = freqs >= 80.0
    total = np.sum(spec[:, full_mask], axis=1)
    high = np.sum(spec[:, high_mask], axis=1)
    out = np.zeros(n_frames, dtype=np.float32)
    valid = total > 1e-10
    out[valid] = (high[valid] / total[valid]).astype(np.float32)
    return out


def _estimate_f0_autocorr(samples: np.ndarray, sr: int, step: float = FRAME_STEP) -> tuple[float, np.ndarray, np.ndarray]:
    """Batched vectorized autocorrelation F0 estimator (65–1100 Hz) used as deterministic fallback."""
    hop = max(1, int(round(sr * step)))
    win_n = max(512, int(round(sr * 0.04)))
    n_frames = max(0, int(math.ceil(len(samples) / hop)))
    midi = np.full(n_frames, np.nan, dtype=np.float32)
    voiced = np.zeros(n_frames, dtype=bool)
    if n_frames == 0:
        return step, midi, voiced
    min_lag = max(2, int(sr / 1100.0))
    max_lag = min(win_n - 2, int(sr / 65.0))
    rms_db = _frame_rms_db(samples, sr, step=step)
    active_floor = max(-52.0, float(np.percentile(rms_db, 85)) - 28.0) if rms_db.size else -52.0
    active_idx = np.flatnonzero(rms_db >= active_floor)
    if active_idx.size == 0:
        return step, midi, voiced
    x = np.asarray(samples, dtype=np.float32)
    pad_right = max(win_n, (n_frames - 1) * hop + win_n - len(x) - win_n // 2 + 1)
    padded = np.pad(x, (win_n // 2, pad_right), mode='constant')
    windows = np.lib.stride_tricks.sliding_window_view(padded, win_n)[::hop]
    fft_n = 1 << (win_n * 2 - 1).bit_length()
    # Only the short lag range survives each FFT batch on long recordings.
    ac = np.empty((len(active_idx), max_lag + 1))
    for start in range(0, len(active_idx), 512):
        frames = windows[active_idx[start:start + 512]].astype(np.float64)
        frames -= np.mean(frames, axis=1, keepdims=True)
        spec = np.fft.rfft(frames, n=fft_n, axis=1)
        ac[start:start + 512] = np.fft.irfft(spec * np.conj(spec), n=fft_n, axis=1)[:, :max_lag + 1]
    ac0 = ac[:, 0]
    for row_i, frame_i in enumerate(active_idx):
        if ac0[row_i] <= 1e-10:
            continue
        region = ac[row_i, min_lag:max_lag + 1] / ac0[row_i]
        if region.size < 3:
            continue
        peaks = np.flatnonzero((region[1:-1] >= region[:-2]) & (region[1:-1] > region[2:]) & (region[1:-1] >= 0.45)) + 1
        if peaks.size == 0:
            continue
        best_val = float(np.max(region[peaks]))
        strong = peaks[region[peaks] >= max(0.55, best_val * 0.88)]
        idx = int(strong[0] if strong.size else peaks[int(np.argmax(region[peaks]))])
        lag = float(min_lag + idx)
        if 0 < idx < region.size - 1:
            y0, y1, y2 = float(region[idx - 1]), float(region[idx]), float(region[idx + 1])
            denom = y0 - 2.0 * y1 + y2
            if abs(denom) > 1e-9:
                lag += 0.5 * (y0 - y2) / denom
        hz = sr / max(1.0, lag)
        if 65.0 <= hz <= 1100.0:
            midi[frame_i] = float(69.0 + 12.0 * math.log2(hz / 440.0))
            voiced[frame_i] = True
    return step, midi, voiced


def _extract_pitch(path: Path, samples: np.ndarray, sr: int,
                   pitch_extractor: Callable | None = None,
                   cancel: Callable[[], None] | None = None) -> tuple[float, np.ndarray, np.ndarray]:
    import os

    if pitch_extractor is not None:
        return pitch_extractor(path)
    if os.environ.get('VWA_TESTING') != '1':
        try:
            from vwa.analysis.vocal_analyzer import infer_pitch
            res = infer_pitch(str(path), cancel or (lambda: None), lambda _msg: None)
            if res is not None and len(res.midi_pitch) > 0:
                step = float(res.time_step_seconds)
                midi = np.asarray(res.midi_pitch, dtype=np.float32)
                voiced = np.asarray(res.voiced_mask, dtype=bool) & np.isfinite(midi)
                if abs(step - FRAME_STEP) > 1e-4:
                    n_out = max(1, int(round(len(midi) * step / FRAME_STEP)))
                    t_in = np.arange(len(midi), dtype=np.float64) * step
                    t_out = np.arange(n_out, dtype=np.float64) * FRAME_STEP
                    midi = np.interp(t_out, t_in, np.where(voiced, midi, np.nan)).astype(np.float32)
                    voiced = np.isfinite(midi) & (np.interp(t_out, t_in, voiced.astype(np.float32)) >= 0.5)
                    step = FRAME_STEP
                return step, midi, voiced
        except InterruptedError:
            raise
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            _LOG.debug('Pitch extractor fell back to autocorr: %s', exc)
    return _estimate_f0_autocorr(samples, sr, step=FRAME_STEP)


def _envelope_activity(rms_db: np.ndarray) -> np.ndarray:
    if rms_db.size == 0:
        return np.zeros(0, dtype=np.float64)
    floor = max(-58.0, float(np.percentile(rms_db, 90)) - 34.0)
    act = np.clip((rms_db.astype(np.float64) - floor) / 34.0, 0.0, 1.0)
    return act


def _onset_envelope(act: np.ndarray) -> np.ndarray:
    if act.size < 2:
        return np.zeros_like(act)
    diff = np.diff(act, prepend=act[0])
    return np.maximum(0.0, diff)


def estimate_global_offset(ref_rms_db: np.ndarray, ren_rms_db: np.ndarray, *,
                           step: float = FRAME_STEP, max_lag_s: float = 30.0) -> tuple[float, float]:
    """Estimate global time offset (seconds) so ``t_ren = t_ref + offset_s``."""
    a = _envelope_activity(ref_rms_db)
    b = _envelope_activity(ren_rms_db)
    if a.size < 8 or b.size < 8 or float(np.std(a)) < 1e-4 or float(np.std(b)) < 1e-4:
        return 0.0, 0.0
    a0 = a - float(np.mean(a))
    b0 = b - float(np.mean(b))
    max_lag = min(int(round(max_lag_s / step)), max(len(a0), len(b0)) - 1)
    n_fft = 1 << (len(a0) + len(b0) - 1).bit_length()
    # Cross-correlate b against a: positive lag k means b[t + k] aligns with a[t].
    corr_full = np.fft.irfft(np.fft.rfft(b0, n=n_fft) * np.conj(np.fft.rfft(a0, n=n_fft)), n=n_fft)
    norm = math.sqrt(float(np.dot(a0, a0) * np.dot(b0, b0))) + 1e-9
    pos = corr_full[:max_lag + 1]
    neg = corr_full[n_fft - max_lag:] if max_lag > 0 else np.zeros(0)
    lags = np.concatenate((np.arange(-max_lag, 0), np.arange(0, max_lag + 1)))
    vals = np.concatenate((neg, pos)) / norm
    best_i = int(np.argmax(vals))
    best_lag = float(lags[best_i])
    best_corr = float(vals[best_i])
    if 0 < best_i < len(vals) - 1:
        y0, y1, y2 = float(vals[best_i - 1]), float(vals[best_i]), float(vals[best_i + 1])
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-9:
            best_lag += max(-0.5, min(0.5, 0.5 * (y0 - y2) / denom))
    return round(best_lag * step, 4), round(max(-1.0, min(1.0, best_corr)), 4)


def _correlation_at_offset(ref_rms_db: np.ndarray, ren_rms_db: np.ndarray,
                           offset_s: float, *, step: float = FRAME_STEP) -> float:
    """Compute normalized envelope correlation at a caller-supplied global offset."""
    a = _envelope_activity(ref_rms_db)
    b = _envelope_activity(ren_rms_db)
    if a.size < 8 or b.size < 8 or float(np.std(a)) < 1e-4 or float(np.std(b)) < 1e-4:
        return 0.0
    a0 = a - float(np.mean(a))
    b0 = b - float(np.mean(b))
    lag = int(round(float(offset_s) / step))
    r0 = max(0, -lag)
    t0 = max(0, lag)
    n = min(len(a0) - r0, len(b0) - t0)
    if n < 8:
        return 0.0
    norm = math.sqrt(float(np.dot(a0, a0) * np.dot(b0, b0))) + 1e-9
    corr = float(np.dot(a0[r0:r0 + n], b0[t0:t0 + n])) / norm
    return round(max(-1.0, min(1.0, corr)), 4)


def estimate_loudness_match_db(ref_rms_db: np.ndarray, ren_rms_db: np.ndarray) -> float:
    """Return gain (dB) to apply to rendered audio to match active-frame median RMS of reference."""
    def _active_median(db: np.ndarray) -> float | None:
        if db.size == 0:
            return None
        floor = max(-54.0, float(np.percentile(db, 90)) - 22.0)
        active = db[db >= floor]
        return float(np.median(active)) if active.size >= 4 else None

    ref_med = _active_median(ref_rms_db)
    ren_med = _active_median(ren_rms_db)
    if ref_med is None or ren_med is None:
        return 0.0
    return round(max(-18.0, min(18.0, ref_med - ren_med)), 2)


def _estimate_local_shift_ms(ref_act: np.ndarray, ren_act: np.ndarray, start_i: int, end_i: int,
                             offset_frames: int, *, step: float = FRAME_STEP, max_shift_s: float = 0.28) -> float:
    # Keep zero residual lag eligible when a global advance trims the first phrase.
    start_i = max(0, start_i, -offset_frames)
    end_i = min(len(ref_act), end_i, len(ren_act) - offset_frames)
    if end_i <= start_i:
        return 0.0
    ref_seg = _onset_envelope(ref_act[start_i:end_i])
    if ref_seg.size < 8 or float(np.max(ref_seg)) < 1e-4:
        return 0.0
    max_lag = int(round(max_shift_s / step))
    best_lag = 0
    best_score = -1.0
    ref_norm = math.sqrt(float(np.dot(ref_seg, ref_seg))) + 1e-9
    for lag in range(-max_lag, max_lag + 1):
        rs = start_i + offset_frames + lag
        re = rs + len(ref_seg)
        if rs < 0 or re > len(ren_act):
            continue
        ren_seg = _onset_envelope(ren_act[rs:re])
        if len(ren_seg) != len(ref_seg):
            continue
        denom = ref_norm * (math.sqrt(float(np.dot(ren_seg, ren_seg))) + 1e-9)
        score = float(np.dot(ref_seg, ren_seg)) / denom
        # Tiny preference for smaller shifts on ties.
        score -= abs(lag) * 1e-4
        if score > best_score:
            best_score = score
            best_lag = lag
    return round(best_lag * step * 1000.0, 1) if best_score > 0.15 else 0.0


def _vibrato_depth_cents(midi_seg: np.ndarray, voiced_seg: np.ndarray, step: float = FRAME_STEP) -> float | None:
    """Estimate sustained vibrato amplitude (cents, 4–8 Hz bandpass std * sqrt(2)) on voiced frames."""
    valid = voiced_seg & np.isfinite(midi_seg)
    if int(np.count_nonzero(valid)) < int(round(0.32 / step)):
        return None
    # Measure longest contiguous voiced span inside the segment.
    idx = np.flatnonzero(valid)
    splits = np.where((np.diff(idx) > 2) | (np.abs(np.diff(midi_seg[idx])) > 1.0))[0] + 1
    runs = np.split(idx, splits)
    longest = max(runs, key=len)
    if len(longest) < int(round(0.32 / step)):
        return None
    y = midi_seg[longest].astype(np.float64) * 100.0
    # Trim onset/release edges (15% each) and detrend linear drift.
    trim = max(1, int(len(y) * 0.15))
    body = y[trim:-trim] if len(y) > 2 * trim + 8 else y
    t = np.arange(len(body), dtype=np.float64)
    slope, intercept = np.polyfit(t, body, 1)
    resid = body - (slope * t + intercept)
    spec = np.fft.rfft(resid * np.hanning(len(resid)))
    freqs = np.fft.rfftfreq(len(resid), d=step)
    band = (freqs >= 3.8) & (freqs <= 8.2)
    if not np.any(band):
        return 0.0
    # RMS amplitude in cents of the vibrato band.
    band_energy = float(np.sum(np.abs(spec[band]) ** 2))
    total_scale = max(1.0, len(resid) ** 2 / 4.0)
    return round(math.sqrt(2.0 * band_energy / total_scale), 1)


def _normalize_phrases(phrases: Sequence | None, notes: Sequence[dict] | None,
                       ref_rms_db: np.ndarray, step: float) -> list[dict]:
    notes_list = sorted((dict(n) for n in (notes or ())), key=lambda n: float(n.get('start', 0.0)))
    notes_by_id = {str(n.get('id', '')): n for n in notes_list if n.get('id')}

    def midpoint(note):
        onset = float(note.get('start', 0.))
        return (onset + max(onset, float(note.get('end') or onset))) / 2

    out = []
    if phrases:
        for i, p in enumerate(phrases):
            if isinstance(p, dict):
                pid = str(p.get('phrase_id') or p.get('id') or f'p{i}')
                start = float(p.get('start', 0.0))
                end = float(p.get('end', 0.0))
                lyric_display = str(p.get('lyric_display') or p.get('lyric') or '')
                score_lyrics = str(p.get('score_lyrics') or p.get('score') or '')
                note_ids = tuple(str(k) for k in (p.get('note_ids') or ()))
            else:
                pid = str(getattr(p, 'phrase_id', f'p{i}'))
                start = float(getattr(p, 'start', 0.0))
                end = float(getattr(p, 'end', 0.0))
                lyric_display = str(getattr(p, 'lyric_display', '') or '')
                note_ids = tuple(str(k) for k in getattr(p, 'note_ids', ()))
                score_lyrics = ''
            p_notes = [notes_by_id[k] for k in note_ids if k in notes_by_id] if note_ids else [
                n for n in notes_list if start <= midpoint(n) < end
            ]
            if not score_lyrics and p_notes:
                score_lyrics = format_note_lyrics(n.get('lyric', '') for n in p_notes)
            if not lyric_display:
                lyric_display = score_lyrics or f'第 {i + 1} 句'
            if end > start:
                out.append({
                    'phrase_id': pid, 'number': i, 'start': start, 'end': end,
                    'lyric_display': lyric_display, 'score_lyrics': score_lyrics,
                    'notes': p_notes,
                })
        if out:
            return out

    if notes_list:
        groups = segment_vocal_phrases(notes_list, track_id='diff')
        return _normalize_phrases(groups, notes_list, ref_rms_db, step)

    # Fallback: segment reference vocal activity directly into phrases.
    act = _envelope_activity(ref_rms_db)
    active = act > 0.15
    if not np.any(active):
        dur = len(ref_rms_db) * step
        return [{'phrase_id': 'p0', 'number': 0, 'start': 0.0, 'end': max(0.5, dur),
                 'lyric_display': '整段人声', 'score_lyrics': '', 'notes': []}]
    padded = np.r_[False, active, False]
    starts = np.flatnonzero(~padded[:-1] & padded[1:])
    ends = np.flatnonzero(padded[:-1] & ~padded[1:])
    # Merge gaps shorter than 0.45s.
    merged: list[tuple[int, int]] = []
    min_gap = int(round(0.45 / step))
    for s, e in zip(starts, ends):
        if merged and s - merged[-1][1] < min_gap:
            merged[-1] = (merged[-1][0], int(e))
        else:
            merged.append((int(s), int(e)))
    spans = []
    for s, e in merged:
        if (e - s) * step < 0.25:
            continue
        sub = split_long_activity_spans([(s * step, e * step)], act, step, max_seconds=10.5, max_window=9.5)
        spans.extend(sub)
    for i, (t0, t1) in enumerate(spans):
        out.append({
            'phrase_id': f'p{i}', 'number': i, 'start': round(float(t0), 3), 'end': round(float(t1), 3),
            'lyric_display': f'乐句 {i + 1}', 'score_lyrics': '', 'notes': [],
        })
    return out


_HOST_DISPLAY = {
    'svp': 'SynthV',
    'ustx': 'OpenUtau',
    'acep': 'ACE Studio',
    'acep2': 'ACE Studio',
    'vpr': 'VOCALOID',
    'vprx': 'VOCALOID',
    'vsqx': 'VOCALOID',
    'tlpx': 'TuneLab',
}
_CHANNEL_DISPLAY = {
    'PIT': '音高 (PIT)',
    'pitchBend': '弯音 (PitchBend)',
    'pitd': '音高偏移 (PITD)',
    'pitchDelta': '音高偏移 (Pitch)',
    'loudness': '响度 (Loudness)',
    'dynamics': '力度 (Dynamics)',
    'dyn': '力度 (DYN)',
    'energy': '能量 (Energy)',
    'breathiness': '气声 (Breathiness)',
    'brec': '气声 (BRE)',
    'tension': '张力 (Tension)',
    'tenc': '张力 (TENC)',
    'voicing': '实声 (Voicing)',
}


def _host_name(host_capabilities: Any) -> str:
    fmt = str(getattr(host_capabilities, 'format', '') or '').lower()
    return _HOST_DISPLAY.get(fmt, '编辑器')


def _channel_label(channel: str) -> str:
    return _CHANNEL_DISPLAY.get(channel, channel)


def _channel_support(host_capabilities: Any, feature: str) -> tuple[bool, str]:
    if host_capabilities is None:
        return True, feature
    if feature == 'pitch':
        fmt = str(getattr(host_capabilities, 'format', '')).lower()
        channel = {'svp': 'pitchDelta', 'ustx': 'pitd', 'vsqx': 'PIT',
                   'vpr': 'pitchBend', 'vprx': 'pitchBend', 'acep': 'pitchDelta'}.get(fmt)
        return bool(channel and getattr(host_capabilities, 'writable_container', None) is not False), channel or 'pitch'
    feats = getattr(host_capabilities, 'features', None) or {}
    cap = feats.get(feature)
    if cap is None:
        return False, ''
    status = getattr(cap, 'status', 'unsupported')
    return status in ('direct', 'approximated'), str(getattr(cap, 'target_channel', '') or feature)


def _tone_tip(notes, diffs):
    """Limit pronunciation lookup to pitch alerts with Chinese score lyrics."""
    if not any(re.search(r'[一-鿿]|[a-zü][1-6]$', str(n.get('lyric', '')), re.I) for n in notes):
        return ''
    from vwa.analysis.tone_alignment import analyze_tone_alignment

    try:
        rows = [dict(n, id=str(i)) for i, n in enumerate(notes)]
        report = analyze_tone_alignment(rows, language='auto')
    except (ValueError, KeyError, TypeError, OSError, ImportError) as error:
        _LOG.debug('Skipping optional render tone analysis: %s', error)
        return ''
    flagged = {n['start'] for n in diffs if n['flag'] == 'pitch'}
    for issue in report['issues']:
        if issue['category'] == 'checked_tone_too_long' or (flagged and round(issue['start'], 3) not in flagged):
            continue
        tone = issue['tone']
        hint = issue.get('rescue_hint') or {2: '字头低起上挑', 5: '字头低起上挑', 4: '字头抬高后回落'}.get(
            tone, '检查字头滑音与前字的衔接')
        return f"「{issue['lyric']}」第 {tone} 声可能倒字，可试用曲线救字，{hint}。"
    return ''


def analyze_vocal_render_diff(
    reference_audio: str | Path,
    rendered_audio: str | Path,
    *,
    phrases: Sequence | None = None,
    notes: Sequence[dict] | None = None,
    host_capabilities: Any = None,
    pitch_extractor: Callable | None = None,
    global_offset_s: float | None = None,
    transpose_semitones: float | None = None,
    reference_phones: Sequence[tuple] | None = None,
    rendered_phones: Sequence[tuple] | None = None,
    cancel: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Compare reference vocal stem against rendered virtual singer vocal stem.

    Returns a JSON-serializable structured report suitable for both desktop UI A/B
    diagnosis and text-only LLM/MCP iteration.
    """
    if cancel:
        cancel()
    ref_path, ren_path = Path(reference_audio), Path(rendered_audio)
    ref_wav, sr = _load_mono_audio(ref_path, ANALYSIS_SR)
    if cancel:
        cancel()
    ren_wav, _ = _load_mono_audio(ren_path, ANALYSIS_SR)

    ref_db = _frame_rms_db(ref_wav, sr, step=FRAME_STEP)
    ren_db = _frame_rms_db(ren_wav, sr, step=FRAME_STEP)
    gain_db = estimate_loudness_match_db(ref_db, ren_db)
    ren_db_matched = ren_db + gain_db

    if global_offset_s is None:
        offset_s, offset_corr = estimate_global_offset(ref_db, ren_db_matched, step=FRAME_STEP)
    else:
        offset_s = float(global_offset_s)
        offset_corr = _correlation_at_offset(ref_db, ren_db_matched, offset_s, step=FRAME_STEP)
    offset_frames = int(round(offset_s / FRAME_STEP))

    ren_peak = float(np.max(np.abs(ren_wav))) if ren_wav.size else 0.0
    ren_peak_dbfs = round(20.0 * math.log10(max(ren_peak, 1e-7)), 2)
    ren_clipped = int(np.count_nonzero(np.abs(ren_wav) >= 0.999)) if ren_wav.size else 0
    ren_p10 = float(np.percentile(ren_db, 10)) if ren_db.size else -140.0
    ren_p90 = float(np.percentile(ren_db, 90)) if ren_db.size else -140.0
    ren_active_ratio = float(np.mean(ren_db >= max(-45.0, ren_p90 - 20.0))) if ren_db.size else 0.0
    suspected_full_mix = bool(
        ren_db.size >= 500
        and ren_p10 > -32.0
        and (ren_p90 - ren_p10) < 16.0
        and ren_active_ratio > 0.85
    )
    low_align_conf = bool(offset_corr < 0.45 and ref_db.size >= 50)
    warnings_list: list[str] = []
    if low_align_conf:
        warnings_list.append(
            f'全局时间对齐置信度偏低（corr={offset_corr:.2f}），对比结果可能不可靠；请确认原唱与渲染干声属于同一段落，或检查 global_offset_s 符号。'
        )
    if ren_peak_dbfs > 0.0 or ren_clipped > 0:
        warnings_list.append(
            f'渲染音频存在削波或超 0 dBFS（峰值 {ren_peak_dbfs:+.2f} dBFS，超限采样 {ren_clipped} 个），可能影响响度与音高分析。'
        )
    if suspected_full_mix:
        warnings_list.append(
            '检测到渲染音频休止段能量持续偏高，疑似混入伴奏/完整混音而非纯人声干声，音高与气声对比结果可能失真。'
        )

    if cancel:
        cancel()
    step, ref_midi, ref_voiced = _extract_pitch(ref_path, ref_wav, sr, pitch_extractor, cancel)
    if cancel:
        cancel()
    _, ren_midi, ren_voiced = _extract_pitch(ren_path, ren_wav, sr, pitch_extractor, cancel)

    ref_breath = _frame_breathiness(ref_wav, sr, step=FRAME_STEP)
    ren_breath = _frame_breathiness(ren_wav, sr, step=FRAME_STEP)
    ref_act = _envelope_activity(ref_db)
    ren_act = _envelope_activity(ren_db_matched)

    # Detect whole-octave/key transposition so intentional key changes don't pollute pitch diffs.
    if transpose_semitones is None:
        n_overlap = min(len(ref_midi), len(ren_midi) - offset_frames) if offset_frames >= 0 else min(
            len(ref_midi) + offset_frames, len(ren_midi))
        if n_overlap > 10:
            r0 = max(0, -offset_frames)
            t0 = max(0, offset_frames)
            both = ref_voiced[r0:r0 + n_overlap] & ren_voiced[t0:t0 + n_overlap]
            if int(np.count_nonzero(both)) >= 10:
                raw_diff = ren_midi[t0:t0 + n_overlap][both] - ref_midi[r0:r0 + n_overlap][both]
                med_st = float(np.median(raw_diff))
                rounded = round(med_st)
                detected_transpose = float(rounded) if abs(rounded) >= 3 and abs(med_st - rounded) <= 0.35 else 0.0
            else:
                detected_transpose = 0.0
        else:
            detected_transpose = 0.0
    else:
        detected_transpose = float(transpose_semitones)

    # Optional phoneme-level alignment anchors via shared ordered_phone_matches.
    phone_matches: tuple = ()
    if reference_phones and rendered_phones:
        shifted_ren_phones = [(lbl, s - offset_s, e - offset_s) for lbl, s, e in rendered_phones]
        phone_matches, _ = ordered_phone_matches(reference_phones, shifted_ren_phones, radius=0.45)

    phrase_specs = _normalize_phrases(phrases, notes, ref_db, step)
    phrase_reports: list[dict[str, Any]] = []
    all_issues: list[dict[str, Any]] = []

    pitch_maes, timing_abs, loud_abs, breath_abs = [], [], [], []
    for spec in phrase_specs:
        if cancel:
            cancel()
        p_start, p_end = spec['start'], spec['end']
        s_i = max(0, int(round(p_start / step)))
        e_i = min(len(ref_db), int(round(p_end / step)))
        if e_i <= s_i + 2:
            continue

        # 1) Timing shift: prefer phoneme anchors inside phrase if available, else onset cross-corr.
        p_phone_deltas = [
            (b[1] - a[1]) * 1000.0
            for a, b in phone_matches
            if p_start - 0.05 <= a[1] <= p_end + 0.05
        ]
        if len(p_phone_deltas) >= 2:
            timing_ms = round(float(np.median(p_phone_deltas)), 1)
        else:
            timing_ms = _estimate_local_shift_ms(ref_act, ren_act, s_i, e_i, offset_frames, step=step)
        shift_frames = offset_frames + int(round(timing_ms / 1000.0 / step))

        # Slice aligned frame windows.
        ren_s = s_i + shift_frames
        ren_e = e_i + shift_frames
        clip_left = max(0, -ren_s)
        clip_right = max(0, ren_e - len(ren_db_matched))
        rs0, re0 = s_i + clip_left, e_i - clip_right
        ts0, te0 = ren_s + clip_left, ren_e - clip_right
        if re0 <= rs0 + 2 or te0 <= ts0 + 2:
            continue

        # 2) Pitch & vibrato diff.
        r_m = ref_midi[rs0:re0]
        r_v = ref_voiced[rs0:re0]
        t_m = ren_midi[ts0:te0] - detected_transpose
        t_v = ren_voiced[ts0:te0]
        both_v = r_v & t_v & np.isfinite(r_m) & np.isfinite(t_m)
        if detected_transpose:
            # Transposed consonants and tails often lock onto different harmonics.
            both_v &= (ref_act[rs0:re0] > .35) & (ren_act[ts0:te0] > .35)
        if int(np.count_nonzero(both_v)) >= 3:
            cents_diff = (t_m[both_v] - r_m[both_v]) * 100.0
            pitch_bias = round(float(np.median(cents_diff)), 1)
            pitch_mae = round(float(np.mean(np.abs(cents_diff))), 1)
            pitch_maes.append(pitch_mae)
        else:
            pitch_bias, pitch_mae = 0.0, 0.0

        ref_vib = _vibrato_depth_cents(r_m, both_v, step=step)
        ren_vib = _vibrato_depth_cents(t_m, both_v, step=step)
        vibrato_diff = round(ren_vib - ref_vib, 1) if (ref_vib is not None and ren_vib is not None) else 0.0

        # 3) Loudness & breathiness diff on active frames.
        r_db_seg = ref_db[rs0:re0]
        t_db_seg = ren_db_matched[ts0:te0]
        active_seg = (ref_act[rs0:re0] > 0.2) | (ren_act[ts0:te0] > 0.2)
        if int(np.count_nonzero(active_seg)) >= 3:
            loud_diff = round(float(np.median(t_db_seg[active_seg] - r_db_seg[active_seg])), 2)
            dyn_diff = round(
                float(np.percentile(t_db_seg[active_seg], 90) - np.percentile(t_db_seg[active_seg], 20))
                - float(np.percentile(r_db_seg[active_seg], 90) - np.percentile(r_db_seg[active_seg], 20)),
                2,
            )
            breath_diff = round(float(np.median(ren_breath[ts0:te0][active_seg] - ref_breath[rs0:re0][active_seg])), 3)
            loud_abs.append(abs(loud_diff))
            breath_abs.append(abs(breath_diff))
        else:
            loud_diff, dyn_diff, breath_diff = 0.0, 0.0, 0.0
        timing_abs.append(abs(timing_ms))

        # 4) Per-note diff breakdown first so suggestions can call out exact syllables.
        note_diffs: list[dict[str, Any]] = []
        for note in spec['notes']:
            ns = float(note.get('start', 0.0))
            ne = float(note.get('end', 0.0))
            if ne <= ns:
                continue
            r_body = note_body_median_pitch(ref_midi, step, ns, ne)['median']
            t_body = note_body_median_pitch(ren_midi, step, ns + shift_frames * step, ne + shift_frames * step)['median']
            n_pitch_diff = round(float((t_body - detected_transpose) - r_body) * 100.0, 1) if (
                r_body is not None and t_body is not None) else 0.0
            ni0 = max(0, int(round(ns / step)))
            ni1 = min(len(ref_db), int(round(ne / step)))
            ti0 = max(0, ni0 + shift_frames)
            ti1 = min(len(ren_db_matched), ni1 + shift_frames)
            n_loud = round(
                float(np.median(ren_db_matched[ti0:ti1])) - float(np.median(ref_db[ni0:ni1])), 1
            ) if (ni1 > ni0 and ti1 > ti0) else 0.0
            flag = 'pitch' if abs(n_pitch_diff) >= 35.0 else ('loudness' if abs(n_loud) >= 4.0 else '')
            note_diffs.append({
                'note_id': str(note.get('id', '')),
                'lyric': str(note.get('lyric', '')),
                'start': round(ns, 3),
                'end': round(ne, 3),
                'pitch_diff_cents': n_pitch_diff,
                'loudness_diff_db': n_loud,
                'flag': flag,
            })

        # 5) Build structured issues & natural, actionable host-aware suggestions.
        issues: list[dict[str, Any]] = []
        suggestions: list[dict[str, Any]] = []
        host = _host_name(host_capabilities)
        offending_pitch_words = [
            f"{n['lyric']}({n['pitch_diff_cents']:+.0f}¢)"
            for n in sorted(note_diffs, key=lambda x: -abs(x['pitch_diff_cents']))
            if abs(n['pitch_diff_cents']) >= 35.0 and format_note_lyrics([n['lyric']])
        ][:3]
        offending_loud_words = [
            f"{n['lyric']}({n['loudness_diff_db']:+.1f}dB)"
            for n in sorted(note_diffs, key=lambda x: -abs(x['loudness_diff_db']))
            if abs(n['loudness_diff_db']) >= 3.5 and format_note_lyrics([n['lyric']])
        ][:3]

        def _add_issue(category: str, sev: str, summary_zh: str, metric: float, unit: str, feature_key: str,
                       action_zh: str):
            supported, ch = _channel_support(host_capabilities, feature_key)
            item = {
                'phrase_id': spec['phrase_id'],
                'phrase_number': spec['number'],
                'lyric_display': spec['lyric_display'],
                'score_lyrics': spec['score_lyrics'],
                'category': category,
                'severity': sev,
                'summary_zh': summary_zh,
                'metric_value': metric,
                'unit': unit,
                'suggested_channel': ch or feature_key,
                'host_supported': supported,
            }
            issues.append(item)
            all_issues.append(item)
            suffix = '' if supported else '（当前格式不支持直接写该参数，建议导到 SynthV / ACE / OpenUtau 后再修）'
            suggestions.append({
                'category': category,
                'feature': feature_key,
                'target_channel': ch or feature_key,
                'host_supported': supported,
                'action_zh': action_zh + suffix,
            })

        pitch_alert = abs(pitch_bias) >= 22.0 or pitch_mae >= 35.0
        if detected_transpose and pitch_alert:
            # Retain raw MAE in the report, but require sustained evidence before
            # recommending a detune correction after a key change.
            pitch_alert = len(cents_diff) >= 10 and abs(pitch_bias) >= 22.0 and (
                np.mean(np.abs(cents_diff - pitch_bias) <= 35.0) >= .65)
        if pitch_alert:
            sev = 'high' if (abs(pitch_bias) >= 45.0 or pitch_mae >= 65.0) else 'medium'
            direction = '偏高' if pitch_bias > 0 else '偏低'
            semi_hint = '约半个半音' if 38.0 <= abs(pitch_bias) <= 68.0 else f'约 {abs(pitch_bias):.0f} 音分'
            words_hint = f"重点照顾「{'、'.join(offending_pitch_words)}」这几个字，" if offending_pitch_words else ''
            if abs(pitch_bias) < 22.0:
                direction = '波动'
                advice = f'这句局部音准起伏偏差较大（均差 {pitch_mae:.0f}¢）。{words_hint}建议对照原唱 A 在 {host} 里把拐弯和滑音拉回中心音高。'
            elif pitch_bias > 0:
                advice = f'这句整体唱得有点偏高（{pitch_bias:+.0f}¢，容易听着发紧）。建议在 {host} 里把本句音高线往下压{semi_hint}，{words_hint}起音滑音顺自然一点。'
            else:
                advice = f'这句整体略偏低（{pitch_bias:+.0f}¢，容易显得发虚/掉气）。建议在 {host} 里把音高线托高{semi_hint}，{words_hint}尤其稳住句尾别往下坠。'
            _, pitch_channel = _channel_support(host_capabilities, 'pitch')
            advice = f'{_channel_label(pitch_channel or "pitchDelta")} · {advice}'
            advice += _tone_tip(spec['notes'], note_diffs)
            _add_issue('pitch', sev, f'音准{direction} {pitch_bias:+.0f}¢（均差 {pitch_mae:.0f}¢）',
                       pitch_bias, 'cents', 'pitch', advice)
        if abs(vibrato_diff) >= 14.0:
            sev = 'medium' if abs(vibrato_diff) >= 22.0 else 'low'
            label = '颤音偏重' if vibrato_diff > 0 else '颤音偏弱'
            advice = (
                f'长音颤音晃得比原唱重（{vibrato_diff:+.0f}¢），建议在 {host} 里把长音后半段的颤音幅度收小一点，让收腔更稳。'
                if vibrato_diff > 0 else
                f'长音尾段听起来偏直、少了原唱的波动感（弱 {abs(vibrato_diff):.0f}¢），建议在 {host} 里给长音中后段加一点柔和颤音。'
            )
            _add_issue('vibrato', sev, f'{label} ({vibrato_diff:+.0f}¢)', vibrato_diff, 'cents', 'pitch', advice)
            issues[-1]['classification'] = 'stylistic' if sev == 'low' else 'defect'
        if abs(timing_ms) >= 35.0:
            sev = 'high' if abs(timing_ms) >= 75.0 else 'medium'
            label = '整体拖拍' if timing_ms > 0 else '整体抢拍'
            grid_hint = f'{abs(timing_ms):.0f} ms'
            advice = (
                f'这句进拍慢了约 {abs(timing_ms):.0f} ms（听感拖拍发懒）。建议在 {host} 里把本句音符整体往前挪 {grid_hint}，或把句首辅音提前一点，立刻会利落很多。'
                if timing_ms > 0 else
                f'这句抢拍了约 {abs(timing_ms):.0f} ms（听起来有点赶）。建议在 {host} 里把本句音符整体往后松 {grid_hint}，留出换气和起音的呼吸感。'
            )
            _add_issue('timing', sev, f'{label} {timing_ms:+.0f} ms', timing_ms, 'ms', 'phoneme_timing', advice)
        if abs(loud_diff) >= 3.5:
            sev = 'high' if abs(loud_diff) >= 5.5 else 'medium'
            label = '响度偏冲' if loud_diff > 0 else '响度塌陷'
            _, l_ch = _channel_support(host_capabilities, 'loudness')
            ch_txt = _channel_label(l_ch or 'loudness')
            lw_hint = f"尤其是「{'、'.join(offending_loud_words)}」，" if offending_loud_words else ''
            advice = (
                f'这句唱得有点太冲（比原唱响 {loud_diff:+.1f} dB），{lw_hint}建议在 {host} 的{ch_txt}通道稍微压低约 {abs(loud_diff):.1f} dB，留出强弱层次。'
                if loud_diff > 0 else
                f'这句情绪明显塌下去了（比原唱轻 {abs(loud_diff):.1f} dB），{lw_hint}建议在 {host} 的{ch_txt}通道整体推高约 +{abs(loud_diff):.1f} dB，把重音字顶起来。'
            )
            _add_issue('loudness', sev, f'{label} {loud_diff:+.1f} dB', loud_diff, 'dB', 'loudness', advice)
        if abs(breath_diff) >= 0.06:
            sev = 'medium' if abs(breath_diff) >= 0.16 else 'low'
            label = '气声偏重' if breath_diff > 0 else '气声偏干'
            _, b_ch = _channel_support(host_capabilities, 'breathiness')
            ch_txt = _channel_label(b_ch or 'breathiness')
            advice = (
                f'这句气声偏多、吐字有点发虚。建议在 {host} 的{ch_txt}通道收一点气声，适当补强张力/实声让字头更清楚。'
                if breath_diff > 0 else
                f'这句听感偏干偏实，少了原唱松弛的气息感。建议在 {host} 的{ch_txt}通道加一点气声，同时把张力稍微放柔。'
            )
            _add_issue('breathiness', sev, f'{label} ({breath_diff:+.2f})', breath_diff, 'ratio', 'breathiness', advice)

        sev_score = min(
            100.0,
            abs(pitch_bias) * 0.7 + pitch_mae * 0.4 + abs(timing_ms) * 0.45
            + abs(loud_diff) * 6.5 + abs(breath_diff) * 120.0 + abs(vibrato_diff) * 0.4,
        )
        p_sev = 'high' if any(i['severity'] == 'high' for i in issues) else (
            'medium' if issues else 'ok')
        phrase_reports.append({
            'phrase_id': spec['phrase_id'],
            'number': spec['number'],
            'time': f'{int(p_start // 60):02d}:{int(p_start % 60):02d}',
            'start': round(p_start, 3),
            'end': round(p_end, 3),
            'lyric_display': spec['lyric_display'],
            'score_lyrics': spec['score_lyrics'],
            'severity': p_sev,
            'severity_score': round(sev_score, 1),
            'timing_shift_ms': timing_ms,
            'pitch_bias_cents': pitch_bias,
            'pitch_mae_cents': pitch_mae,
            'vibrato_diff_cents': vibrato_diff,
            'loudness_diff_db': loud_diff,
            'dynamic_range_diff_db': dyn_diff,
            'breathiness_diff': breath_diff,
            'issues': issues,
            'suggestions': suggestions,
            'note_diffs': note_diffs,
        })

    mean_sev = float(np.mean([p['severity_score'] for p in phrase_reports])) if phrase_reports else 0.0
    similarity = round(max(0.0, min(100.0, 100.0 - mean_sev * 0.85)), 1)
    sev_order = {'high': 0, 'medium': 1, 'low': 2}
    top_issues = sorted(all_issues, key=lambda x: (sev_order.get(x['severity'], 3), -abs(float(x['metric_value']))))

    return {
        'schema_version': 1,
        'reference_audio': str(ref_path),
        'rendered_audio': str(ren_path),
        'global_offset_ms': round(offset_s * 1000.0, 1),
        'offset_correlation': offset_corr,
        'loudness_match_gain_db': gain_db,
        'detected_transpose_semitones': detected_transpose,
        'overall_similarity_score': similarity,
        'warnings': warnings_list,
        'input_health': {
            'rendered_peak_dbfs': ren_peak_dbfs,
            'rendered_clipped_samples': ren_clipped,
            'low_alignment_confidence': low_align_conf,
            'suspected_full_mix': suspected_full_mix,
        },
        'summary': {
            'total_phrases': len(phrase_reports),
            'flagged_phrases': sum(1 for p in phrase_reports if p['issues']),
            'pitch_mae_cents': round(float(np.mean(pitch_maes)), 1) if pitch_maes else 0.0,
            'timing_mae_ms': round(float(np.mean(timing_abs)), 1) if timing_abs else 0.0,
            'loudness_mae_db': round(float(np.mean(loud_abs)), 2) if loud_abs else 0.0,
            'breathiness_mae': round(float(np.mean(breath_abs)), 3) if breath_abs else 0.0,
        },
        'top_issues': top_issues[:20],
        'phrases': phrase_reports,
    }
