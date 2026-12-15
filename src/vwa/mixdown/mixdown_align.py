"""Multi-source vocal-to-backing automatic time alignment for Mixdown.

Sign convention (matching ``mixdown_bus.VocalBus`` and ``MixdownAlignment.qml``):
- ``offset_seconds > 0``: delays the vocal track (pads leading silence).
- ``offset_seconds < 0``: advances the vocal track (trims leading audio).

Two complementary stages (up to ``±30 s`` search range, with strict statistical
rejection so uncorrelated audio never receives a random offset):
1. **Guide vocal reference** (highest precision, ~1–5 ms): when a sample-locked
   separated guide vocal (e.g. sibling ``lead.wav`` / ``vocals.wav`` from the
   same prepared song) matches the backing duration, aligns vocal ↔ guide vocal
   via zero-mean overlap-normalized 10 ms RMS + spectral-flux correlation.
2. **Harmonic chroma + spectral-flux fusion** (~5–25 ms): works directly on
   arbitrary dry vocal + instrumental backing without any prepared job by fusing
   zero-mean 12-bin pitch-class chroma correlation (with automatic transposition
   guard) and spectral-flux onset correlation across ``±30 s``, followed by
   5 ms local onset refinement within ``±120 ms``.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess
from typing import Callable

import numpy as np
from scipy.signal import correlate, correlation_lags

from vwa.mixdown import mixdown_ffmpeg as _mixdown_ffmpeg

ALIGN_SAMPLE_RATE = 8000
MAX_ALIGN_OFFSET_SECONDS = 30.0
_GUIDE_VOCAL_NAMES = ('lead.wav', 'vocals.wav', 'lead_vocal.wav', 'vocal.wav')
_BACKING_STEM_HINTS = ('instrumental', 'accompaniment', 'no_vocals', 'backing', 'karaoke', 'inst')


@dataclass(frozen=True)
class AlignmentResult:
    offset_seconds: float
    method: str  # 'guide_vocal' | 'harmonic_chroma'
    confidence: float
    chroma_score: float = 0.0
    flux_score: float = 0.0
    semitone_shift: int = 0


def _check_cancel(cancel: Callable[[], bool] | None) -> None:
    if cancel is not None and cancel():
        raise _mixdown_ffmpeg.MixdownCancelled('已取消自动对齐。')


def _decode_mono_8k(path: Path, *, sample_rate: int = ALIGN_SAMPLE_RATE,
                    cancel: Callable[[], bool] | None = None) -> np.ndarray:
    _check_cancel(cancel)
    ffmpeg = _mixdown_ffmpeg._ffmpeg_executable()
    cmd = [
        str(ffmpeg), '-v', 'error', '-nostdin',
        '-i', str(path),
        '-ac', '1', '-ar', str(sample_rate),
        '-f', 'f32le', '-',
    ]
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creationflags,
    )
    chunks: list[bytes] = []
    assert proc.stdout is not None
    try:
        while True:
            _check_cancel(cancel)
            block = proc.stdout.read(262144)
            if not block:
                break
            chunks.append(block)
        _, stderr = proc.communicate(timeout=30)
    except Exception:
        proc.kill()
        proc.wait()
        raise
    if proc.returncode != 0:
        detail = stderr.decode('utf-8', errors='replace').strip()
        raise RuntimeError(f'无法解码对齐音频：{detail or path.name}')
    raw = b''.join(chunks)
    if not raw:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(raw, dtype='<f4').copy()


def _parabolic_peak(scores: np.ndarray, idx: int) -> float:
    if 0 < idx < len(scores) - 1:
        y0, y1, y2 = float(scores[idx - 1]), float(scores[idx]), float(scores[idx + 1])
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-12:
            delta = 0.5 * (y0 - y2) / denom
            if abs(delta) <= 1.0:
                return float(idx) + delta
    return float(idx)


def _overlap_pearson(ref: np.ndarray, sig: np.ndarray, ref_mask: np.ndarray, sig_mask: np.ndarray,
                     max_lag: int, min_overlap: float) -> tuple[np.ndarray, np.ndarray]:
    """Compute overlap-normalized correlation for centered masked signals."""
    lags = correlation_lags(len(ref), len(sig), mode='full')
    num = correlate(ref * ref_mask, sig * sig_mask, mode='full', method='fft')
    ref_sq = correlate((ref ** 2) * ref_mask, sig_mask, mode='full', method='fft')
    sig_sq = correlate(ref_mask, (sig ** 2) * sig_mask, mode='full', method='fft')
    overlap = correlate(ref_mask, sig_mask, mode='full', method='fft')
    valid = (np.abs(lags) <= max_lag) & (overlap >= min_overlap) & (ref_sq > 1e-10) & (sig_sq > 1e-10)
    if not np.any(valid):
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float64)
    denom = np.sqrt(np.maximum(ref_sq[valid] * sig_sq[valid], 1e-20))
    return lags[valid], (num[valid] / denom).astype(np.float64)


def align_vocal_to_guide_arrays(
    guide: np.ndarray,
    vocal: np.ndarray,
    *,
    sample_rate: int = ALIGN_SAMPLE_RATE,
    max_offset_seconds: float = MAX_ALIGN_OFFSET_SECONDS,
    cancel: Callable[[], bool] | None = None,
) -> AlignmentResult | None:
    """Tier 1: Align vocal directly against a same-song guide vocal via 10 ms RMS + flux."""
    _check_cancel(cancel)
    hop = max(1, int(round(sample_rate * 0.01)))  # 10 ms
    nfft = 256
    if len(guide) < nfft + hop * 20 or len(vocal) < nfft + hop * 20:
        return None
    win = np.hanning(nfft).astype(np.float32)

    def _env_and_flux(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        n = (len(x) - nfft) // hop + 1
        s = x.strides[0]
        fr = np.lib.stride_tricks.as_strided(x, shape=(n, nfft), strides=(hop * s, s))
        rms = np.sqrt(np.mean(fr ** 2, axis=1))
        log_rms = np.log1p(25.0 * rms)
        spec = np.log1p(15.0 * np.abs(np.fft.rfft(fr * win, axis=1)))
        flux = np.maximum(0.0, np.diff(spec, axis=0, prepend=spec[:1])).mean(axis=1)
        p95 = float(np.percentile(rms, 95)) if len(rms) else 0.0
        mask = (rms > max(0.002, 0.04 * p95)).astype(np.float32)
        return log_rms.astype(np.float32), flux.astype(np.float32), mask

    g_rms, g_flux, g_mask = _env_and_flux(guide)
    v_rms, v_flux, v_mask = _env_and_flux(vocal)
    _check_cancel(cancel)
    if float(g_mask.sum()) < 120 or float(v_mask.sum()) < 120:
        return None

    g_r0 = g_rms - float((g_rms * g_mask).sum() / (g_mask.sum() + 1e-8))
    v_r0 = v_rms - float((v_rms * v_mask).sum() / (v_mask.sum() + 1e-8))
    g_f0 = g_flux - float((g_flux * g_mask).sum() / (g_mask.sum() + 1e-8))
    v_f0 = v_flux - float((v_flux * v_mask).sum() / (v_mask.sum() + 1e-8))

    max_lag = int(round(max_offset_seconds * sample_rate / hop))
    min_ov = max(120.0, 0.25 * min(float(g_mask.sum()), float(v_mask.sum())))
    lags_r, corr_r = _overlap_pearson(g_r0, v_r0, g_mask, v_mask, max_lag, min_ov)
    if len(lags_r) < 5:
        return None
    lags_f, corr_f = _overlap_pearson(g_f0, v_f0, g_mask, v_mask, max_lag, min_ov)
    if len(lags_f) == len(lags_r) and np.array_equal(lags_f, lags_r):
        scores = 0.65 * corr_r + 0.35 * corr_f
    else:
        scores = corr_r

    hit = int(np.argmax(scores))
    peak = float(scores[hit])
    lag_hit = int(lags_r[hit])
    # Reject boundary-pinned peaks
    if abs(lag_hit) >= max_lag - 10:
        return None
    far = np.abs(lags_r - lag_hit) > int(round(0.5 * sample_rate / hop))
    second = float(np.max(scores[far])) if np.any(far) else 0.0
    std = float(np.std(scores)) + 1e-12
    z = (peak - float(np.mean(scores))) / std
    margin = peak - second
    if peak < 0.35 or (margin < 0.08 and z < 4.0):
        return None

    # Sub-frame parabolic interpolation on scores
    lag_interp = float(lags_r[0]) + _parabolic_peak(scores, hit) if (
        len(lags_r) == int(lags_r[-1] - lags_r[0]) + 1
    ) else float(lag_hit)
    offset_s = float(np.clip(lag_interp * (hop / sample_rate), -max_offset_seconds, max_offset_seconds))
    return AlignmentResult(
        offset_seconds=offset_s,
        method='guide_vocal',
        confidence=float(peak),
        flux_score=float(corr_f[hit]) if len(corr_f) == len(scores) else 0.0,
    )


def _fine_onset_refine(
    backing: np.ndarray,
    vocal: np.ndarray,
    center_seconds: float,
    *,
    sample_rate: int = ALIGN_SAMPLE_RATE,
    window_ms: float = 120.0,
    cancel: Callable[[], bool] | None = None,
) -> float:
    """Refine a coarse chroma lag within +-window_ms using 5 ms spectral-flux correlation."""
    _check_cancel(cancel)
    hop = max(1, int(round(sample_rate * 0.005)))  # 5 ms
    nfft = 512
    if len(backing) < nfft + hop * 40 or len(vocal) < nfft + hop * 40:
        return center_seconds
    win = np.hanning(nfft).astype(np.float32)

    def _flux_5ms(x: np.ndarray) -> np.ndarray:
        n = (len(x) - nfft) // hop + 1
        s = x.strides[0]
        fr = np.lib.stride_tricks.as_strided(x, shape=(n, nfft), strides=(hop * s, s))
        lm = np.log1p(20.0 * np.abs(np.fft.rfft(fr * win, axis=1)))
        fl = np.maximum(0.0, np.diff(lm, axis=0, prepend=lm[:1])).mean(axis=1)
        return (fl - fl.mean()).astype(np.float32)

    fb = _flux_5ms(backing)
    fv = _flux_5ms(vocal)
    _check_cancel(cancel)
    denom = float(np.linalg.norm(fb) * np.linalg.norm(fv))
    if denom <= 1e-10:
        return center_seconds
    cc = correlate(fb, fv, mode='full', method='fft') / denom
    lags_s = correlation_lags(len(fb), len(fv), mode='full') * (hop / sample_rate)
    local = np.abs(lags_s - center_seconds) <= (window_ms / 1000.0)
    if int(np.count_nonzero(local)) < 5:
        return center_seconds
    loc_lags = lags_s[local]
    loc_cc = cc[local]
    hi = int(np.argmax(loc_cc))
    # Never snap onto the edge of the local refinement window
    if hi <= 1 or hi >= len(loc_cc) - 2:
        return center_seconds
    z_loc = (float(loc_cc[hi]) - float(loc_cc.mean())) / (float(loc_cc.std()) + 1e-12)
    if float(loc_cc[hi]) < 0.08 or z_loc < 1.8:
        return center_seconds
    step = hop / sample_rate
    refined = float(loc_lags[0]) + _parabolic_peak(loc_cc, hi) * step
    return refined


def align_vocal_to_backing_arrays(
    backing: np.ndarray,
    vocal: np.ndarray,
    *,
    sample_rate: int = ALIGN_SAMPLE_RATE,
    max_offset_seconds: float = MAX_ALIGN_OFFSET_SECONDS,
    cancel: Callable[[], bool] | None = None,
) -> AlignmentResult | None:
    """Tier 2: Align dry vocal directly against instrumental backing via Chroma + Flux fusion."""
    _check_cancel(cancel)
    hop = max(1, int(round(sample_rate * 0.025)))  # 25 ms (40 Hz)
    nfft = 2048
    if len(backing) < nfft + hop * 20 or len(vocal) < nfft + hop * 20:
        return None
    win = np.hanning(nfft).astype(np.float32)
    freqs = np.fft.rfftfreq(nfft, 1.0 / sample_rate)
    valid_bins = (freqs >= 90.0) & (freqs <= 2000.0)
    pc = np.round(69.0 + 12.0 * np.log2(freqs[valid_bins] / 440.0)).astype(int) % 12
    proj = np.zeros((int(valid_bins.sum()), 12), dtype=np.float32)
    proj[np.arange(int(valid_bins.sum())), pc] = 1.0

    def _extract(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        n = (len(x) - nfft) // hop + 1
        s = x.strides[0]
        fr = np.lib.stride_tricks.as_strided(x, shape=(n, nfft), strides=(hop * s, s))
        spec = np.abs(np.fft.rfft(fr * win, axis=1))
        chroma = (spec[:, valid_bins] ** 2) @ proj
        chroma = chroma / (np.linalg.norm(chroma, axis=1, keepdims=True) + 1e-8)
        log_mag = np.log1p(10.0 * spec)
        flux = np.maximum(0.0, np.diff(log_mag, axis=0, prepend=log_mag[:1])).mean(axis=1)
        rms = np.sqrt(np.mean(fr ** 2, axis=1))
        return chroma.astype(np.float32), flux.astype(np.float32), rms.astype(np.float32)

    cb, fb, _eb = _extract(backing)
    cv, fv, ev = _extract(vocal)
    _check_cancel(cancel)

    p95 = float(np.percentile(ev, 95)) if len(ev) else 0.0
    vm = (ev > max(0.003, 0.06 * p95)).astype(np.float32)
    active_frames = float(vm.sum())
    if active_frames < 80.0:  # < 2.0 s of active singing
        return None

    # Automatic key-shift guard if vocal is transposed relative to backing
    pv = (cv * vm[:, None]).sum(axis=0)
    pv /= (float(np.linalg.norm(pv)) + 1e-8)
    pb = cb.mean(axis=0)
    pb /= (float(np.linalg.norm(pb)) + 1e-8)
    shift_scores = [float(np.dot(np.roll(pv, st), pb)) for st in range(12)]
    best_st = int(np.argmax(shift_scores))
    if best_st != 0 and shift_scores[best_st] > shift_scores[0] + 0.12:
        cv = np.roll(cv, best_st, axis=1)
    else:
        best_st = 0

    cb0 = cb - cb.mean(axis=0, keepdims=True)
    v_mean = (cv * vm[:, None]).sum(axis=0, keepdims=True) / (active_frames + 1e-8)
    cv0 = (cv - v_mean) * vm[:, None]

    nb, nv = len(cb0), len(cv0)
    lags = correlation_lags(nb, nv, mode='full')
    dot = np.zeros(len(lags), dtype=np.float64)
    for c in range(12):
        dot += correlate(cb0[:, c], cv0[:, c], mode='full', method='fft')
    _check_cancel(cancel)
    overlap = correlate(np.ones(nb, dtype=np.float32), vm, mode='full', method='fft')

    fb0 = fb - fb.mean()
    fv0 = (fv - float((fv * vm).sum() / (active_frames + 1e-8))) * vm
    flux_denom = float(np.linalg.norm(fb0) * np.linalg.norm(fv0))
    flux_cc = (correlate(fb0, fv0, mode='full', method='fft') / flux_denom
               if flux_denom > 1e-10 else np.zeros(len(lags), dtype=np.float64))

    max_frames = int(round(max_offset_seconds * sample_rate / hop))
    min_overlap = max(80.0, 0.25 * active_frames)
    valid = (np.abs(lags) <= max_frames) & (overlap >= min_overlap)
    if int(np.count_nonzero(valid)) < 10:
        return None

    v_lags = lags[valid]
    v_chroma = dot[valid] / np.maximum(overlap[valid], 1.0)
    v_flux = flux_cc[valid]

    z_chroma = (v_chroma - float(v_chroma.mean())) / (float(v_chroma.std()) + 1e-12)
    z_flux = (v_flux - float(v_flux.mean())) / (float(v_flux.std()) + 1e-12)
    fused = 0.55 * z_chroma + 0.45 * z_flux

    hit = int(np.argmax(fused))
    lag_hit = int(v_lags[hit])
    # Reject boundary-pinned matches
    if abs(lag_hit) >= max_frames - 4:
        return None
    c_val = float(v_chroma[hit])
    f_val = float(v_flux[hit])
    zc_val = float(z_chroma[hit])
    fused_val = float(fused[hit])
    far = np.abs(v_lags - lag_hit) > int(round(0.5 * sample_rate / hop))
    second_fused = float(np.max(fused[far])) if np.any(far) else 0.0
    margin_fused = fused_val - second_fused

    # Strict confidence gate: real musical matches exceed both chroma floor and z-score
    # (random noise has chroma ~0.002-0.004 vs real music ~0.03-0.20).
    chroma_strong = (c_val >= 0.015 and zc_val >= 2.8)
    fused_strong = (c_val >= 0.012 and f_val >= 0.06 and zc_val >= 2.4 and fused_val >= 2.5 and margin_fused >= 0.25)
    if not (chroma_strong or fused_strong):
        return None

    step = hop / sample_rate
    lag_interp = float(v_lags[0]) + _parabolic_peak(fused, hit) if (
        len(v_lags) == int(v_lags[-1] - v_lags[0]) + 1
    ) else float(lag_hit)
    coarse_s = lag_interp * step
    refined_s = _fine_onset_refine(
        backing, vocal, coarse_s, sample_rate=sample_rate, window_ms=120.0, cancel=cancel,
    )
    offset_s = float(np.clip(refined_s, -max_offset_seconds, max_offset_seconds))
    return AlignmentResult(
        offset_seconds=offset_s,
        method='harmonic_chroma',
        confidence=float(fused_val),
        chroma_score=c_val,
        flux_score=f_val,
        semitone_shift=best_st,
    )


def find_sibling_guide_vocal(backing_path: Path, vocal_path: Path) -> Path | None:
    """Locate a sample-locked separated guide vocal next to the backing track, if any."""
    try:
        backing_resolved = backing_path.expanduser().resolve()
        vocal_resolved = vocal_path.expanduser().resolve()
    except OSError:
        return None
    stem = backing_resolved.stem.casefold()
    if not any(token in stem for token in _BACKING_STEM_HINTS):
        return None
    parent = backing_resolved.parent
    for name in _GUIDE_VOCAL_NAMES:
        candidate = parent / name
        try:
            if candidate.is_file() and candidate.resolve() != vocal_resolved and candidate.resolve() != backing_resolved:
                return candidate
        except OSError:
            continue
    return None


def align_vocal_to_backing(
    backing_path: str | Path,
    vocal_path: str | Path,
    *,
    guide_vocal_path: str | Path | None = None,
    max_offset_seconds: float = MAX_ALIGN_OFFSET_SECONDS,
    cancel: Callable[[], bool] | None = None,
) -> AlignmentResult | None:
    """Full two-tier auto-alignment from audio files on disk."""
    b_path = Path(backing_path)
    v_path = Path(vocal_path)
    if not b_path.is_file() or not v_path.is_file():
        return None

    vocal_audio = _decode_mono_8k(v_path, cancel=cancel)
    if len(vocal_audio) < ALIGN_SAMPLE_RATE * 2:
        return None

    # Tier 1: Try sample-locked sibling guide vocal first (if available and duration-matched to backing)
    guide_path = Path(guide_vocal_path) if guide_vocal_path else find_sibling_guide_vocal(b_path, v_path)
    backing_audio = _decode_mono_8k(b_path, cancel=cancel)
    if len(backing_audio) < ALIGN_SAMPLE_RATE * 2:
        return None

    if guide_path is not None and guide_path.is_file():
        try:
            guide_audio = _decode_mono_8k(guide_path, cancel=cancel)
            dur_diff = abs(len(guide_audio) - len(backing_audio)) / float(ALIGN_SAMPLE_RATE)
            if dur_diff <= 0.5:
                tier1 = align_vocal_to_guide_arrays(
                    guide_audio, vocal_audio,
                    max_offset_seconds=max_offset_seconds, cancel=cancel,
                )
                if tier1 is not None:
                    return tier1
        except _mixdown_ffmpeg.MixdownCancelled:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            import logging
            logging.getLogger(__name__).debug('Guide vocal alignment fallback to Tier 2: %s', exc)

    # Tier 2: Direct vocal-vs-backing harmonic chroma + spectral-flux alignment
    return align_vocal_to_backing_arrays(
        backing_audio, vocal_audio,
        max_offset_seconds=max_offset_seconds, cancel=cancel,
    )
