"""Block DSP nodes and the frequency response shown by the four-band EQ."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import copy
import math
from typing import Any, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

from vwa.mixdown.mixdown_ffmpeg import MixdownError

from vwa.mixdown.mixdown_contract import (
    DEFAULT_SAMPLE_RATE,
    EQ_BAND_TYPES,
    EQ_HIGHPASS_Q,
    EQ_MAX_FREQUENCY_HZ,
    EQ_MAX_GAIN_DB,
    EQ_MAX_Q,
    EQ_MIN_FREQUENCY_HZ,
    EQ_MIN_GAIN_DB,
    EQ_MIN_Q,
    MAX_EQ_BANDS,
    eq_frequency_limit_hz,
    finite_number as _contract_finite_number,
    project_eq_band,
    valid_sample_rate as _contract_valid_sample_rate,
)


MIN_FREQUENCY_HZ = EQ_MIN_FREQUENCY_HZ
MAX_FREQUENCY_HZ = EQ_MAX_FREQUENCY_HZ
MIN_GAIN_DB = EQ_MIN_GAIN_DB
MAX_GAIN_DB = EQ_MAX_GAIN_DB
MIN_Q = EQ_MIN_Q
MAX_Q = EQ_MAX_Q
RESPONSE_POINTS = 240
MAX_BANDS = MAX_EQ_BANDS
GAIN_LOCKED_TYPES = frozenset(('highpass',))
Q_LOCKED_TYPES = frozenset(('highpass',))
HIGHPASS_FIXED_Q = EQ_HIGHPASS_Q
BAND_TYPES = EQ_BAND_TYPES

FREQUENCY_GRID = (10, 20, 50, 100, 200, 500, 1000, 2000, 5000,
                  10000, 20000)
GAIN_GRID_DB = (-24, -18, -12, -6, 0, 6, 12, 18, 24)

DEFAULT_BANDS = (
    {'type': 'highpass', 'freq_hz': 90.0, 'gain_db': 0.0,
     'q': 0.707, 'enabled': True},
    {'type': 'lowshelf', 'freq_hz': 260.0, 'gain_db': 0.0,
     'q': 0.707, 'enabled': False},
    {'type': 'bell', 'freq_hz': 3200.0, 'gain_db': 2.5,
     'q': 0.8, 'enabled': True},
    {'type': 'highshelf', 'freq_hz': 10000.0, 'gain_db': 1.5,
     'q': 0.707, 'enabled': False},
)

__all__ = [
    'BAND_TYPES', 'DEFAULT_BANDS', 'DEFAULT_SAMPLE_RATE', 'FREQUENCY_GRID',
    'GAIN_GRID_DB', 'GAIN_LOCKED_TYPES', 'HIGHPASS_FIXED_Q', 'MAX_BANDS',
    'MAX_FREQUENCY_HZ', 'MAX_GAIN_DB', 'MAX_Q', 'MIN_FREQUENCY_HZ',
    'MIN_GAIN_DB', 'MIN_Q', 'Q_LOCKED_TYPES', 'RESPONSE_POINTS',
    'band_response_db', 'biquad_coefficients', 'default_bands',
    'eq_frequency_limit_hz', 'frequency_response_db', 'frequency_to_unit',
    'logarithmic_frequencies', 'normalise_band', 'normalize_band',
    'response_curve', 'unit_to_frequency',
]


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def _finite_number(value: Any, label: str) -> float:
    try:
        return _contract_finite_number(value, label)
    except ValueError as exc:
        raise ValueError(f'{label} 必须为有限数字。') from exc


def _default_spec(index: int) -> dict[str, Any]:
    if 0 <= index < len(DEFAULT_BANDS):
        return DEFAULT_BANDS[index]
    return DEFAULT_BANDS[2]


def default_bands() -> list[dict[str, Any]]:
    """Return an independent copy of the four factory bands."""
    return copy.deepcopy(list(DEFAULT_BANDS))


def _default_q(band_type: str) -> float:
    return 0.8 if band_type == 'bell' else 0.707


def normalize_band(band: Mapping[str, Any], index: int = 0, *,
                   sample_rate: Optional[float] = None) -> dict[str, Any]:
    """Validate and project one band through the shared mixdown contract.

    Partial legacy dictionaries use per-index defaults. Invalid/non-finite
    values are rejected; absolute request limits and the render-rate
    Nyquist-safe limit are applied consistently.
    """
    if not isinstance(band, Mapping):
        raise TypeError('EQ band must be a mapping.')
    spec = _default_spec(index)
    band_type = str(band.get('type', spec['type'])).strip().lower()
    if band_type not in BAND_TYPES:
        raise ValueError(f'不支持的 EQ 类型：{band_type}')

    frequency = _finite_number(band.get('freq_hz', spec['freq_hz']), 'freq_hz')
    gain = _finite_number(band.get('gain_db', 0.0), 'gain_db')
    q_value = _finite_number(band.get('q', _default_q(band_type)), 'q')
    enabled = band.get('enabled', spec['enabled'])
    if not isinstance(enabled, bool):
        enabled = bool(enabled)

    return project_eq_band({
        'type': band_type,
        'freq_hz': _clamp(frequency, MIN_FREQUENCY_HZ, MAX_FREQUENCY_HZ),
        'gain_db': _clamp(gain, MIN_GAIN_DB, MAX_GAIN_DB),
        'q': _clamp(q_value, MIN_Q, MAX_Q),
        'enabled': enabled,
    }, sample_rate=sample_rate)


normalise_band = normalize_band


def frequency_to_unit(frequency_hz: float,
                      sample_rate: float = DEFAULT_SAMPLE_RATE) -> float:
    """Map the editable frequency band to a 0..1 logarithmic X coordinate."""
    maximum = eq_frequency_limit_hz(sample_rate)
    frequency = _clamp(_finite_number(frequency_hz, 'frequency_hz'),
                       MIN_FREQUENCY_HZ, maximum)
    span = math.log10(maximum / MIN_FREQUENCY_HZ)
    return math.log10(frequency / MIN_FREQUENCY_HZ) / span


def unit_to_frequency(unit: float,
                      sample_rate: float = DEFAULT_SAMPLE_RATE) -> float:
    """Map a 0..1 logarithmic X coordinate to the current effective range."""
    maximum = eq_frequency_limit_hz(sample_rate)
    position = _clamp(_finite_number(unit, 'unit'), 0.0, 1.0)
    span = math.log10(maximum / MIN_FREQUENCY_HZ)
    return MIN_FREQUENCY_HZ * (10.0 ** (position * span))


def logarithmic_frequencies(points: int = RESPONSE_POINTS, *,
                            sample_rate: float = DEFAULT_SAMPLE_RATE) -> list[float]:
    """Return evenly spaced frequencies through the render-safe upper limit."""
    if isinstance(points, bool) or int(points) != points or int(points) < 2:
        raise ValueError('points 必须为不小于 2 的整数。')
    count = int(points)
    maximum = eq_frequency_limit_hz(sample_rate)
    ratio = maximum / MIN_FREQUENCY_HZ
    values = [MIN_FREQUENCY_HZ * (ratio ** (index / (count - 1.0)))
              for index in range(count)]
    values[-1] = maximum
    return values


def _valid_sample_rate(sample_rate: float) -> float:
    try:
        return _contract_valid_sample_rate(sample_rate)
    except ValueError as exc:
        raise ValueError('sample_rate 必须大于 0 Hz。') from exc


def _display_sample_rate(sample_rate: float) -> float:
    rate = _valid_sample_rate(sample_rate)
    eq_frequency_limit_hz(rate)
    return rate


def biquad_coefficients(
    band: Mapping[str, Any], sample_rate: float = DEFAULT_SAMPLE_RATE
) -> tuple[float, float, float, float, float, float]:
    """Return ``(b0, b1, b2, a0, a1, a2)`` for one RBJ biquad.

    The Q-controlled shelf form is used for low/high shelves. Coefficients are
    returned unnormalised; the response evaluator divides by ``a0``.
    """
    values = normalize_band(band)
    band_type = values['type']
    frequency = values['freq_hz']
    gain_db = values['gain_db']
    q_value = values['q']
    rate = _valid_sample_rate(sample_rate)
    if frequency >= rate / 2.0:
        raise ValueError('中心频率必须低于奈奎斯特频率。')

    omega = 2.0 * math.pi * frequency / rate
    sine = math.sin(omega)
    cosine = math.cos(omega)
    alpha = sine / (2.0 * q_value)
    amplitude = 10.0 ** (gain_db / 40.0)

    if band_type == 'highpass':
        b0 = (1.0 + cosine) / 2.0
        b1 = -(1.0 + cosine)
        b2 = (1.0 + cosine) / 2.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cosine
        a2 = 1.0 - alpha
    elif band_type == 'bell':
        b0 = 1.0 + alpha * amplitude
        b1 = -2.0 * cosine
        b2 = 1.0 - alpha * amplitude
        a0 = 1.0 + alpha / amplitude
        a1 = -2.0 * cosine
        a2 = 1.0 - alpha / amplitude
    elif band_type == 'lowshelf':
        root_amplitude = math.sqrt(amplitude)
        b0 = amplitude * ((amplitude + 1.0)
                          - (amplitude - 1.0) * cosine
                          + 2.0 * root_amplitude * alpha)
        b1 = 2.0 * amplitude * ((amplitude - 1.0)
                                - (amplitude + 1.0) * cosine)
        b2 = amplitude * ((amplitude + 1.0)
                          - (amplitude - 1.0) * cosine
                          - 2.0 * root_amplitude * alpha)
        a0 = ((amplitude + 1.0) + (amplitude - 1.0) * cosine
              + 2.0 * root_amplitude * alpha)
        a1 = -2.0 * ((amplitude - 1.0) + (amplitude + 1.0) * cosine)
        a2 = ((amplitude + 1.0) + (amplitude - 1.0) * cosine
              - 2.0 * root_amplitude * alpha)
    else:  # highshelf
        root_amplitude = math.sqrt(amplitude)
        b0 = amplitude * ((amplitude + 1.0)
                          + (amplitude - 1.0) * cosine
                          + 2.0 * root_amplitude * alpha)
        b1 = -2.0 * amplitude * ((amplitude - 1.0)
                                 + (amplitude + 1.0) * cosine)
        b2 = amplitude * ((amplitude + 1.0)
                          + (amplitude - 1.0) * cosine
                          - 2.0 * root_amplitude * alpha)
        a0 = ((amplitude + 1.0) - (amplitude - 1.0) * cosine
              + 2.0 * root_amplitude * alpha)
        a1 = 2.0 * ((amplitude - 1.0) - (amplitude + 1.0) * cosine)
        a2 = ((amplitude + 1.0) - (amplitude - 1.0) * cosine
              - 2.0 * root_amplitude * alpha)

    if not all(math.isfinite(value) for value in (b0, b1, b2, a0, a1, a2)):
        raise ValueError('EQ 滤波器系数不是有限数字。')
    if abs(a0) < 1e-15:
        raise ValueError('EQ 滤波器系数退化。')
    return b0, b1, b2, a0, a1, a2


def _validated_frequencies(frequencies_hz: Iterable[float], rate: float) -> list[float]:
    nyquist = rate / 2.0
    result = []
    for raw_frequency in frequencies_hz:
        frequency = _finite_number(raw_frequency, 'frequency_hz')
        if frequency <= 0.0 or frequency >= nyquist:
            raise ValueError('响应频率必须位于 0 Hz 与奈奎斯特频率之间。')
        result.append(frequency)
    return result


def _sos_row(coefficients: tuple[float, float, float, float, float, float]) -> list[float]:
    b0, b1, b2, a0, a1, a2 = coefficients
    return [b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]


def _sos_response_db(
    sos_rows: Sequence[Sequence[float]],
    frequencies_hz: Iterable[float],
    sample_rate: float,
) -> list[float]:
    rate = _valid_sample_rate(sample_rate)
    frequencies = _validated_frequencies(frequencies_hz, rate)
    if not frequencies:
        return []
    if not sos_rows:
        return [0.0 for _ in frequencies]
    import numpy as np

    # Evaluate each section at z^-1 in Horner order, preserving cascade phase.
    omega = 2 * np.pi * np.asarray(frequencies, dtype=np.float64) / rate
    delay = np.exp(-1j * omega)
    response = np.ones_like(delay)
    for b0, b1, b2, a0, a1, a2 in sos_rows:
        response *= ((b2 * delay + b1) * delay + b0) / ((a2 * delay + a1) * delay + a0)
    magnitudes = np.maximum(np.abs(response), 1e-15)
    return (20.0 * np.log10(magnitudes)).tolist()


def _response_from_coefficients_db(
    coefficients: tuple[float, float, float, float, float, float],
    frequencies_hz: Iterable[float], sample_rate: float,
) -> list[float]:
    return _sos_response_db([_sos_row(coefficients)], frequencies_hz, sample_rate)


def band_response_db(
    band: Mapping[str, Any], frequencies_hz: Iterable[float],
    sample_rate: float = DEFAULT_SAMPLE_RATE,
) -> list[float]:
    """Evaluate one band's magnitude response in dB."""
    rate = _valid_sample_rate(sample_rate)
    coefficients = biquad_coefficients(band, rate)
    return _response_from_coefficients_db(coefficients, frequencies_hz, rate)


def frequency_response_db(
    bands: Iterable[Mapping[str, Any]], frequencies_hz: Iterable[float],
    sample_rate: float = DEFAULT_SAMPLE_RATE, enabled_only: bool = True,
) -> list[float]:
    """Sum the magnitude responses of enabled bands at each frequency in decibels."""
    rate = _valid_sample_rate(sample_rate)
    frequencies = list(frequencies_hz)
    sos_rows = []
    for index, raw_band in enumerate(bands):
        band = normalize_band(raw_band, index, sample_rate=rate)
        if enabled_only and not band['enabled']:
            continue
        sos_rows.append(_sos_row(biquad_coefficients(band, rate)))
    if not sos_rows:
        return [0.0 for _ in frequencies]
    return _sos_response_db(sos_rows, frequencies, rate)


def response_curve(
    bands: Iterable[Mapping[str, Any]], sample_rate: float = DEFAULT_SAMPLE_RATE,
    points: int = RESPONSE_POINTS, enabled_only: bool = True,
) -> tuple[list[float], list[float]]:
    """Return ``(frequencies_hz, total_gain_db)`` for the painted curve."""
    frequencies = logarithmic_frequencies(points, sample_rate=sample_rate)
    values = frequency_response_db(
        bands, frequencies, sample_rate=sample_rate, enabled_only=enabled_only
    )
    return frequencies, values


CHUNK_FRAMES = 512
PEDALBOARD_BUFFER_SIZE = 8192
SILENCE_DBFS = -144.0
PEAK_CEILING_DBFS = -1.0
PEAK_CEILING = 10.0 ** (PEAK_CEILING_DBFS / 20.0)
TAIL_FLOOR_DBFS = -90.0
MAX_REVERB_TAIL_SECONDS = 8.0
TAIL_MARGIN_SECONDS = .12


def _pedalboard_process(plugin: Any, block: Any, sample_rate: int, first: bool,
                        numpy: Any) -> Any:
    """Process an (frames, channels) block while preserving plugin state."""

    frames, channels = block.shape
    # Pedalboard infers channels from the smaller array dimension.  The small
    # zero pad removes ambiguity for a final one- or two-frame block.
    padded_frames = max(frames, 32, channels * 2)
    source = numpy.ascontiguousarray(block.T, dtype=numpy.float32)
    if padded_frames > frames:
        padded = numpy.zeros((channels, padded_frames), dtype=numpy.float32)
        padded[:, :frames] = source
        source = padded
    output = plugin.process(
        source,
        sample_rate,
        buffer_size=PEDALBOARD_BUFFER_SIZE,
        reset=first,
    )
    output = numpy.asarray(output, dtype=numpy.float32)
    if output.ndim != 2 or output.shape[0] != channels or output.shape[1] < frames:
        raise MixdownError("Pedalboard 返回的音频形状异常，已停止输出。")
    output = output[:, :frames].T
    if not numpy.isfinite(output).all():
        raise ValueError("人声处理产生了 NaN 或无穷大采样，已停止输出。")
    return numpy.ascontiguousarray(output, dtype=numpy.float32)


def _apply_width(block: Any, width: float, numpy: Any) -> Any:
    """Apply mid/side width while leaving a centered signal unchanged."""
    if width == 1.0 or block.shape[1] < 2:
        return block
    mid = (block[:, 0] + block[:, 1]) * 0.5
    side = (block[:, 0] - block[:, 1]) * 0.5
    result = numpy.empty_like(block)
    result[:, 0] = mid + side * width
    result[:, 1] = mid - side * width
    return numpy.ascontiguousarray(result, dtype=numpy.float32)


def _predelay_frames(predelay_ms: float, sample_rate: int) -> int:
    """Quantize pre-delay once so audition and export share one sample grid."""
    frames = float(predelay_ms) * int(sample_rate) / 1000.0
    return max(0, int(math.floor(frames + 0.5)))


def _reverb_tail_budget_frames(predelay_ms: float, sample_rate: int) -> int:
    """Maximum render extension: post-delay decay plus its pre-delay."""
    return (int(round(MAX_REVERB_TAIL_SECONDS * sample_rate))
            + _predelay_frames(predelay_ms, sample_rate))


def _make_reverb(pedalboard: Any, settings: Any) -> Any | None:
    if not settings.reverb_enabled:
        return None
    room_size, damping = {
        "small": (0.25, 0.65),
        "natural": (0.58, 0.52),
        "wide": (0.82, 0.42),
    }[settings.reverb_profile]
    return pedalboard.Reverb(
        room_size=room_size,
        damping=damping,
        wet_level=1.0,
        dry_level=0.0,
        width=0.9,
    )


MAX_REDUCTION_DB = 6.0


class _Envelope:
    """Apply a causal one-pole envelope with explicit state across audio blocks."""
    BLOCK_FRAMES = 1024

    def __init__(self, sample_rate, seconds, channels=1):
        import numpy as np
        time_constant = seconds * sample_rate
        self._decay = np.exp(-np.arange(1, self.BLOCK_FRAMES + 1) / time_constant)[:, None]
        self._weights = -math.expm1(-1.0 / time_constant) / self._decay
        self._previous = np.zeros(channels)

    def follow(self, signal):
        import numpy as np
        source = signal.reshape(len(signal), -1)
        output = np.empty(source.shape, dtype=np.float64)
        for start in range(0, len(signal), self.BLOCK_FRAMES):
            result = output[start:start + self.BLOCK_FRAMES]
            size = len(result)
            # The weighted prefix sum solves y[n] = a*y[n-1] + (1-a)*x[n].
            np.cumsum(source[start:start + size] * self._weights[:size], axis=0, out=result)
            result += self._previous
            result *= self._decay[:size]
            self._previous = result[-1].copy()
        return output.reshape(signal.shape)


class VocalDeesser:
    def __init__(self, sample_rate: int, channels: int, pedalboard):
        self._sample_rate, self._channels = sample_rate, channels
        low_hz = min(4800.0, sample_rate * .30)
        high_hz = min(10500.0, sample_rate * .45)
        self._detector = pedalboard.Pedalboard([
            pedalboard.HighpassFilter(cutoff_frequency_hz=low_hz),
            pedalboard.HighpassFilter(cutoff_frequency_hz=low_hz),
            pedalboard.LowpassFilter(cutoff_frequency_hz=high_hz),
        ])
        # The low/high outputs sum to the original with zero added latency.
        self._split = pedalboard.LowpassFilter(cutoff_frequency_hz=low_hz)
        self._power = _Envelope(sample_rate, .003, channels=2)
        self._baseline = _Envelope(sample_rate, .16)
        self._attack = _Envelope(sample_rate, .003)
        self._release = _Envelope(sample_rate, .028)

    def process(self, block: np.ndarray, strength: float) -> tuple[np.ndarray, float]:
        """Return the processed block and peak attenuation of the split high band."""
        import numpy as np

        if strength == 0.0 or not len(block):
            return block, 0.0

        # Reuse the native filters that are already loaded by the mix worker.
        # Pad a short terminal block to avoid Pedalboard's channel-axis guess.
        frames = len(block)
        source = np.ascontiguousarray(block.T)
        if frames <= self._channels:
            source = np.pad(source, ((0, 0), (0, self._channels + 1 - frames)))
        band = self._detector.process(source, self._sample_rate, reset=False)[:, :frames].T
        # Sum channel energy so the existing -3 dB mono-to-stereo upmix
        # hits the same detection gate as a mono export.
        # The detector filters have overlapping slopes. Restore sensitivity
        # in the middle of the passband before comparing with total energy.
        power = self._power.follow(np.column_stack((2.5 * np.sum(band * band, axis=1),
                                                     np.sum(block * block, axis=1))))
        high_fraction = np.minimum(1.0, power[:, 0] / np.maximum(power[:, 1], 1e-12))
        baseline = self._baseline.follow(high_fraction)
        # A relative threshold follows bright sustained sounds. The absolute
        # gate keeps near-silence from triggering on a high spectral ratio.
        target = np.clip((high_fraction - np.maximum(.18, 1.25 * baseline)) / .38, 0.0, 1.0)
        target *= np.clip((power[:, 0] - 2e-6) / 6e-5, 0.0, 1.0)
        fast = self._attack.follow(target)
        slow = self._release.follow(target)
        reduction_db = np.minimum(1.0, np.maximum(fast, slow)) * (MAX_REDUCTION_DB * strength)
        low = self._split.process(source, self._sample_rate, reset=False)[:, :frames].T
        cut = (1.0 - np.exp(reduction_db * (-math.log(10.0) / 20.0))).astype(np.float32)
        result = block - (block - low) * cut[:, None]
        return result, float(np.max(reduction_db))


class _Filter:
    def __init__(self, kind, frequency, gain=0., q=.707):
        self.kind, self.frequency, self.gain, self.q = kind, frequency, gain, q
        self.state = None

    def process(self, samples, rate, *, reset=True, **_):
        import numpy as np
        from scipy.signal import butter, lfilter

        if reset or self.state is None:
            frequency = min(self.frequency, rate * .45)
            if self.kind == 'lowpass':
                self.b, self.a = butter(2, frequency, fs=rate)
            else:
                band = dict(type=self.kind, freq_hz=frequency, gain_db=self.gain, q=self.q, enabled=True)
                coeffs = biquad_coefficients(band, rate)
                self.b, self.a = coeffs[:3], coeffs[3:]
            self.state = np.zeros((len(samples), max(len(self.a), len(self.b)) - 1))
        output, self.state = lfilter(self.b, self.a, samples, axis=1, zi=self.state)
        return output.astype(np.float32)


class _Chain:
    def __init__(self, plugins):
        self.plugins = tuple(plugins)

    def process(self, samples, rate, *, reset=True, **options):
        for plugin in self.plugins:
            samples = plugin.process(samples, rate, reset=reset, **options)
        return samples


class _Compressor:
    def __init__(self, threshold_db, ratio, attack_ms, release_ms):
        self.threshold, self.slope = threshold_db, 1. - 1. / ratio
        self.attack, self.release = attack_ms / 1000., release_ms / 1000.

    def process(self, samples, rate, *, reset=True, **_):
        import numpy as np

        if reset or not hasattr(self, '_fast'):
            self._fast = _Envelope(rate, self.attack)
            self._slow = _Envelope(rate, self.release)
        linked = np.max(np.abs(samples), axis=0)
        levels = 20. * np.log10(np.maximum(linked, 1e-12))
        reduction = self.slope * np.maximum(levels - self.threshold, 0.)
        attenuation = np.maximum(self._fast.follow(reduction), self._slow.follow(reduction))
        return (samples * np.exp(-math.log(10.) / 20. * attenuation)).astype(np.float32)


class _Room:
    def __init__(self, room_size, damping, wet_level, dry_level, width):
        self.feedback = .45 + .43 * room_size
        self.damping, self.wet, self.dry, self.width = damping, wet_level, dry_level, width
        self.taps = None

    def process(self, samples, rate, *, reset=True, **_):
        import numpy as np
        from scipy.signal import lfilter

        if reset or self.taps is None:
            self.taps = [
                [np.zeros((len(samples), max(1, round(seconds * rate))), dtype=np.float32),
                 0, np.zeros((len(samples), 1))]
                for seconds in (.0297, .0371, .0411, .0437)
            ]
        wet = np.zeros_like(samples)
        for tap in self.taps:
            ring, cursor, state = tap
            offset = 0
            while offset < samples.shape[1]:
                count = min(ring.shape[1] - cursor, samples.shape[1] - offset)
                section = slice(offset, offset + count)
                delayed = ring[:, cursor:cursor + count]
                wet[:, section] += delayed
                damped, state = lfilter([1. - self.damping], [1., -self.damping], delayed, axis=1, zi=state)
                ring[:, cursor:cursor + count] = samples[:, section] + self.feedback * damped
                cursor = (cursor + count) % ring.shape[1]
                offset += count
            tap[1:] = cursor, state
        wet *= self.wet / len(self.taps)
        if len(wet) > 1:
            wet = wet * self.width + wet.mean(axis=0, keepdims=True) * (1. - self.width)
        return wet + self.dry * samples


class ScientificEffects:
    """Stateful NumPy/SciPy implementations of the optional effect nodes."""

    Pedalboard = _Chain
    Compressor = _Compressor
    Reverb = _Room

    @staticmethod
    def HighpassFilter(cutoff_frequency_hz):
        return _Filter('highpass', cutoff_frequency_hz)

    @staticmethod
    def LowpassFilter(cutoff_frequency_hz):
        return _Filter('lowpass', cutoff_frequency_hz)

    @staticmethod
    def PeakFilter(cutoff_frequency_hz, gain_db, q):
        return _Filter('bell', cutoff_frequency_hz, gain_db, q)

    @staticmethod
    def LowShelfFilter(cutoff_frequency_hz, gain_db, q):
        return _Filter('lowshelf', cutoff_frequency_hz, gain_db, q)

    @staticmethod
    def HighShelfFilter(cutoff_frequency_hz, gain_db, q):
        return _Filter('highshelf', cutoff_frequency_hz, gain_db, q)


class PeakGuard:
    """Stereo-linked peak protection with a persistent 100 ms release."""

    latency_frames = 0

    def __init__(self, sample_rate, *, ceiling_dbtp=None):
        self._release = 1. / (.100 * sample_rate)
        self._ceiling = (
            float(10.0 ** (float(ceiling_dbtp) / 20.0))
            if ceiling_dbtp is not None else PEAK_CEILING
        )
        self.reset()

    def reset(self):
        self._envelope = 0.

    def process(self, block):
        import numpy as np

        if not len(block):
            return block
        peaks = np.max(np.abs(block), axis=1)
        decay = np.exp(-self._release * np.arange(1, len(block) + 1))
        envelope = np.maximum.accumulate(np.maximum(peaks / decay, self._envelope)) * decay
        self._envelope = float(envelope[-1])
        return (block * np.minimum(1., self._ceiling / np.maximum(envelope, 1e-12))[:, None]).astype(np.float32)

    def finish(self):
        import numpy as np

        return np.empty((0, 2), dtype=np.float32)

    def close(self):
        self.reset()
