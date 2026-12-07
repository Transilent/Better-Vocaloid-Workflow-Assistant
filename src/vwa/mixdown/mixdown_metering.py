"""Pure loudness metering and pre-limiter overload tracker (no realtime graph dependency)."""
from __future__ import annotations

import math
from pathlib import Path
import re

INTEGRATION_SECONDS = 0.4
OVERLOAD_MARKER_LIMIT = 16


def _summary_number(summary, expression):
    match = re.search(expression, summary, re.MULTILINE)
    if not match:
        raise ValueError("FFmpeg 未返回完整的响度分析结果。")
    value = float(match.group(1))
    return value if math.isfinite(value) else None


def measure_file(path, ffmpeg, log_path, sample_rate, frames, cancel=None, *, true_peak=True):
    """Measure a fixed, post-limiter WAV using the bundled FFmpeg ebur128 filter."""
    from vwa.mixdown.mixdown_ffmpeg import _run_ffmpeg

    peaks = ":peak=true" if true_peak else ""
    _, report = _run_ffmpeg(
        [
            str(ffmpeg),
            "-nostdin",
            "-hide_banner",
            "-nostats",
            "-loglevel",
            "info",
            "-i",
            str(path),
            "-af",
            f"ebur128=framelog=verbose{peaks}",
            "-f",
            "null",
            "-",
        ],
        Path(log_path),
        cancel,
        "无法测量混音响度或真峰值。",
        timeout=max(20.0, frames / sample_rate),
    )
    summary = report.rsplit("Summary:", 1)[-1]
    integrated = _summary_number(summary, r"^\s*I:\s+([^\s]+)\s+LUFS")
    peak = _summary_number(summary, r"True peak:\s*\n\s*Peak:\s+([^\s]+)\s+dBFS") if true_peak else None
    status = "measured"
    if frames < math.ceil(sample_rate * INTEGRATION_SECONDS):
        status = "too_short"
    elif integrated is None or integrated <= -70.0:
        status = "below_gate"
    return {
        "status": status,
        "method": "ffmpeg_ebur128",
        "integrated_lufs": integrated if status == "measured" else None,
        "true_peak_dbtp": peak,
    }


class PreLimiterOverloads:
    """Summarize full-scale crossings in a bounded number of time markers."""

    def __init__(self, sample_rate):
        self._rate = sample_rate
        self._frames = 0
        self._markers = []
        self._last_second = -1

    def observe(self, block, peak, start_frame, numpy):
        if peak <= 1.0:
            return
        frames = numpy.flatnonzero(numpy.any(numpy.abs(block) > 1.0, axis=1))
        self._frames += len(frames)
        if len(self._markers) == OVERLOAD_MARKER_LIMIT:
            return
        for second in range(
            start_frame // self._rate,
            (start_frame + len(block) - 1) // self._rate + 1,
        ):
            if second <= self._last_second:
                continue
            index = frames.searchsorted(second * self._rate - start_frame)
            if index == len(frames):
                break
            frame = start_frame + int(frames[index])
            if frame // self._rate != second:
                continue
            self._markers.append(round(frame * 1000 / self._rate))
            self._last_second = second
            if len(self._markers) == OVERLOAD_MARKER_LIMIT:
                break

    def report(self):
        return {
            "pre_limiter_overload_frames": self._frames,
            "pre_limiter_overload_ms": list(self._markers),
        }


def k_weighting_sos(rate):
    """Return ITU-R BS.1770-4 shelf + RLB high-pass SOS coefficients at ``rate``."""
    k = math.tan(math.pi * 1681.974450955533 / rate)
    q = .7071752369554196
    hi = 10. ** (3.999843853973347 / 20.)
    band = hi ** .4996667741545416
    a = 1. + k / q + k * k
    shelf = [
        (hi + band * k / q + k * k) / a,
        2. * (k * k - hi) / a,
        (hi - band * k / q + k * k) / a,
        1.,
        2. * (k * k - 1.) / a,
        (1. - k / q + k * k) / a,
    ]
    k = math.tan(math.pi * 38.13547087602444 / rate)
    q = .5003270373238773
    a = 1. + k / q + k * k
    highpass = [1., -2., 1., 1., 2. * (k * k - 1.) / a, (1. - k / q + k * k) / a]
    return [shelf, highpass]


class StreamingMeter:
    """BS.1770-4 K-weighting, 400 ms gating, and optional 4x true-peak estimation."""

    def __init__(self, sample_rate, *, channels=2, measure_peak=True):
        import numpy as np
        from collections import deque

        self.np = np
        self._channels = max(1, int(channels))
        self._measure_peak = bool(measure_peak)
        self._hop = max(1, round(sample_rate * .1))
        self._power_history = deque(maxlen=4)
        self._windows = []
        self._frames = 0
        self._power = 0.
        self._peak = 0.
        self._peak_frame = None
        self._rate = sample_rate
        if self._measure_peak:
            from scipy.signal import firwin
            self._fir = firwin(49, .25, window=('kaiser', 8.0)) * 4
            self._peak_state = np.zeros((len(self._fir) - 1, self._channels))
        else:
            self._fir = None
            self._peak_state = None
        self._k_sos = self._k_weighting(sample_rate, np)
        self._k_state = np.zeros((len(self._k_sos), 2, self._channels))

    @staticmethod
    def _k_weighting(rate, np):
        return np.asarray(k_weighting_sos(rate), dtype=np.float64)

    def observe(self, block, start_frame=0):
        from scipy.signal import sosfilt

        np = self.np
        data = np.asarray(block, dtype=np.float64)
        if data.ndim == 1:
            data = data[:, None]
        if not len(data):
            return
        filtered, self._k_state = sosfilt(self._k_sos, data, axis=0, zi=self._k_state)
        powers = np.sum(filtered * filtered, axis=1)
        start = 0
        while start < len(data):
            count = min(self._hop - self._frames, len(data) - start)
            self._power += float(np.sum(powers[start:start + count]))
            self._frames += count
            start += count
            if self._frames == self._hop:
                self._power_history.append(self._power / self._hop)
                if len(self._power_history) == 4:
                    self._windows.append(sum(self._power_history) / 4.)
                self._frames = 0
                self._power = 0.
        if not self._measure_peak:
            return
        from scipy.signal import lfilter

        upsampled = np.zeros((len(data) * 4, data.shape[1]))
        upsampled[::4] = data
        interpolated, self._peak_state = lfilter(self._fir, [1.], upsampled, axis=0, zi=self._peak_state)
        for values, oversampling, delay in ((data, 1, 0), (interpolated, 4, (len(self._fir) - 1) / 8)):
            magnitudes = np.abs(values)
            index, channel = np.unravel_index(np.argmax(magnitudes), magnitudes.shape)
            peak = float(magnitudes[index, channel])
            if peak > self._peak:
                self._peak = peak
                self._peak_frame = max(0., start_frame + index / oversampling - delay)

    def report(self):
        np = self.np
        energies = np.asarray(self._windows)
        first = energies[energies >= 10. ** ((-70. + .691) / 10.)]
        final = first[first >= .1 * first.mean()] if len(first) else first
        return {'status': 'measured' if len(final) else 'below_gate' if len(energies) else 'too_short',
                'method': 'bs1770_4',
                'integrated_lufs': float(-.691 + 10. * np.log10(final.mean())) if len(final) else None,
                'true_peak_dbtp': 20. * math.log10(self._peak) if self._measure_peak and self._peak > 0. else None,
                'true_peak_time_ms': (
                    self._peak_frame * 1000. / self._rate
                    if self._measure_peak and self._peak_frame is not None else None
                )}
