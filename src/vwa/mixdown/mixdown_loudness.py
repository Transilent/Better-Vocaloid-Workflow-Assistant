"""Loudness of final PCM and bounded comparisons of the two audition mixes."""
from __future__ import annotations

import math

from vwa.mixdown.mixdown_metering import (
    INTEGRATION_SECONDS,
    OVERLOAD_MARKER_LIMIT as OVERLOAD_MARKER_LIMIT,
    PreLimiterOverloads as PreLimiterOverloads,
    StreamingMeter,
    _summary_number as _summary_number,
    measure_file as measure_file,
)

MAX_COMPARE_MS = 600_000


def compare_range(before, after, start_ms, end_ms, cache_dir, cancel=None, *, work_dir=None):
    """Measure integrated LUFS of both mixes in memory via BS.1770-4 without temp WAV or ffmpeg."""
    from contextlib import ExitStack

    from vwa.mixdown.mixdown_ffmpeg import _check_cancel, _ffmpeg_executable
    from vwa.mixdown.graph_engine import MixGraph

    del work_dir  # Retained for signature compatibility; measurement runs strictly in memory.
    if not (type(start_ms) is int and type(end_ms) is int
            and start_ms >= 0 and 0 < end_ms - start_ms <= MAX_COMPARE_MS):
        raise ValueError('响度匹配需要有效的试听范围，最长 600 秒。')

    ffmpeg = _ffmpeg_executable()
    with ExitStack() as resources:
        sessions = []
        for request in (before, after):
            _check_cancel(cancel)
            session = MixGraph(
                request, cache_dir, ffmpeg=ffmpeg,
                cancel=cancel, measure_reverb=False,
            )
            resources.callback(session.close)
            sessions.append(session)
        a, b = sessions
        if a.sample_rate != b.sample_rate or a.source_token != b.source_token:
            raise ValueError('源音频已变化，请重新测量响度。')
        rate = a.sample_rate
        start = round(start_ms * rate / 1000)
        end = min(round(end_ms * rate / 1000), a.duration_frames, b.duration_frames)
        if end - start < math.ceil(rate * INTEGRATION_SECONDS):
            return {'status': 'too_short'}
        values = {}
        for key, session in zip(('A', 'B'), sessions):
            _check_cancel(cancel)
            meter = StreamingMeter(rate, channels=session.channels, measure_peak=False)
            session.seek(start)
            remaining = end - start
            offset = 0
            while remaining:
                _check_cancel(cancel)
                frames = min(8192, remaining)
                block = session.render_block(frames, capture_telemetry=False)
                meter.observe(block, start_frame=offset)
                offset += len(block)
                remaining -= frames
            measured = meter.report()
            values[key] = measured['integrated_lufs']
        if None in values.values():
            return {'status': 'below_gate'}
        reference = min(values.values())
        return {'status': 'ready', 'lufs': values,
                'trim_db': {key: round(reference - value, 1) for key, value in values.items()},
                'start_ms': round(start * 1000 / rate), 'end_ms': round(end * 1000 / rate)}
