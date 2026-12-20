"""Phase-continuous, pitch-synchronous small corrections for isolated singing."""
import numpy as np


def suitable(shift):
    """Tolerate short overshoots on scoops, route sustained large changes to formant-preserving DSP."""
    mag = np.abs(shift)
    return (np.max(mag, initial=0.) <= 2.5 and
            np.count_nonzero(mag > 2.0) <= .04 * np.count_nonzero(mag > 1.e-7))


def _trace(peaks, strengths):
    # Minimise octave jumps across voiced frames. A weak valley relaxes
    # transition cost so a new syllable can start in a different register.
    path = np.zeros_like(peaks, dtype=np.int16)
    score = strengths[0].copy()
    pitch = np.log2(peaks)
    confidence = np.clip((np.max(strengths, axis=1) - .28) / .48, 0., 1.)
    for t in range(1, len(peaks)):
        distance = abs(pitch[t - 1, :, None] - pitch[t, None, :])
        scale = min(confidence[t - 1], confidence[t])
        transition = score[:, None] - np.minimum(.65, 2.8 * distance) * scale
        path[t] = transition.argmax(axis=0)
        score = transition.max(axis=0) + strengths[t]
    selected = np.zeros(len(path), dtype=int)
    selected[-1] = np.argmax(score)
    for t in range(len(path) - 1, 0, -1):
        selected[t - 1] = path[t, selected[t]]
    return selected


def _periods(audio, rate, check, f0):
    """Window-corrected ACF peaks. Work at a common bandwidth across sample rates."""
    from scipy import fft, ndimage, signal
    if rate > 24000:
        import soxr
        x = soxr.resample(audio.astype(np.float64), rate, 22050)
        sr = 22050
    else:
        x, sr = audio.astype(np.float64), rate
    x = signal.sosfiltfilt(signal.butter(2, (66, min(sr * .42, 4500)), fs=sr,
                                        btype='bandpass', output='sos'), x)
    hop = max(1, round(sr * .0025))
    centers = np.arange(0, len(x), hop)
    pos = centers * (rate / sr)
    half = round(.018 * sr)
    win = np.hanning(2 * half)
    padded = np.pad(x, half)
    width = fft.next_fast_len(4 * half)
    lo, hi = max(3, int(sr / 1150)), int(sr / 60)
    lags = np.arange(lo, hi + 1)
    base = fft.irfft(abs(fft.rfft(win, width)) ** 2, width)[:hi + 2]
    candidates, strengths, certainty = np.zeros((3, len(pos), 6))
    if f0 is not None:
        prior = np.asarray(f0, dtype=np.float64)
        if prior.shape != audio.shape:
            raise ValueError('基频与音频长度不一致。')
        prior = np.nan_to_num(prior[np.minimum(pos.astype(int), len(audio) - 1)], posinf=0., neginf=0.)
    for start in range(0, len(pos), 256):
        check()
        part = slice(start, start + 256)
        frames = padded[centers[part, None] + np.arange(2 * half)] * win
        ac = fft.irfft(abs(fft.rfft(frames, width)) ** 2, width)[:, :hi + 2] / base
        power = ac[:, :1].copy()
        ac /= np.maximum(power, 1e-13)
        mid = ac[:, lags]
        peaks = (mid >= ac[:, lags - 1]) & (mid > ac[:, lags + 1])
        score = np.where(peaks, mid - .105 * lags / hi, -2.)
        if f0 is not None:
            hz = prior[part, None]
            guided = np.where(peaks, mid - .23 * ((lags * hz / sr - 1.) / .10) ** 2, -2.)
            score = np.where((hz >= 60) & (hz <= 1150), guided, score)
        top = np.argpartition(score, -6, axis=1)[:, -6:]
        rows = np.arange(len(top))[:, None]
        j = lags[top]
        strengths[part] = score[rows, top] - .04 * np.log2(j / lo)
        a, b, c = (ac[rows, j + k] for k in (-1, 0, 1))
        lag = j + np.clip(.5 * (c - a) / np.maximum(1e-8, 2 * b - a - c), -.58, .58)
        candidates[part] = lag * rate / sr
        q = np.clip((b - .36) / .43, 0., 1.) * np.clip((power - 1.e-10) / 3.e-8, 0., 1.)
        if f0 is not None:
            q *= np.isfinite(hz) & (hz > 0)
        certainty[part] = q
    idx = _trace(candidates, strengths)
    periods = candidates[np.arange(len(pos)), idx]
    quality = certainty[np.arange(len(pos)), idx]
    # Reject octave flips rather than averaging two incompatible periods.
    median = ndimage.median_filter(periods, 5, mode='nearest')
    quality *= np.abs(periods / median - 1) < .13
    stable = quality > .12
    if not stable.any():
        return pos, periods, quality * 0.
    periods = np.interp(pos, pos[stable], periods[stable])
    jumps = np.abs(np.diff(np.log2(periods), prepend=np.log2(periods[0]))) > .28
    quality[ndimage.maximum_filter1d(jumps, 5)] = 0.
    return pos, ndimage.gaussian_filter1d(periods, .92), ndimage.gaussian_filter1d(quality, 1.15)


def render_cycles(clip, rate, shift, check, f0_hz=None):
    """Shared source clock and complementary windows for all channels, channels first."""
    from scipy.interpolate import CubicSpline
    shift = np.asarray(shift, dtype=np.float64)
    if not np.isfinite(shift).all() or np.max(np.abs(shift), initial=0.) > 72:
        raise ValueError('修音曲线包含无效音高。')
    if len(shift) < .026 * rate or not np.any(abs(shift) > 1.e-7):
        return clip
    ref = clip[np.argmax(np.mean(clip ** 2, axis=1))]
    pos, period, quality = _periods(ref, rate, check, f0_hz)
    if not np.any(quality > .12):
        return clip
    result = clip.copy()
    # Fill only very brief internal gaps, never expand the control interval.
    active = abs(shift) > 1.e-7
    active &= np.interp(np.arange(len(shift)), pos, quality) > .015
    gaps = np.flatnonzero(np.diff(np.r_[True, active, True])).reshape(-1, 2)
    for a, b in gaps:
        if a and b < len(active) and b - a < .012 * rate:
            active[a:b] = True
    for a, b in np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2):
        check()
        if b - a < .012 * rate:
            continue
        left, right = max(0, a - round(.021 * rate)), min(clip.shape[1], b + round(.021 * rate))
        idx = np.arange(left, right)
        phi = np.cumsum(1. / np.interp(idx, pos, period))
        t = np.arange(a, b)
        voice = np.interp(t, pos, quality)
        edge = np.minimum(t - a, b - 1 - t)
        weight = (np.sin(np.pi / 2 * np.clip(edge / (.009 * rate), 0., 1.)) ** 2
                  * np.sin(np.pi / 2 * np.clip((voice - .05) / .78, 0., 1.)) ** 2)
        drift = np.cumsum(np.expm1(shift[a:b] * (np.log(2.) / 12.)) * np.minimum(1., voice * 2)
                          / np.interp(t, pos, period))
        # Return to the nearest dry phase on the release only when the phase
        # rewind stays pitch-inaudible (<= 0.18 st peak perturbation); short or
        # low-frequency notes rely on the smooth 9 ms release fade instead.
        rel_samples = min(.055 * rate, (b - a) * .42)
        release = np.clip(1. - (b - 1 - t) / max(1., rel_samples), 0., 1.)
        ease = release ** 2 * (3. - 2. * release)
        correction = drift[-1] - np.rint(drift[-1])
        if voice[-1] >= .35 and rel_samples > 0:
            tail_period = float(np.mean(np.interp(t[t >= b - rel_samples], pos, period)))
            f_tail = rate / max(1., tail_period)
            max_corr = (2. ** (.18 / 12.) - 1.) * f_tail * (rel_samples / rate) / 1.5
            if abs(correction) <= max_corr:
                drift -= correction * ease
            elif max_corr > 0.:
                drift -= np.sign(correction) * max_corr * ease
        fraction = drift % 1.
        phase = phi[a - left:b - left] + fraction
        ahead, behind = (np.interp(phase - d, phi, idx) for d in (0., 1.))
        fade = .5 - .5 * np.cos(np.pi * fraction)
        for ch in range(len(clip)):
            curve = CubicSpline(idx, clip[ch, left:right])
            wet = curve(ahead) * (1. - fade) + curve(behind) * fade
            raw = clip[ch, a:b]
            result[ch, a:b] = raw + weight * (wet - raw)
    return result
