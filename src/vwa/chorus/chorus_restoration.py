"""Offline source-domain repair. Uncertain damage is left for take selection."""
import numpy as np


def _runs(mask):
    return np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)


def plateaus(x):
    """Find repeated flat tops even after the ADC output has been attenuated."""
    hi = np.abs(x)
    equal = (np.abs(np.diff(x)) <= 1.3e-6) & (hi[:-1] > max(.001, .46 * hi.max(initial=0.)))
    mask = np.zeros(len(x), bool)
    for a, b in _runs(equal):
        if b - a < 2 or not a or b + 1 >= len(x):
            continue
        if hi[a - 1] < hi[a] and hi[b + 1] < hi[b] and np.ptp(x[a:b + 1]) < 4e-6:
            mask[a:b + 1] = True
    return mask


def _predict(x, mask, rate, clipped):
    """Predict missing samples from both shoulders using local autocovariance."""
    from scipy.linalg import solve, toeplitz
    from scipy.signal import welch
    from scipy.ndimage import gaussian_filter1d
    y = x.astype(float)
    order = max(12, round(.00068 * rate))
    for a, b in _runs(mask):
        size = b - a
        if size > round(.001 * rate) + 2 or a < order or b + order > len(x):
            continue
        start, end = max(0, a - round(.035 * rate)), min(len(x), b + round(.035 * rate))
        data = x[start:end].astype(float)
        n = min(len(data), max(64, round(.016 * rate)))
        if n < 2 * (size + 2 * order):
            continue
        _, psd = welch(data, rate, nperseg=n, nfft=2 * n)
        cov = np.fft.irfft(gaussian_filter1d(psd, 2.))[:2 * order + size]
        matrix = toeplitz(cov / max(1.e-14, cov[0]))
        sides = np.r_[:order, order + size:2 * order + size]
        context = np.r_[y[a - order:a], y[b:b + order]]
        coef = solve(matrix[np.ix_(sides, sides)] + np.eye(len(sides)) * 3.e-7,
                     context, assume_a='pos')
        estimate = matrix[order:order + size, sides] @ coef
        if clipped:
            peak = abs(x[a])
            sign = np.sign(x[a])
            estimate = sign * np.clip(sign * estimate, peak, 1.5 * peak)
        y[a:b] = estimate
    return y


def repair(audio, rate, edits, origin, check):
    from scipy.signal import butter, sosfiltfilt
    for e in edits:
        check()
        a = max(0, round(e.start * rate) - origin)
        b = min(len(audio), round(e.end * rate) - origin)
        if a >= b or not e.value:
            continue
        lo, hi = max(0, a - round(.05 * rate)), min(len(audio), b + round(.05 * rate))
        band = slice(a - lo, b - lo)
        for channel in range(audio.shape[1]):
            x = audio[lo:hi, channel].astype(float)
            if e.basis == 'depop':
                if len(x) < 32:
                    continue
                low = sosfiltfilt(butter(4, 120, 'low', fs=rate, output='sos'), x)
                edge = np.minimum(np.arange(b - a), np.arange(b - a)[::-1])
                env = np.sin(np.pi / 2 * np.clip(edge / (.022 * rate), 0., 1.)) ** 2
                delta = -low[band] * env
            else:
                if e.basis == 'declick':
                    mask = np.zeros(len(x), bool)
                    max_click = max(3, round(.001 * rate))
                    if (e.end - e.start) <= .001 + 1e-6 and (b - a) <= max_click + 2:
                        mask[band] = True
                    else:
                        # Wave U2 (CM-7): auto-locate impulse click peak(s) inside wider selection windows.
                        from scipy.signal import find_peaks
                        from scipy.ndimage import uniform_filter1d

                        seg = x[band]
                        if len(seg) >= 5:
                            d = np.abs(np.diff(seg, 2))
                            local_rms = np.sqrt(np.maximum(0., uniform_filter1d(d * d, max(5, round(rate * .012)))))
                            ratio = d / (1e-4 + local_rms)
                            peaks = find_peaks(ratio, height=7.0, distance=max(4, round(.004 * rate)))[0]
                            peaks = [int(j) for j in peaks if d[j] > 5e-4]
                            if not peaks and len(ratio):
                                best = int(np.argmax(ratio))
                                if ratio[best] >= 3.5 and d[best] > 5e-4:
                                    peaks = [best]
                            half_win = max(2, min(max_click // 2, 4))
                            base_off = a - lo
                            for j in peaks:
                                c_lo = max(base_off, base_off + j + 1 - half_win)
                                c_hi = min(b - lo, c_lo + min(max_click, 2 * half_win + 1))
                                if c_hi > c_lo:
                                    mask[c_lo:c_hi] = True
                else:
                    mask = plateaus(x)
                    for l, r in _runs(mask):
                        if l < a - lo or r > b - lo:
                            mask[l:r] = False
                delta = (_predict(x, mask, rate, e.basis == 'declip') - x)[band]
            audio[a:b, channel] += e.value * delta


def scan_damage(audio, rate, offset, limit):
    """Flag possible impulses and low-frequency blasts, never auto-apply them."""
    from scipy.signal import butter, sosfiltfilt, find_peaks
    from scipy.ndimage import uniform_filter1d, median_filter
    if len(audio) < 40:
        return []
    x = audio[:, np.argmax(np.mean(audio ** 2, axis=0))].astype(float)
    events = []
    def add(kind, a, b, score):
        events.append(dict(kind=kind, start=round(offset + a / rate, 7),
                           end=round(offset + b / rate, 7), score=round(float(score), 3)))
    flat = plateaus(x)
    ix = np.flatnonzero(flat)
    for run in np.split(ix, np.where(np.diff(ix) > rate * .035)[0] + 1):
        if len(run):
            add('declip', max(0, int(run[0]) - 1), min(len(x), int(run[-1]) + 2), len(run))
    d = abs(np.diff(x, 2))
    ratio = d / (1e-4 + np.sqrt(np.maximum(0., uniform_filter1d(d * d, round(rate * .012)))))
    for j in find_peaks(ratio, height=9., distance=round(.01 * rate))[0]:
        if d[j] > .001:
            add('declick', max(0, int(j) - 1), min(len(x), int(j) + 4), ratio[j])
    hop = round(.01 * rate)
    def energy(v):
        return np.mean(v[:len(v) // hop * hop].reshape(-1, hop) ** 2, axis=1)
    if len(x) >= hop * 8:
        low = energy(sosfiltfilt(butter(4, 86, 'low', fs=rate, output='sos'), x))
        ratio = low / (median_filter(low, 51) + 1e-6)
        for j in find_peaks(ratio, height=9., distance=13)[0]:
            if low[j] > .30 * energy(x[j * hop:(j + 1) * hop])[0]:
                add('depop', max(0, int(j - 5) * hop), min(len(x), int(j + 9) * hop), ratio[j])
    return sorted(events, key=lambda row: -row['score'])[:limit]
