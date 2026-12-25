"""Estimate a constant tempo grid from transient periodicity."""
from pathlib import Path
import math


def estimate_tempo(audio_path, cancel=lambda: None, *, min_bpm=60., max_bpm=190.):
    import numpy as np
    import soundfile as sf
    from scipy.signal import fftconvolve, find_peaks, resample_poly, stft

    if not 0 < min_bpm < max_bpm:
        raise ValueError('Invalid tempo range')
    source = str(Path(audio_path))
    fallback = {'status': 'fallback', 'tempo_source': 'fallback_default', 'effective_bpm': 120.,
                'estimated_bpm': None, 'confidence': 0., 'snapped_integer': False,
                'reason': 'low_confidence_or_free_tempo', 'audio_source': source}
    blocks = []
    with sf.SoundFile(source) as stream:
        rate = stream.samplerate
        if stream.frames < 4 * rate:
            return fallback
        divisor = math.gcd(rate, 11025)
        # Chunk lengths aligned to the resampling denominator prevent drift.
        chunk = max(rate, (rate * 10 // (rate // divisor)) * (rate // divisor))
        for block in stream.blocks(blocksize=chunk, dtype='float32', always_2d=True):
            cancel()
            mono = block.mean(axis=1)
            if not np.isfinite(mono).all():
                raise ValueError('Non-finite audio samples')
            blocks.append(resample_poly(mono, 11025 // divisor, rate // divisor))
    audio = np.concatenate(blocks)
    if np.max(np.abs(audio), initial=0.) < 1e-4:
        return fallback
    _, _, spectrum = stft(audio, fs=11025, nperseg=1024, noverlap=768, boundary=None)
    magnitude = np.abs(spectrum)
    freqs = np.fft.rfftfreq(1024, 1 / 11025)
    envelopes = []
    for lo, hi in ((40, 200), (200, 4000)):
        band = magnitude[(freqs >= lo) & (freqs < hi)]
        flux = np.maximum(0., np.diff(band, axis=1)).sum(axis=0)
        scale = np.percentile(flux, 95)
        envelopes.append(flux / max(float(scale), 1e-12))
    onset = sum(envelopes)
    onset = np.maximum(0., onset - np.median(onset))
    if not np.any(onset):
        return fallback
    corr = fftconvolve(onset, onset[::-1], mode='full')[len(onset)-1:]
    corr /= max(float(corr[0]), 1e-12)
    fps = 11025 / 256
    low = max(1, math.floor(60 * fps / max_bpm))
    high = min(len(corr) - 2, math.ceil(60 * fps / min_bpm))
    if high <= low:
        return fallback
    lags = np.arange(low, high + 1)
    bpms = 60 * fps / lags
    # Allow for accumulated frame rounding at longer multiples.
    def harmonic(multiple):
        centers = np.rint(lags * multiple).astype(int)
        radius = int(multiple / 2)
        return np.maximum.reduce([np.take(corr, centers + delta, mode='clip')
                                  for delta in range(-radius, radius + 1)])

    prior = np.exp(-.5 * np.log(bpms / 120.) ** 2)
    scores = (corr[lags] + .55 * harmonic(2) + .35 * harmonic(4)
              + .12 * harmonic(.5)) * (.8 + .2 * prior)
    index = int(np.argmax(scores))
    lag = int(lags[index])
    confidence = float(np.clip(corr[lag], 0., 1.))
    if confidence < .35:
        fallback['confidence'] = confidence
        return fallback
    left, center, right = corr[lag-1:lag+2]
    denominator = left - 2 * center + right
    offset = float(np.clip(.5 * (left - right) / denominator, -.5, .5)) if denominator else 0.
    raw = 60 * fps / (lag + offset)
    peaks, _ = find_peaks(onset, height=max(float(np.percentile(onset, 90)), float(onset.max()) * .15),
                          distance=max(1, round(low * .6)))
    if len(peaks) >= 5:
        positions = peaks.astype(float)
        for i, peak in enumerate(peaks):
            if 0 < peak < len(onset) - 1:
                a, b, c = onset[peak-1:peak+2]
                curvature = a - 2 * b + c
                if curvature:
                    positions[i] += np.clip(.5 * (a - c) / curvature, -.5, .5)
        initial_period = 60 * fps / raw
        intervals = np.diff(positions)
        # A regular click train can score higher at double lag due to frame rounding.
        half = intervals[np.abs(intervals - initial_period / 2) < .05 * initial_period]
        if len(half) >= .9 * len(intervals) and min_bpm <= raw * 2 <= max_bpm:
            initial_period /= 2
            raw *= 2
        near = intervals[(intervals > .8 * initial_period) & (intervals < 1.2 * initial_period)]
        if len(near) >= max(4, len(intervals) // 2):
            initial_period = float(np.median(near))
        beats = np.r_[0., np.cumsum(np.maximum(1., np.rint(intervals / initial_period)))]
        if len(np.unique(beats)) >= 4:
            period, intercept = np.polyfit(beats, positions, 1)
            residual = positions - (period * beats + intercept)
            keep = np.abs(residual) < .16 * period
            if np.count_nonzero(keep) >= 4:
                period = np.polyfit(beats[keep], positions[keep], 1)[0]
                if period > 0:
                    refined = 60 * fps / period
                    if abs(refined / raw - 1.) < .02:
                        raw = refined
    snapped = abs(raw - round(raw)) <= .35
    bpm = float(round(raw)) if snapped else round(raw, 1)
    return {'status': 'estimated', 'tempo_source': 'auto_estimated', 'effective_bpm': bpm,
            'estimated_bpm': bpm, 'raw_bpm': round(raw, 3), 'confidence': confidence,
            'snapped_integer': snapped, 'reason': None, 'audio_source': source}
