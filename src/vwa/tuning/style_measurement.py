"""Timing and periodic pitch measurements for reference performances."""
from dataclasses import dataclass
import math

import numpy as np


ALIGNMENT_RADIUS = .42


@dataclass(frozen=True)
class ReferenceTiming:
    offset: float
    method: str = 'fixed'
    anchors: tuple = ()

    def audio_time(self, seconds):
        if self.method == 'local_f0':
            times, corrections, *_ = zip(*self.anchors)
            return seconds - self.offset + np.interp(seconds, times, corrections)
        return seconds - self.offset

    def report(self):
        return {'method': self.method, 'audio_zero_project_seconds': self.offset,
                'anchors': [{'score_seconds': time, 'audio_seconds': time - self.offset + lag,
                             'score': round(score, 3), 'margin': round(margin, 3)}
                            for time, lag, score, margin in self.anchors]}


def _pitch_anchor(notes, grid, pitch, offset):
    if len({note.key for note in notes}) < 3:
        return None
    lags = np.linspace(-ALIGNMENT_RADIUS, ALIGNMENT_RADIUS, 85)
    targets = np.array([note.start + note.duration * np.linspace(.22, .78, 7) for note in notes])
    keys = np.array([note.key for note in notes])[:, None]
    observed = np.interp(targets[None, :, :] - offset + lags[:, None, None], grid, pitch,
                         left=np.nan, right=np.nan)
    errors = np.abs(observed - keys)
    scores = np.nan_to_num(np.maximum(0., 1. - errors / 2.2)).mean(axis=(1, 2))
    best = int(np.argmax(scores))
    margin = scores[best] - np.max(scores[np.abs(lags - lags[best]) >= .12])
    if scores[best] < .54 or margin < .045 or abs(lags[best]) >= .41:
        return None
    return (float(np.median(targets)), float(lags[best]), float(scores[best]), float(margin)), float(scores[42])


def align_reference_pitch(notes, grid, pitch, offset, cancel):
    """Conservative registration relative to the coarse RMS offset, on the original audio clock."""
    if len(pitch) < 3 or not np.isfinite(pitch).any():
        return ReferenceTiming(offset, 'global_rms')
    anchors = []
    for first in range(0, len(notes), 5):
        cancel()
        candidate = _pitch_anchor(notes[first:first + 5], grid, pitch, offset)
        if candidate:
            anchors.append(candidate[0])
    if len(anchors) >= 2:
        times, lags, *_ = np.asarray(anchors).T
        steps = np.diff(times)
        audio_steps = steps + np.diff(lags)
        if (np.ptp(lags) >= .055 and np.all(steps >= .45)
                and np.all((audio_steps >= .80 * steps) & (audio_steps <= 1.22 * steps))):
            return ReferenceTiming(offset, 'local_f0', tuple(anchors))
    cancel()
    whole = _pitch_anchor(notes, grid, pitch, offset)
    if whole:
        (time, lag, score, margin), base_score = whole
        if abs(lag) >= .03 and score - base_score >= .045:
            return ReferenceTiming(offset - lag, 'global_f0', ((time, 0., score, margin),))
    return ReferenceTiming(offset, 'global_rms')


@dataclass(frozen=True)
class VibratoMeasurement:
    depth: float
    rate: float
    onset: float
    end: float


def _sustained_cycles(times, signal, start, rate, phase, depth):
    angle = 2 * np.pi * rate * (times - start) + phase
    half_cycle = np.floor(angle / np.pi).astype(int)
    # Only look near each alternating peak. A single outlier cannot supply a lobe.
    peaks = (times >= start + .025) & (abs(np.sin(angle)) >= .70)
    keys = []
    ends = []
    for key in np.unique(half_cycle[peaks]):
        local = peaks & (half_cycle == key)
        signed = signal[local] * np.sign(np.sin(angle[local]))
        if len(signed) >= 2 and np.median(signed) >= max(2.4, depth * .22):
            keys.append(key)
            ends.append(float(times[local][-1]))
    if len(keys) < 6:
        return None
    groups = np.split(np.arange(len(keys)), np.flatnonzero(np.diff(keys) != 1) + 1)
    longest = max(groups, key=len)
    if len(longest) < 6:
        return None
    first = int(longest[0])
    last = int(longest[-1])
    first_peak = start + ((keys[first] + .5) * np.pi - phase) / (2 * np.pi * rate)
    return max(start, first_peak - .25 / rate), ends[last] + .10 / rate


def measure_vibrato(times, cents, duration):
    """Fit periodic pitch on its own clock, then require a sustained sequence of observed lobes."""
    valid = np.isfinite(cents) & (times >= .025) & (times <= duration - .025)
    if np.count_nonzero(valid) < 32:
        return None
    x, y = times[valid], cents[valid]
    reference = x / duration - .5
    q, _ = np.linalg.qr(np.column_stack((np.ones(len(x)), reference, reference**2, reference**3)))
    residual = y - q @ (q.T @ y)
    total = float(residual @ residual)
    if total <= 1e-8:
        return None
    frequency_step = .1
    starts, rates = (axis.ravel() for axis in np.meshgrid(np.arange(0., duration, .02),
                                                        np.arange(3.5, 9.01, frequency_step)))
    support = (x[-1] - starts) * rates >= 2.75
    starts, rates = starts[support], rates[support]
    if not len(starts):
        return None
    time_since = x[None, :] - starts[:, None]
    fade = np.clip(time_since / .10, 0, 1)
    angle = 2 * np.pi * rates[:, None] * time_since
    sin, cos = fade * np.sin(angle), fade * np.cos(angle)
    for waveform in (sin, cos):
        coefficients = np.einsum('ij,jk->ik', waveform, q)
        waveform -= np.einsum('ik,jk->ij', coefficients, q)
    ss, cc = np.einsum('ij,ij->i', sin, sin), np.einsum('ij,ij->i', cos, cos)
    sc = np.einsum('ij,ij->i', sin, cos)
    sr, cr = np.einsum('ij,j->i', sin, residual), np.einsum('ij,j->i', cos, residual)
    determinant = np.maximum(ss * cc - sc**2, 1e-8)
    a, b = (cc * sr - sc * cr) / determinant, (ss * cr - sc * sr) / determinant
    depths = np.hypot(a, b)
    quality = np.where((depths >= 5.) & (depths <= 80.), (a * sr + b * cr) / total, -np.inf)
    for index in np.argsort(quality)[-8:][::-1]:
        if quality[index] < .53:
            break
        start, rate, depth = starts[index], rates[index], depths[index]
        phase = math.atan2(b[index], a[index])
        periodic = fade[index] * (a[index] * np.sin(angle[index]) + b[index] * np.cos(angle[index]))
        drift = q @ (q.T @ (y - periodic))
        if span := _sustained_cycles(x, y - drift, start, rate, phase, depth):
            return VibratoMeasurement(float(depth), float(rate), float(span[0]), min(float(span[1]), duration))
    return None
