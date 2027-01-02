"""Qt-independent state and measured-data helpers for the Quick mixdown page.

The Quick controller owns one instance of :class:`MixdownWorkspaceState`.
Editable controls, source identity, portable processing snapshots, analytic EQ
curves and telemetry normalization live here so no QML object is ever treated
as the source of truth.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import time
from typing import Any
import uuid

from vwa.mixdown.mixdown_contract import (
    DEFAULT_DEESS_STRENGTH,
    DEFAULT_SAMPLE_RATE,
    EQ_BAND_TYPES,
    EQ_HIGHPASS_Q,
    EQ_MAX_FREQUENCY_HZ,
    EQ_MAX_GAIN_DB,
    EQ_MAX_Q,
    EQ_MIN_FREQUENCY_HZ,
    EQ_MIN_GAIN_DB,
    EQ_MIN_Q,
    REVERB_PROFILES,
    eq_frequency_limit_hz,
    finite_number,
    normalize_eq_bands,
    project_eq_band,
    valid_sample_rate,
)
from vwa.mixdown.mixdown_nodes import (
    DEFAULT_BANDS,
    RESPONSE_POINTS,
    default_bands as _shared_default_bands,
    logarithmic_frequencies,
    normalize_band,
)
from vwa.mixdown.mixdown_nodes import PEAK_CEILING_DBFS
from vwa.mixdown.mixdown_request import build_mixdown_request, build_processing_state


TELEMETRY_SCHEMA = 'vwa.audio_mixdown.realtime-telemetry/v1'
TELEMETRY_SOURCE = 'realtime_dsp'
AUDIO_SUFFIXES = frozenset(('.wav', '.flac', '.aif', '.aiff', '.ogg', '.mp3', '.m4a', '.aac'))
ANALYSES = frozenset(('eq', 'gr', 'reverb', 'align'))
EQ_CURVE_POINTS = RESPONSE_POINTS
MAX_SPECTRUM_POINTS = 256
MAX_REVERB_POINTS = 256
GR_HISTORY_SECONDS = 30.0
GR_HISTORY_BUCKET_MS = 100.0
MAX_GR_HISTORY_POINTS = 301
PREVIEW_MIN_SECONDS = 2.0
PREVIEW_MAX_SECONDS = 600.0
PREVIEW_MAX_START_SECONDS = 86400.0
CLASSIC_EQ_LOW_CUT_HZ = 80.0
CLASSIC_EQ_PRESENCE_DB = 1.0
CLASSIC_EQ_PRESENCE_Q = 0.75

_ROOM_MAP = {
    'small': 'small', 'short': 'small', '短空间': 'small',
    'natural': 'natural', '自然空间': 'natural',
    'wide': 'wide', '宽阔空间': 'wide', 'wide chorus': 'wide',
}


def _clamp(value: Any, low: float, high: float, label: str) -> float:
    number = finite_number(value, label)
    return float(max(low, min(high, number)))


def _boolean(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f'{label} must be a boolean')
    return value


def _path_text(value: Any, label: str) -> str:
    try:
        text = os.fspath(value)
    except TypeError as error:
        raise ValueError(f'{label} must be a path') from error
    if isinstance(text, bytes):
        text = os.fsdecode(text)
    text = str(text).strip()
    if not text or '\x00' in text:
        raise ValueError(f'{label} must be a non-empty path')
    return text


def default_bands() -> list[dict[str, Any]]:
    return _shared_default_bands()


def classic_default_bands() -> list[dict[str, Any]]:
    """Return the enabled-EQ defaults used by the established Widgets mixer.

    These values are editor defaults only. Preset documents carry and apply
    their own complete four-band payloads, so existing presets are unaffected.
    """
    bands = default_bands()
    for band in bands:
        if band['type'] == 'highpass':
            band['freq_hz'] = CLASSIC_EQ_LOW_CUT_HZ
        elif band['type'] == 'bell':
            band['gain_db'] = CLASSIC_EQ_PRESENCE_DB
            band['q'] = CLASSIC_EQ_PRESENCE_Q
    return bands


def normalize_bands(value: Any, sample_rate: Any = DEFAULT_SAMPLE_RATE) -> list[dict[str, Any]]:
    bands = normalize_eq_bands(value)
    if bands is None or len(bands) != 4:
        raise ValueError('four EQ bands are required')
    rate = valid_sample_rate(sample_rate)
    return [normalize_band(band, index, sample_rate=rate)
            for index, band in enumerate(bands)]


def compression_controls(strength: Any) -> dict[str, float]:
    """Return the actual Pedalboard compressor values derived from strength."""
    value = _clamp(strength, 0.0, 1.0, 'compression_strength')
    return {
        'threshold': -8.0 - 12.0 * value,
        'ratio': 1.0 + 2.0 * value,
        'attack': 25.0 - 10.0 * value,
        'release': 120.0 + 80.0 * value,
    }


def strength_for_compressor(name: str, value: Any) -> float:
    number = finite_number(value, name)
    key = str(name).replace('_', '').replace(' ', '').casefold()
    if key in ('compressionthreshold', 'threshold', 'compressionthresholddb'):
        result = (-8.0 - number) / 12.0
    elif key in ('compressionratio', 'ratio'):
        result = (number - 1.0) / 2.0
    elif key in ('compressorattack', 'compressionattack', 'attack', 'attackms'):
        result = (25.0 - number) / 10.0
    elif key in ('compressorrelease', 'compressionrelease', 'release', 'releasems'):
        result = (number - 120.0) / 80.0
    else:
        raise ValueError('unknown compressor control')
    return float(max(0.0, min(1.0, result)))


def _normal_path(path: Any) -> str:
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def fresh_output_path(directory: Any = None) -> Path:
    """Return an unused independent WAV name without creating a directory."""
    if directory is None:
        from vwa.app.common import output_directory
        directory = output_directory()
    root = Path(directory).expanduser().resolve()
    stamp = time.strftime('%Y%m%d-%H%M%S')
    candidate = root / ('simple-mixdown-' + stamp + '.wav')
    while candidate.exists():
        candidate = root / ('simple-mixdown-' + stamp + '-' + uuid.uuid4().hex[:8] + '.wav')
    return candidate


def _source_stat(path: str) -> dict[str, Any]:
    try:
        info = Path(path).stat()
        return {'bytes': int(info.st_size), 'mtime_ns': int(info.st_mtime_ns)}
    except OSError:
        return {'bytes': None, 'mtime_ns': None}


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


@lru_cache(maxsize=16)
def _eq_display_grid(rate, count):
    frequencies = tuple(logarithmic_frequencies(count, sample_rate=rate))
    x = tuple(round(index / (count - 1), 7) for index in range(count))
    return x, frequencies


def eq_curve(bands: Sequence[Mapping[str, Any]], sample_rate: Any = DEFAULT_SAMPLE_RATE,
             points: int = EQ_CURVE_POINTS) -> list[dict[str, float]]:
    """Project the shared RBJ response into QML normalized curve points."""
    from vwa.mixdown.mixdown_nodes import frequency_response_db

    count = max(32, int(points))
    rate = valid_sample_rate(sample_rate)
    x, frequencies = _eq_display_grid(rate, count)
    gains = frequency_response_db(bands, frequencies, sample_rate=rate, enabled_only=True)
    return [{'x': unit, 'y': round(gain, 5)} for unit, gain in zip(x, gains, strict=True)]


def _finite_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def telemetry_identity(telemetry: Any, snapshot: Any) -> tuple[int, int, int, str]:
    """Identify the measured block consumed by the device, not the render head."""
    if not isinstance(telemetry, Mapping):
        raise ValueError('telemetry must be an object')
    if telemetry.get('schema') != TELEMETRY_SCHEMA or telemetry.get('status') != 'ready':
        raise ValueError('telemetry is not a ready realtime frame')
    if not isinstance(snapshot, Mapping):
        raise ValueError('player snapshot is unavailable')
    native = snapshot.get('native') if isinstance(snapshot.get('native'), Mapping) else {}
    frame = native.get('media_frame')
    revision = snapshot.get('parameter_revision')
    if frame is None or revision is None:
        raise ValueError('player frame or parameter revision is unavailable')
    media_frame = int(telemetry.get('media_frame'))
    parameter_revision = int(telemetry.get('parameter_revision'))
    history_epoch = int(telemetry.get('history_epoch'))
    if media_frame != int(frame):
        raise ValueError('telemetry belongs to another media frame')
    if not 0 <= parameter_revision <= int(revision):
        raise ValueError('telemetry parameter revision is outside the renderer state')
    epoch = native.get('epoch')
    if history_epoch < 0 or (epoch is not None and history_epoch != int(epoch)):
        raise ValueError('telemetry belongs to another playback epoch')
    start, end = telemetry.get('render_frame_start'), telemetry.get('render_frame_end')
    if start is not None and end is not None and not int(start) < media_frame <= int(end):
        raise ValueError('telemetry block was not submitted at the device cursor')
    source = str(telemetry.get('source') or '')
    if source != TELEMETRY_SOURCE:
        raise ValueError('telemetry source is not the realtime DSP')
    return int(frame), parameter_revision, history_epoch, source


def empty_gr_history() -> dict[str, Any]:
    """Return an empty 30-second observed-peak GR history."""
    return {
        'compressor': [], 'limiter': [],
        'compressorMeasured': False, 'compressorEnabled': None,
        'limiterMeasured': False, 'limiterEnabled': None,
        'windowMs': int(GR_HISTORY_SECONDS * 1000),
        'positionMs': 0.0, 'epoch': 0, 'revision': 0, 'source': '',
    }


def update_gr_history(previous: Any, telemetry: Mapping[str, Any]) -> dict[str, Any]:
    """Append one realtime frame's peak GR to playback-aligned 100 ms buckets.

    The renderer reports ``gr_peak_db`` from aligned input/output peaks.  We
    retain the strongest observed value in each time bucket; no interpolation,
    report import or zero-filled history is created when telemetry is absent.
    """
    current = dict(previous) if isinstance(previous, Mapping) else empty_gr_history()
    if (not isinstance(telemetry, Mapping) or telemetry.get('status') != 'ready'
            or telemetry.get('source') != TELEMETRY_SOURCE):
        return empty_gr_history()
    dynamics = telemetry.get('dynamics') if isinstance(telemetry.get('dynamics'), Mapping) else {}
    compressor = dynamics.get('compressor') if isinstance(dynamics.get('compressor'), Mapping) else {}
    limiter = dynamics.get('limiter') if isinstance(dynamics.get('limiter'), Mapping) else {}
    source = str(telemetry.get('source') or '')
    try:
        epoch = int(telemetry.get('history_epoch', 0) or 0)
        revision = int(telemetry.get('parameter_revision', 0) or 0)
    except (TypeError, ValueError):
        return empty_gr_history()
    position = _finite_or_none(telemetry.get('position_ms'))
    if position is None:
        frame = _finite_or_none(telemetry.get('media_frame'))
        sample_rate = _finite_or_none(telemetry.get('sample_rate'))
        position = (frame * 1000.0 / sample_rate
                    if frame is not None and sample_rate and sample_rate > 0.0 else 0.0)
    position = max(0.0, float(position))

    compressor_peak = _finite_or_none(compressor.get('gr_peak_db'))
    limiter_peak = _finite_or_none(limiter.get('gr_peak_db'))
    enabled_value = compressor.get('enabled')
    compressor_enabled = enabled_value if type(enabled_value) is bool else None
    limiter_enabled_value = limiter.get('enabled')
    limiter_enabled = (limiter_enabled_value if type(limiter_enabled_value) is bool
                       else (True if limiter_peak is not None else None))
    compressor_measured = compressor_peak is not None or compressor_enabled is not None
    limiter_measured = limiter_peak is not None

    identity = (source, epoch, revision)
    old_identity = (str(current.get('source') or ''), int(current.get('epoch', 0) or 0),
                    int(current.get('revision', 0) or 0))
    old_position = _finite_or_none(current.get('positionMs')) or 0.0
    if identity != old_identity or position + 0.5 < old_position:
        current = empty_gr_history()
    if (current.get('compressorEnabled') is not None
            and compressor_enabled != current.get('compressorEnabled')):
        current['compressor'] = []
    if not compressor_measured:
        current['compressor'] = []
    if (current.get('limiterMeasured') and not limiter_measured):
        current['limiter'] = []

    bucket_ms = int(math.floor(position / GR_HISTORY_BUCKET_MS) * GR_HISTORY_BUCKET_MS)
    for key, value in (('compressor', compressor_peak), ('limiter', limiter_peak)):
        if value is None or (key == 'compressor' and compressor_enabled is False):
            continue
        points = current.get(key, [])
        peak = max(0.0, float(value))
        if points and int(points[-1].get('ms', -1)) == bucket_ms:
            if peak > float(points[-1].get('db', 0.0)):
                current[key] = [*points[:-1], {'ms': bucket_ms, 'db': round(peak, 4)}]
        else:
            current[key] = [*points, {'ms': bucket_ms, 'db': round(peak, 4)}]

    cutoff = bucket_ms - GR_HISTORY_SECONDS * 1000.0
    for key in ('compressor', 'limiter'):
        points = current.get(key, [])
        if points and points[0]['ms'] < cutoff:
            points = [row for row in points if row['ms'] >= cutoff]
        if len(points) > MAX_GR_HISTORY_POINTS:
            points = points[-MAX_GR_HISTORY_POINTS:]
        current[key] = points
    current.update({
        'compressorMeasured': bool(compressor_measured),
        'compressorEnabled': compressor_enabled,
        'limiterMeasured': bool(limiter_measured),
        'limiterEnabled': limiter_enabled,
        'windowMs': int(GR_HISTORY_SECONDS * 1000),
        'positionMs': bucket_ms,
        'epoch': epoch,
        'revision': revision,
        'source': source,
    })
    return current


def meters_from_telemetry(telemetry: Mapping[str, Any], vocal_ids: Sequence[str],
                          instrumental_id: str = 'instrumental') -> dict[str, Any]:
    rows = telemetry.get('tracks') if isinstance(telemetry.get('tracks'), list) else []
    by_key = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        role = str(row.get('role') or '')
        try:
            index = int(row.get('index', 0))
        except (TypeError, ValueError):
            continue
        by_key[(role, index)] = row
    lanes = []
    for index, identifier in enumerate(vocal_ids):
        row = by_key.get(('vocal', index), {})
        lanes.append({'id': str(identifier), 'rms': _finite_or_none(row.get('rms_dbfs')),
                      'peak': _finite_or_none(row.get('peak_dbfs')),
                      'left': _finite_or_none(row.get('left_dbfs')), 'right': _finite_or_none(row.get('right_dbfs')),
                      'gr': _finite_or_none(row.get('gr_db')), 'deess': _finite_or_none(row.get('deess_gr_db'))})
    row = by_key.get(('backing', 0), {})
    lanes.append({'id': str(instrumental_id), 'rms': _finite_or_none(row.get('rms_dbfs')),
                  'peak': _finite_or_none(row.get('peak_dbfs')),
                  'left': _finite_or_none(row.get('left_dbfs')), 'right': _finite_or_none(row.get('right_dbfs')),
                  'gr': _finite_or_none(row.get('gr_db'))})
    bus = telemetry.get('bus') if isinstance(telemetry.get('bus'), Mapping) else {}
    final_output = bus.get('final_output') if isinstance(bus.get('final_output'), Mapping) else {}
    lanes.append({
        'id': 'master',
        'rms': _finite_or_none(final_output.get('rms_dbfs', bus.get('rms_dbfs'))),
        'peak': _finite_or_none(final_output.get('peak_dbfs', bus.get('peak_dbfs'))),
    })

    dynamics = telemetry.get('dynamics') if isinstance(telemetry.get('dynamics'), Mapping) else {}
    compressor = dynamics.get('compressor') if isinstance(dynamics.get('compressor'), Mapping) else {}
    limiter = dynamics.get('limiter') if isinstance(dynamics.get('limiter'), Mapping) else {}
    compressor_gr = _finite_or_none(compressor.get('gr_db'))
    compressor_peak = _finite_or_none(compressor.get('gr_peak_db'))
    enabled_value = compressor.get('enabled')
    compressor_enabled = enabled_value if type(enabled_value) is bool else None
    compressor_available = compressor_gr is not None or compressor_peak is not None or compressor_enabled is not None
    limiter_gr = _finite_or_none(bus.get('limiter_gr_db'))
    if limiter_gr is None:
        limiter_gr = _finite_or_none(limiter.get('gr_db'))
    limiter_peak = _finite_or_none(limiter.get('gr_peak_db'))
    limiter_available = limiter_gr is not None or limiter_peak is not None
    limiter_enabled_value = limiter.get('enabled')
    limiter_enabled = (limiter_enabled_value if type(limiter_enabled_value) is bool
                       else (True if limiter_available else None))

    reverb = telemetry.get('reverb') if isinstance(telemetry.get('reverb'), Mapping) else {}
    live = reverb.get('live') if isinstance(reverb.get('live'), Mapping) else {}
    kernel = reverb.get('kernel_edc') if isinstance(reverb.get('kernel_edc'), Mapping) else {}
    reverb_enabled_value = reverb.get('enabled')
    reverb_enabled = reverb_enabled_value if type(reverb_enabled_value) is bool else None
    reverb_fields = (
        reverb.get('send_rms_dbfs'), reverb.get('return_rms_dbfs'),
        reverb.get('dry_rms_dbfs'), reverb.get('measured_wet_fraction'),
    )
    reverb_available = bool(reverb) and (reverb_enabled is not None
                                         or any(_finite_or_none(value) is not None for value in reverb_fields))
    return {
        'lanes': lanes,
        'gr': compressor_gr,
        'gr_peak': compressor_peak,
        'compressor_available': bool(compressor_available),
        'compressor_enabled': compressor_enabled,
        'limiter': limiter_gr,
        'limiter_peak': limiter_peak,
        'limiter_available': bool(limiter_available),
        'limiter_enabled': limiter_enabled,
        'reverb': {
            'available': bool(reverb_available), 'enabled': reverb_enabled,
            'send_rms': _finite_or_none(reverb.get('send_rms_dbfs')),
            'send_peak': _finite_or_none(reverb.get('send_peak_dbfs')),
            'return_rms': _finite_or_none(reverb.get('return_rms_dbfs')),
            'return_peak': _finite_or_none(reverb.get('return_peak_dbfs')),
            'dry_rms': _finite_or_none(reverb.get('dry_rms_dbfs')),
            'wet_fraction': _finite_or_none(reverb.get('measured_wet_fraction')),
            'wet_to_dry': _finite_or_none(reverb.get('wet_to_dry_db')),
            'method': str(live.get('method') or ''),
            'source': str(live.get('source') or ''),
            'edc_available': kernel.get('available') is True,
            'edc_measured': kernel.get('measured') is True,
            'edc_reason': str(kernel.get('reason') or ''),
        },
        # Kept as an explicit measured return alias for older Quick callers.
        'tail': _finite_or_none(reverb.get('return_rms_dbfs')),
        'source': str(telemetry.get('source') or ''),
    }

def spectrum_from_telemetry(telemetry: Mapping[str, Any]) -> dict[str, Any]:
    source = telemetry.get('spectrum') if isinstance(telemetry.get('spectrum'), Mapping) else {}
    frequencies = source.get('freq_hz')
    if frequencies is None:
        frequencies = source.get('frequency_hz')
    before = source.get('before_dbfs')
    after = source.get('after_dbfs')
    if not all(isinstance(item, list) for item in (frequencies, before, after)):
        return {'before': [], 'after': [], 'freqs': [], 'source': ''}
    count = min(len(frequencies), len(before), len(after))
    pairs = []
    for index in range(count):
        frequency = _finite_or_none(frequencies[index])
        left = _finite_or_none(before[index])
        right = _finite_or_none(after[index])
        if frequency is None or left is None or right is None or frequency <= 0.0:
            continue
        pairs.append((float(frequency), float(left), float(right)))
    if len(pairs) > MAX_SPECTRUM_POINTS:
        step = (len(pairs) - 1) / (MAX_SPECTRUM_POINTS - 1.0)
        indexes = sorted({int(round(index * step)) for index in range(MAX_SPECTRUM_POINTS)})
        pairs = [pairs[index] for index in indexes]
    return {
        'before': [round(item[1], 4) for item in pairs],
        'after': [round(item[2], 4) for item in pairs],
        'freqs': [round(item[0], 4) for item in pairs],
        'source': str(source.get('source') or ''),
    }


def ease_spectrum_display(current: dict[str, Any], previous: dict[str, Any],
                          elapsed: float) -> dict[str, Any]:
    """Ease only the displayed levels of two contiguous measured FFTs."""
    if (not 0 < elapsed <= .20 or not previous['freqs']
            or current['freqs'] != previous['freqs'] or current['source'] != previous['source']):
        return current
    # Derive the weights from media time, not UI frame rate. A short rise
    # keeps new transients visible; a slightly longer fall settles the trace.
    attack = 1.0 - math.exp(-elapsed / .010)
    release = 1.0 - math.exp(-elapsed / .060)

    def blend(key: str) -> list[float]:
        return [
            round(old + (new - old) * (attack if new > old else release), 4)
            for new, old in zip(current[key], previous[key])
        ]

    return {**current, 'before': blend('before'), 'after': blend('after')}


def reverb_curve_from_telemetry(telemetry: Mapping[str, Any]) -> list[dict[str, float]]:
    """Return only the measured unit-impulse EDC; never synthesize a room shape."""
    reverb = telemetry.get('reverb') if isinstance(telemetry.get('reverb'), Mapping) else {}
    kernel = reverb.get('kernel_edc') if isinstance(reverb.get('kernel_edc'), Mapping) else {}
    if kernel.get('available') is not True or kernel.get('measured') is not True:
        return []
    times = kernel.get('time_seconds')
    values = kernel.get('edc_db')
    if not isinstance(times, list) or not isinstance(values, list):
        return []
    count = min(len(times), len(values))
    points = []
    for index in range(count):
        stamp = _finite_or_none(times[index])
        level = _finite_or_none(values[index])
        if stamp is not None and level is not None and stamp >= 0.0:
            points.append((float(stamp), float(level)))
    if len(points) < 2:
        return []
    points.sort(key=lambda item: item[0])
    if len(points) > MAX_REVERB_POINTS:
        step = (len(points) - 1) / (MAX_REVERB_POINTS - 1.0)
        indexes = sorted({int(round(index * step)) for index in range(MAX_REVERB_POINTS)})
        points = [points[index] for index in indexes]
    last_time = points[-1][0]
    maximum = last_time if last_time > 0.0 else 1.0
    return [{
        'x': round(point[0] / maximum, 7),
        'seconds': round(point[0], 7),
        'db': round(point[1], 6),
        # Compatibility for compact consumers that only plot normalized gain.
        'y': round(max(0.0, min(1.0, 10.0 ** (point[1] / 20.0))), 7),
    } for point in points]

TRACK_FX_DEFAULTS = {
    'compression': False, 'threshold': -18., 'ratio': 2., 'attack': 20., 'release': 160.,
    'gate': -80., 'room': 'small', 'wet': 0., 'decay': .58, 'predelay': 0.,
    'lowCut': 20., 'highCut': 20000.,
}
TRACK_FX_BOUNDS = {
    'threshold': (-60., 0.), 'ratio': (1., 12.), 'attack': (1., 100.), 'release': (30., 600.),
    'gate': (-80., -24.), 'wet': (0., 1.), 'decay': (0., 1.), 'predelay': (0., 120.),
    'lowCut': (20., 500.), 'highCut': (1500., 20000.),
}
_READONLY_TRACK_FIELDS = frozenset(('id', 'label', 'path'))


def _track_text(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f'{label} must be text')
    return value[:512]


_TRACK_FIELD_SPECS: dict[str, tuple[Any, str | None]] = {
    'gain': (lambda v: _clamp(v, -120.0, 24.0, 'gain'), None),
    'pan': (lambda v: _clamp(v, -1.0, 1.0, 'pan'), None),
    'offset': (lambda v: _clamp(v, -600.0, 600.0, 'offset'), None),  # CM-7: ±600s, incl. backing
    'send': (lambda v: _clamp(v, 0.0, 1.0, 'send'), '混响发送仅作用于歌声轨。'),
    'deess_enabled': (lambda v: _boolean(v, 'deess_enabled'), '柔化齿音仅作用于歌声轨。'),
    'deess_strength': (lambda v: _clamp(v, 0.0, 1.0, 'deess_strength'), '柔化齿音仅作用于歌声轨。'),
    'muted': (lambda v: _boolean(v, 'muted'), None),
    'solo': (lambda v: _boolean(v, 'solo'), None),
    'name': (lambda v: _track_text(v, 'name'), None),
}


class MixdownWorkspaceState:
    """Own editable mix state independently of a page, widget or QML object."""

    def __init__(self, output: Any = None):
        self.job = ''
        self.duration = 0
        self.position = 0
        self.playing = False
        self.loading = False
        self.busy = False
        self.state = 'idle'
        self.message = '独立 WAV · 无需先创建任务'
        self.expanded = False
        self.analysis = 'eq'
        self.active_eq_band = 0
        self.selection = 'B'
        self.loop = False
        self.output = str(fresh_output_path() if output is None else Path(output).expanduser().resolve())
        self.result = ''
        self.result_stale = False
        self.master_gain = 0.0
        self.target_lufs = -14.
        self.export_limiter_enabled = True
        self.export_limiter_ceiling_dbtp = float(PEAK_CEILING_DBFS)
        self.sample_rate = float(DEFAULT_SAMPLE_RATE)
        self.eq_enabled = False
        self.compression_enabled = False
        self.compression_strength = 0.25
        self.reverb_enabled = False
        self.reverb_room = 'natural'
        self.reverb_mix = 0.10
        self.reverb_predelay_ms = 0.0
        self.width = 1.0
        self.preview_start = 0.0
        self.preview_duration = 12.0
        self.export_progress = {
            'fraction': 0.0, 'phase': '', 'message': '',
        }
        self.preset_name = '自定义'
        self._tracks = [
            {'id': 'vocal-1', 'label': '主唱', 'path': '', 'name': '', 'gain': 0.0,
             'muted': False, 'solo': False, 'pan': 0.0, 'offset': 0.0, 'send': 1.0,
             'deess_enabled': False, 'deess_strength': DEFAULT_DEESS_STRENGTH, '_artifact': None},
            {'id': 'instrumental', 'label': '伴奏', 'path': '', 'name': '', 'gain': 0.0,
             'muted': False, 'solo': False, 'pan': 0.0, 'offset': 0.0, 'send': 0.0, '_artifact': None},
        ]
        self._bands = classic_default_bands()

    def copy(self) -> 'MixdownWorkspaceState':
        return copy.deepcopy(self)

    def _find_track(self, identifier: Any) -> dict[str, Any]:
        wanted = str(identifier or '')
        for row in self._tracks:
            if row['id'] == wanted:
                return row
        raise ValueError('unknown mix track: ' + wanted)

    @property
    def bands(self) -> list[dict[str, Any]]:
        return [project_eq_band(band, sample_rate=self.sample_rate) for band in self._bands]

    @property
    def tracks(self) -> list[dict[str, Any]]:
        return [self._public_track(row) for row in self._tracks]

    def _public_track(self, row: Mapping[str, Any]) -> dict[str, Any]:
        result = {key: copy.deepcopy(row.get(key)) for key in
                  ('id', 'label', 'path', 'name', 'gain', 'muted', 'solo', 'pan', 'offset', 'send',
                   'deess_enabled', 'deess_strength')}
        result['fileName'] = Path(row['path']).name if row['path'] else ''
        result['bypass'] = bool(row.get('bypass'))
        result['fx'] = self.track_effects(row)
        return result

    def track_effects(self, row):
        backing = row['id'] == 'instrumental'
        controls = compression_controls(self.compression_strength)
        base = {**TRACK_FX_DEFAULTS,
                'compression': self.compression_enabled and not backing,
                'threshold': controls['threshold'], 'ratio': controls['ratio'],
                'attack': controls['attack'], 'release': controls['release'],
                'bands': self.bands if self.eq_enabled and not backing else classic_default_bands()}
        return {**base, **copy.deepcopy(row.get('fx', {}))}

    def set_track_effect(self, identifier, key, value):
        row = self._find_track(identifier)
        if key == 'bypass':
            row['bypass'] = _boolean(value, key)
        elif key == 'compression':
            row.setdefault('fx', {})[key] = _boolean(value, key)
        elif key == 'room' and value in ('small', 'wide', 'plate'):
            row.setdefault('fx', {})[key] = value
        elif key in TRACK_FX_BOUNDS:
            row.setdefault('fx', {})[key] = _clamp(value, *TRACK_FX_BOUNDS[key], key)
        else:
            raise ValueError('无法调整此轨效果。')

    def reset_track_mix(self, identifier):
        row = self._find_track(identifier)
        row.update(gain=0., pan=0., offset=0., bypass=False, muted=False, solo=False,
                   send=0., deess_enabled=False, deess_strength=DEFAULT_DEESS_STRENGTH,
                   fx={**TRACK_FX_DEFAULTS, 'bands': classic_default_bands()})

    def set_track_band(self, identifier, index, changes):
        row = self._find_track(identifier)
        bands = self.track_effects(row)['bands']
        if not 0 <= index < len(bands):
            raise ValueError('找不到这个 EQ 频段。')
        bands[index] = project_eq_band({**bands[index], **changes}, sample_rate=self.sample_rate)
        row.setdefault('fx', {})['bands'] = bands

    def track_request_effects(self, row):
        result = {'bypass': bool(row.get('bypass'))}
        override = row.get('fx', {})
        if 'bands' in override:
            result['eq_bands'] = override['bands']
        custom = {key: value for key, value in override.items() if key != 'bands'}
        if custom:
            fx = self.track_effects(row)
            result['track_fx'] = {key: fx[key] for key in TRACK_FX_DEFAULTS}
            if 'wet' not in override:
                result['track_fx']['wet'] = -1.
        return result

    def set_position(self, value: Any) -> None:
        self.position = max(0, int(round(finite_number(value, 'position'))))

    def set_duration(self, value: Any) -> None:
        duration = max(0, int(round(finite_number(value, 'duration'))))
        if duration != self.duration:
            self.duration = duration
            self.position = min(self.position, duration)

    def add_vocal(self) -> str:
        vocals = [row for row in self._tracks if row['id'] != 'instrumental']
        used = {row['id'] for row in vocals}
        number = next(index for index in range(1, len(used) + 2) if f'vocal-{index}' not in used)
        identifier = f'vocal-{number}'
        self._tracks.insert(len(vocals), {
            'id': identifier, 'label': '主唱' if number == 1 else f'和声 {number - 1}', 'path': '', 'name': '',
            'gain': 0.0, 'muted': False, 'solo': False, 'pan': 0.0, 'offset': 0.0,
            'send': 1.0, 'deess_enabled': False,
            'deess_strength': DEFAULT_DEESS_STRENGTH, '_artifact': None,
        })
        return identifier

    def remove_vocal(self, identifier: Any) -> None:
        row = self._find_track(identifier)
        if row['id'] == 'instrumental':
            raise ValueError('伴奏通道不能被删除。')
        vocals = [item for item in self._tracks if item['id'] != 'instrumental']
        if len(vocals) <= 1:
            raise ValueError('至少保留一路歌声通道。')
        self._tracks.remove(row)

    def set_track(self, identifier: Any, key: Any, value: Any) -> bool:
        row = self._find_track(identifier)
        name = str(key or '')
        if name in _READONLY_TRACK_FIELDS:
            raise ValueError(f'{name} is read-only; use chooseSource or addTrack')
        spec = _TRACK_FIELD_SPECS.get(name)
        if spec is None:
            raise ValueError('unknown track field: ' + name)
        coerce, vocal_only_error = spec
        if vocal_only_error is not None and row['id'] == 'instrumental':
            raise ValueError(vocal_only_error)
        row[name] = coerce(value)
        return True

    def set_source(self, identifier: Any, path: Any, *, artifact: Mapping[str, Any] | None = None) -> bool:
        row = self._find_track(identifier)
        candidate = Path(_path_text(path, 'path')).expanduser().resolve()
        if not candidate.is_file():
            raise ValueError('音频文件不存在或不可读取。')
        # Wave U2 (CM-5): accept full AUDIO_SUFFIXES for both vocals and instrumental,
        # and allow duplicate source paths for parallel compression / ADT doubling.
        if candidate.suffix.casefold() not in AUDIO_SUFFIXES:
            raise ValueError('音频格式不受支持。')
        row['path'] = str(candidate)
        row['name'] = candidate.name
        row['_artifact'] = copy.deepcopy(dict(artifact)) if artifact else None
        return True

    def clear_source(self, identifier: Any) -> None:
        row = self._find_track(identifier)
        row['path'] = ''
        row['name'] = ''
        row['_artifact'] = None

    def load_task_sources(self, job: Any, sources: Sequence[Mapping[str, Any]]) -> None:
        """Replace the mix with verified separation stems from one explicit task."""
        job_path = Path(job).expanduser().resolve()
        rows = []
        for index, source in enumerate(sources):
            path = Path(_path_text(source.get('path'), 'source path')).expanduser().resolve()
            if not path.is_file() or not path.is_relative_to(job_path):
                raise ValueError('任务分轨必须存在且位于该任务目录内。')
            identifier = str(source.get('id') or ('instrumental' if source.get('kind') == 'instrumental'
                                                  else f'vocal-{index + 1}'))
            artifact = source.get('artifact')
            if not isinstance(artifact, Mapping):
                raise ValueError('任务分轨缺少已核验产物身份。')
            rows.append({
                'id': identifier,
                'label': str(source.get('label') or ('伴奏' if identifier == 'instrumental'
                                                     else f'歌声 {index + 1}')),
                'path': str(path), 'name': path.name, 'gain': 0.0,
                'muted': False, 'solo': False, 'pan': 0.0, 'offset': 0.0,
                'send': 0.0 if identifier == 'instrumental' else 1.0,
                'deess_enabled': False, 'deess_strength': DEFAULT_DEESS_STRENGTH,
                '_artifact': copy.deepcopy(dict(artifact)),
            })
        vocals = [row for row in rows if row['id'] != 'instrumental']
        backing = [row for row in rows if row['id'] == 'instrumental']
        if not vocals:
            raise ValueError('请至少选择一路歌声干声 WAV。')
        if len(backing) > 1:
            raise ValueError('请选择一路伴奏和至少一路人声。')
        replacement = type(self)()
        replacement.job = str(job_path)
        replacement._tracks = vocals + (backing or [replacement.instrumental()])
        replacement.message = '已载入任务原分轨；它们不是调音后或合成歌声。'
        self.__dict__.clear()
        self.__dict__.update(replacement.__dict__)

    def load_studio_sources(
        self,
        vocals: Sequence[Mapping[str, Any]],
        backing: Mapping[str, Any] | None = None,
        *,
        message: str = '',
        output: Any = None,
    ) -> None:
        """Replace the mix with vocal stems (and optional backing) handed off from the Pitch & Timing workbench."""
        if not vocals:
            raise ValueError('至少需要一路人声才能送入简易混音。')
        rows: list[dict[str, Any]] = []
        for index, source in enumerate(vocals, 1):
            path = Path(_path_text(source.get('path'), 'vocal path')).expanduser().resolve()
            if not path.is_file():
                raise ValueError(f'第 {index} 路人声文件不存在或不可读取。')
            if path.suffix.casefold() not in AUDIO_SUFFIXES:
                raise ValueError(f'第 {index} 路人声格式不受支持。')
            label = str(source.get('label') or '').strip() or f'歌声 {index}'
            rows.append({
                'id': f'vocal-{index}',
                'label': label[:64],
                'path': str(path),
                'name': path.name,
                'gain': _clamp(source.get('gain', 0.0), -120.0, 24.0, 'gain'),
                'muted': bool(source.get('muted', False)),
                'solo': False,
                'pan': _clamp(source.get('pan', 0.0), -1.0, 1.0, 'pan'),
                'offset': _clamp(source.get('offset', 0.0), -600.0, 600.0, 'offset'),
                'send': _clamp(source.get('send', 1.0), 0.0, 1.0, 'send'),
                'deess_enabled': False,
                'deess_strength': DEFAULT_DEESS_STRENGTH,
                '_artifact': None,
            })
        backing_row = {
            'id': 'instrumental', 'label': '伴奏', 'path': '', 'name': '', 'gain': 0.0,
            'muted': False, 'solo': False, 'pan': 0.0, 'offset': 0.0, 'send': 0.0, '_artifact': None,
        }
        if backing and backing.get('path'):
            bpath = Path(_path_text(backing.get('path'), 'backing path')).expanduser().resolve()
            if not bpath.is_file():
                raise ValueError('伴奏文件不存在或不可读取。')
            if bpath.suffix.casefold() not in AUDIO_SUFFIXES:
                raise ValueError('伴奏格式不受支持。')
            backing_row['path'] = str(bpath)
            backing_row['name'] = bpath.name
            if backing.get('label'):
                backing_row['label'] = str(backing.get('label')).strip()[:64] or '伴奏'
        replacement = type(self)(output=output)
        replacement._tracks = [*rows, backing_row]
        if message:
            replacement.message = message
        elif backing_row['path']:
            replacement.message = f'已从修音工作台载入 {len(rows)} 路人声与伴奏，可直接试听混音。'
        else:
            replacement.message = f'已从修音工作台载入 {len(rows)} 路人声；请为伴奏通道选择伴奏文件即可试听。'
        self.__dict__.clear()
        self.__dict__.update(replacement.__dict__)

    def set_output(self, path: Any) -> None:
        candidate = Path(_path_text(path, 'output')).expanduser().resolve()
        if candidate.suffix.casefold() != '.wav':
            raise ValueError('导出文件必须使用 .wav 扩展名。')
        self.output = str(candidate)

    def set_band(self, index: int, key: str, value: Any) -> bool:
        position = int(index)
        if not 0 <= position < len(self._bands):
            raise ValueError('EQ band index is out of range')
        candidate = copy.deepcopy(self._bands[position])
        field = str(key or '')
        if field == 'type':
            band_type = str(value or '').strip().lower()
            if band_type not in EQ_BAND_TYPES:
                raise ValueError('unknown EQ band type')
            candidate['type'] = band_type
            if band_type == 'highpass':
                candidate['gain_db'] = 0.0
                candidate['q'] = EQ_HIGHPASS_Q
        elif field == 'freq_hz':
            candidate['freq_hz'] = _clamp(value, EQ_MIN_FREQUENCY_HZ, EQ_MAX_FREQUENCY_HZ, field)
        elif field == 'gain_db':
            candidate['gain_db'] = _clamp(value, EQ_MIN_GAIN_DB, EQ_MAX_GAIN_DB, field)
        elif field == 'q':
            candidate['q'] = _clamp(value, EQ_MIN_Q, EQ_MAX_Q, field)
        elif field == 'enabled':
            candidate['enabled'] = _boolean(value, field)
        else:
            raise ValueError('unknown EQ band field: ' + field)
        self._bands[position] = project_eq_band(candidate, sample_rate=self.sample_rate)
        return True

    def reset_band(self, index: int) -> None:
        if not 0 <= index < len(self._bands):
            raise ValueError('EQ band index is out of range')
        self._bands[index] = project_eq_band(default_bands()[index], sample_rate=self.sample_rate)

    def move_band(self, index: int, frequency_hz: float, gain_db: float) -> bool:
        position = int(index)
        if not 0 <= position < len(self._bands):
            raise ValueError('EQ band index is out of range')
        candidate = copy.deepcopy(self._bands[position])
        candidate['freq_hz'] = _clamp(frequency_hz, EQ_MIN_FREQUENCY_HZ, EQ_MAX_FREQUENCY_HZ, 'freq_hz')
        candidate['gain_db'] = _clamp(gain_db, EQ_MIN_GAIN_DB, EQ_MAX_GAIN_DB, 'gain_db')
        self._bands[position] = project_eq_band(candidate, sample_rate=self.sample_rate)
        return True

    def set_analysis(self, value: Any) -> None:
        mode = str(value or '').casefold()
        if mode not in ANALYSES:
            raise ValueError('analysis must be eq, gr, reverb, or align')
        self.analysis = mode

    def set_selection(self, value: Any) -> None:
        mode = str(value or '').strip().upper()
        if mode not in ('A', 'B'):
            raise ValueError('selection must be A or B')
        self.selection = mode

    def set_expanded(self, value: Any) -> None:
        self.expanded = bool(value)

    def select_eq_band(self, index: int) -> bool:
        if not 0 <= index < len(self._bands) or index == self.active_eq_band:
            return False
        self.active_eq_band = index
        return True

    def set_loop(self, value: Any) -> None:
        self.loop = bool(value)

    def set_preview_range(self, start: Any, duration: Any) -> bool:
        start_seconds = _clamp(
            start, 0.0, PREVIEW_MAX_START_SECONDS, 'preview_start')
        duration_seconds = _clamp(
            duration, PREVIEW_MIN_SECONDS, PREVIEW_MAX_SECONDS,
            'preview_duration')
        if (start_seconds, duration_seconds) == (
                self.preview_start, self.preview_duration):
            return False
        self.preview_start = start_seconds
        self.preview_duration = duration_seconds
        return True

    def preview_range_ms(self, duration_ms: Any = None) -> tuple[int, int]:
        """Return the current loop range, bounded to known media duration."""

        try:
            total = max(0, int(round(finite_number(
                self.duration if duration_ms is None else duration_ms,
                'duration'))))
        except ValueError:
            total = 0
        start = max(0, int(round(self.preview_start * 1000.0)))
        length = max(1, int(round(self.preview_duration * 1000.0)))
        if total > 0:
            start = min(start, max(0, total - 1))
            length = min(length, max(1, total - start))
        return start, start + length

    def set_export_progress(self, event: Any) -> bool:
        if not isinstance(event, Mapping):
            return False
        try:
            fraction = _clamp(event.get('fraction', 0.0), 0.0, 1.0,
                              'export fraction')
        except ValueError:
            return False
        phase = str(event.get('phase') or '')[:64]
        message = str(event.get('message') or '')[:1600]
        progress = {'fraction': fraction, 'phase': phase, 'message': message}
        if progress == self.export_progress:
            return False
        self.export_progress = progress
        return True

    def clear_export_progress(self) -> None:
        self.export_progress = {'fraction': 0.0, 'phase': '', 'message': ''}

    def set_sample_rate(self, value: Any) -> bool:
        """Record the real stream rate for display; the renderer follows the backing."""
        rate = valid_sample_rate(value)
        if rate == self.sample_rate:
            return False
        self.sample_rate = rate
        return True

    def set_option(self, name: Any, value: Any) -> tuple[bool, str]:
        key = str(name or '')
        folded = key.replace('_', '').replace('-', '').replace(' ', '').casefold()
        if folded == 'eqenabled':
            enabled = _boolean(value, key)
            changed = enabled != self.eq_enabled
            self.eq_enabled = enabled
            return changed, 'EQ'
        if folded in ('compressionenabled', 'compressorenabled'):
            enabled = _boolean(value, key)
            changed = enabled != self.compression_enabled
            self.compression_enabled = enabled
            return changed, '压缩'
        if folded in ('reverbenabled',):
            enabled = _boolean(value, key)
            changed = enabled != self.reverb_enabled
            self.reverb_enabled = enabled
            return changed, '混响'
        if folded in ('compressionstrength', 'compressstrength'):
            strength = finite_number(value, key)
            if 1.0 < strength <= 100.0:
                strength /= 100.0
            strength = _clamp(strength, 0.0, 1.0, key)
            changed = strength != self.compression_strength
            self.compression_strength = strength
            return changed, '压缩强度'
        if folded in ('reverbroom', 'reverbprofile', 'room'):
            room = _ROOM_MAP.get(str(value or '').strip().casefold())
            if room is None:
                room = str(value or '').strip().casefold()
            if room not in REVERB_PROFILES:
                raise ValueError('未知混响空间。')
            changed = room != self.reverb_room
            self.reverb_room = room
            return changed, '混响空间'
        if folded in ('reverbmix', 'reverbwet'):
            mix_value = finite_number(value, key)
            if 1.0 < mix_value <= 100.0:
                mix_value /= 100.0
            mix_value = _clamp(mix_value, 0.0, 1.0, key)
            changed = mix_value != self.reverb_mix
            self.reverb_mix = mix_value
            return changed, '湿声返回量'
        if folded in ('reverbpredelay', 'reverbpredelayms'):
            delay = _clamp(value, 0.0, 120.0, key)
            changed = delay != self.reverb_predelay_ms
            self.reverb_predelay_ms = delay
            return changed, '混响预延迟'
        if folded in ('width', 'outputwidth'):
            width = _clamp(value, 0.0, 2.0, key)
            changed = width != self.width
            self.width = width
            return changed, '立体声宽度'
        if folded in ('mastergain', 'volume'):
            gain = _clamp(value, -60.0, 0.0, key)
            changed = gain != self.master_gain
            self.master_gain = gain
            return changed, '试听主增益'
        if folded in ('compressionthreshold', 'threshold', 'compressionratio', 'ratio',
                      'compressorattack', 'compressionattack', 'attack', 'attackms',
                      'compressorrelease', 'compressionrelease', 'release', 'releasems'):
            strength = strength_for_compressor(key, value)
            changed = strength != self.compression_strength
            self.compression_strength = strength
            return changed, '压缩参数'
        if folded in ('exportlimiterenabled',):
            enabled = _boolean(value, key)
            changed = enabled != self.export_limiter_enabled
            self.export_limiter_enabled = enabled
            return changed, '导出限制器'
        if folded in ('exportlimiterceiling', 'exportlimiterceilingdbtp'):
            ceiling = _clamp(value, -6.0, 0.0, key)
            changed = abs(ceiling - self.export_limiter_ceiling_dbtp) > 1e-9
            self.export_limiter_ceiling_dbtp = ceiling
            return changed, '导出限制器上限'
        if folded in ('limiterenabled',):
            if value is not True:
                raise ValueError('固定 -1 dBFS 安全限制器不能关闭。')
            return False, '安全限制器'
        if folded in ('limiterceiling', 'limiterceilingdbfs'):
            ceiling = finite_number(value, key)
            if abs(ceiling - float(PEAK_CEILING_DBFS)) > 1e-9:
                raise ValueError('固定安全限制器上限为 {0:g} dBFS。'.format(float(PEAK_CEILING_DBFS)))
            return False, '安全限制器'
        if folded in ('maxhz',):
            raise ValueError('最大 EQ 频率由实际采样率决定。')
        raise ValueError('unknown mix option: ' + key)

    def write_processing(self, processing: Mapping[str, Any]) -> None:
        payload = build_processing_state(
            sample_rate=DEFAULT_SAMPLE_RATE,
            eq_enabled=processing['eq_enabled'],
            eq_bands=processing['eq_bands'],
            compression_enabled=processing['compression_enabled'],
            compression_strength=processing['compression_strength'],
            reverb_enabled=processing['reverb_enabled'],
            reverb_profile=processing['reverb_profile'],
            reverb_mix=processing['reverb_mix'],
            reverb_predelay_ms=processing['reverb_predelay_ms'],
            width=processing.get('width', self.width),
        )
        self.eq_enabled = payload['eq_enabled']
        self._bands = payload['eq_bands']
        self.compression_enabled = payload['compression_enabled']
        self.compression_strength = payload['compression_strength']
        self.reverb_enabled = payload['reverb_enabled']
        self.reverb_room = payload['reverb_profile']
        self.reverb_mix = payload['reverb_mix']
        self.reverb_predelay_ms = payload['reverb_predelay_ms']
        self.width = payload['width']

    def write_track_template(self, tracks: Sequence[Mapping[str, Any]]) -> None:
        vocals = [row for row in self._tracks if row['id'] != 'instrumental']
        if not tracks or not vocals:
            return
        # Wave U2 (CM-7): map preset track templates gracefully to any N vocal tracks.
        for index, row in enumerate(vocals):
            values = tracks[min(index, len(tracks) - 1)]
            row['pan'] = _clamp(values['pan'], -1.0, 1.0, 'pan')
            row['send'] = _clamp(values.get('reverb_send', row['send']), 0.0, 1.0, 'reverb_send')
            if 'fx' in values:
                row['fx'] = copy.deepcopy(values['fx'])
            if 'deess_enabled' in values:
                row['deess_enabled'] = _boolean(values['deess_enabled'], 'deess_enabled')
                row['deess_strength'] = _clamp(values['deess_strength'], 0.0, 1.0, 'deess_strength')

    def processing_state(self) -> dict[str, Any]:
        return build_processing_state(
            sample_rate=DEFAULT_SAMPLE_RATE,
            eq_enabled=self.eq_enabled,
            eq_bands=self._bands,
            compression_enabled=self.compression_enabled,
            compression_strength=self.compression_strength,
            reverb_enabled=self.reverb_enabled,
            reverb_profile=self.reverb_room,
            reverb_mix=self.reverb_mix,
            reverb_predelay_ms=self.reverb_predelay_ms,
            width=self.width,
        )

    def preset_state(self) -> dict[str, Any]:
        vocals = [row for row in self._tracks if row['id'] != 'instrumental']
        return {
            'processing': self.processing_state(),
            'backing_fx': copy.deepcopy(self.instrumental().get('fx', {})),
            'tracks': [{
                'fx': copy.deepcopy(row.get('fx', {})),
                'pan': float(row['pan']), 'reverb_send': float(row['send']),
                'deess_enabled': row['deess_enabled'], 'deess_strength': row['deess_strength'],
            } for row in vocals],
        }

    def write_preset_state(self, value: Mapping[str, Any]) -> None:
        processing = value.get('processing') if isinstance(value.get('processing'), Mapping) else None
        tracks = value.get('tracks')
        if processing is None or not isinstance(tracks, list):
            raise ValueError('混音预设状态无效。')
        self.write_processing(processing)
        self.write_track_template(tracks)
        if 'backing_fx' in value:
            self.instrumental()['fx'] = copy.deepcopy(value['backing_fx'])

    def active_vocals(self) -> list[dict[str, Any]]:
        return [row for row in self._tracks if row['id'] != 'instrumental' and row['path']]

    def instrumental(self) -> dict[str, Any]:
        return self._find_track('instrumental')

    def has_media(self) -> bool:
        return bool(self.active_vocals())

    def validate_sources(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        vocals = self.active_vocals()
        backing = self.instrumental()
        if not vocals:
            raise ValueError('请至少选择一路歌声干声。')
        for number, row in enumerate(vocals, 1):
            path = Path(row['path'])
            if not path.is_file():
                raise ValueError(f'第 {number} 路歌声文件不存在或不可读取。')
            if path.suffix.casefold() not in AUDIO_SUFFIXES:
                raise ValueError(f'第 {number} 路歌声格式不受支持。')
        if backing['path']:
            backing_path = Path(backing['path'])
            if not backing_path.is_file():
                raise ValueError('伴奏文件不存在或不可读取。')
            if backing_path.suffix.casefold() not in AUDIO_SUFFIXES:
                raise ValueError('伴奏格式不受支持。')
        return vocals, backing

    def validate_output(self, *, allow_overwrite: bool = True) -> Path:
        vocals, backing = self.validate_sources()
        output = Path(self.output).expanduser().resolve()
        if output.suffix.casefold() != '.wav':
            raise ValueError('导出文件必须使用 .wav 扩展名。')
        if not allow_overwrite and output.exists():
            raise FileExistsError('导出目标已存在；请换一个文件名，现有文件不会被覆盖。')
        # Bucket C safety invariant: output must NEVER overwrite any active input source file.
        for row in [*vocals, backing]:
            if row['path'] and _normal_path(output) == _normal_path(row['path']):
                raise ValueError('导出文件不能与任一源文件相同。')
        return output

    def request(self, output_path: Any, *, bypass_processing: bool = False) -> dict[str, Any]:
        vocals, backing = self.validate_sources()
        return self._build_request(Path(output_path).resolve(), vocals, backing, bypass_processing)

    def preview_sources(self) -> tuple:
        return tuple((row['id'], row['path'], _source_stat(row['path']))
                     for row in self._tracks if row['path'])

    def preview_parameters(self, output_path: Path, *, bypass_processing: bool) -> dict[str, Any]:
        """Build parameters for a resident session with already validated sources."""
        return self._build_request(output_path, self.active_vocals(), self.instrumental(), bypass_processing)

    def _build_request(self, output_path, vocals, backing, bypass_processing):
        request = build_mixdown_request(
            self.processing_state(),
            vocals=[{
                'path': row['path'], 'gain_db': float(row['gain']),
                'offset_seconds': float(row['offset']), 'mute': bool(row['muted']), 'solo': bool(row['solo']),
                'pan': float(row['pan']), 'reverb_send': float(row['send']),
                'deess_strength': float(row['deess_strength']) if row['deess_enabled'] else 0.0,
                **self.track_request_effects(row),
            } for row in vocals],
            instrumental_path=backing['path'],
            output_path=output_path,
            instrumental_db=float(backing['gain']),
            instrumental_mute=bool(backing['muted']),
            instrumental_solo=bool(backing['solo']),
            instrumental_pan=float(backing['pan']),
            sample_rate=DEFAULT_SAMPLE_RATE,
            bypass_processing=bool(bypass_processing),
        )
        request['instrumental_offset_seconds'] = float(backing.get('offset', 0.))
        request['export_limiter_enabled'] = bool(self.export_limiter_enabled)
        request['export_limiter_ceiling_dbtp'] = float(self.export_limiter_ceiling_dbtp)
        request.update({'instrumental_' + key: value for key, value in self.track_request_effects(backing).items()})
        return request

    def source_rows(self) -> list[dict[str, Any]]:
        rows = []
        for row in self._tracks:
            if not row['path']:
                continue
            artifact = row.get('_artifact') or {}
            rows.append({
                'id': row['id'], 'path': _normal_path(row['path']),
                ** _source_stat(row['path']),
                'artifact_id': artifact.get('id'),
                'artifact_revision': artifact.get('revision'),
                'artifact_sha256': artifact.get('sha256'),
                'provenance': artifact.get('provenance') or 'external_local',
            })
        return rows

    def source_key(self) -> str:
        return _digest(self.source_rows())

    def render_fingerprint(self) -> str:
        try:
            request = self.request(fresh_output_path())
            request.pop('output_path', None)
        except (OSError, ValueError, TypeError):
            request = None
        return _digest({'job': self.job, 'request': request, 'sources': self.source_rows()})

    def task_artifacts(self) -> list[dict[str, Any]]:
        result = []
        for row in self._tracks:
            artifact = row.get('_artifact')
            if artifact:
                result.append(copy.deepcopy(artifact))
        return result

    def view(self, *, can_export: bool, can_register: bool, can_play: bool) -> dict[str, Any]:
        compression = compression_controls(self.compression_strength)
        try:
            max_hz = eq_frequency_limit_hz(self.sample_rate)
        except ValueError:
            max_hz = EQ_MAX_FREQUENCY_HZ
        return {
            'job': self.job,
            'duration': int(self.duration),
            'playing': bool(self.playing),
            'hasMedia': self.has_media(),
            'loading': bool(self.loading),
            'busy': bool(self.busy),
            'state': str(self.state),
            'message': str(self.message),
            'expanded': bool(self.expanded),
            'analysis': str(self.analysis),
            'activeEqBand': self.active_eq_band,
            'selection': str(self.selection),
            'loop': bool(self.loop),
            'output': str(self.output),
            'result': str(self.result),
            'resultStale': bool(self.result_stale),
            'canExport': bool(can_export),
            'canRegister': bool(can_register),
            'canPlay': bool(can_play),
            'masterGain': float(self.master_gain),
            'targetLufs': self.target_lufs,
            'compressionEnabled': bool(self.compression_enabled),
            'compressionStrength': float(self.compression_strength),
            'compressionThreshold': round(compression['threshold'], 3),
            'compressionRatio': round(compression['ratio'], 3),
            'compressorAttack': round(compression['attack'], 3),
            'compressorRelease': round(compression['release'], 3),
            'reverbEnabled': bool(self.reverb_enabled),
            'reverbRoom': str(self.reverb_room),
            'reverbMix': float(self.reverb_mix),
            'reverbPredelay': float(self.reverb_predelay_ms),
            'limiterEnabled': True,
            'limiterCeiling': float(PEAK_CEILING_DBFS),
            'exportLimiterEnabled': bool(self.export_limiter_enabled),
            'exportLimiterCeiling': float(self.export_limiter_ceiling_dbtp),
            'maxHz': round(float(max_hz), 5),
            'sampleRate': float(self.sample_rate),
            'presetName': str(self.preset_name),
            'width': float(self.width),
            'previewStart': float(self.preview_start),
            'previewDuration': float(self.preview_duration),
            'previewRangeStartMs': self.preview_range_ms()[0],
            'previewRangeEndMs': self.preview_range_ms()[1],
            'exportProgress': copy.deepcopy(self.export_progress),
        }


__all__ = [
    'AUDIO_SUFFIXES', 'DEFAULT_BANDS', 'EQ_CURVE_POINTS', 'MAX_REVERB_POINTS',
    'MAX_SPECTRUM_POINTS', 'MixdownWorkspaceState', 'TELEMETRY_SCHEMA',
    'TELEMETRY_SOURCE', 'compression_controls', 'default_bands',
    'classic_default_bands', 'eq_curve',
    'fresh_output_path', 'meters_from_telemetry', 'normalize_bands',
    'reverb_curve_from_telemetry', 'spectrum_from_telemetry',
    'strength_for_compressor', 'telemetry_identity',
]
