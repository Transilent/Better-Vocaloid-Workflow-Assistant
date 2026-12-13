"""Lightweight built-in SwiftF0 (0.3.0, MIT) ONNX CPU pitch & voicing detector.

Runs purely on bundled ``components/swift-f0/model.onnx`` via ``onnxruntime`` CPU
and ``soxr`` resampling (~1.8 s for a 6-minute vocal track, zero GPU contention).
Used alongside RMVPE as a second opinion to suppress RMVPE's bidirectional-GRU
consonant overhang, silent sub-octave hallucinations, and octave-flip errors.
"""
from __future__ import annotations

import math
from pathlib import Path
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

from vwa.app.vwa_paths import ROOT, native_path, resolve_component_path

MODEL_RELPATH = 'components/swift-f0/model.onnx'
SAMPLE_RATE = 16000
HOP = 256
FRAME_PERIOD = HOP / SAMPLE_RATE
FMIN = 46.875
FMAX = 2093.75
BIN_RATIO = (FMAX / FMIN) ** (1.0 / 94.0)
LOOKAHEAD_FRAMES = 10
LEFT_FRAMES = 11
WINDOW_FRAMES = 1875
SILENCE_PEAK = 1e-3

_SESSION_LOCK = threading.Lock()
_CACHED_SESSION = None
_CACHED_MODEL_PATH: Path | None = None


def model_path() -> Path | None:
    """Locate the bundled SwiftF0 ONNX weights."""
    for candidate in (resolve_component_path(MODEL_RELPATH), ROOT / MODEL_RELPATH):
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def available() -> bool:
    """Return True when the bundled SwiftF0 ONNX weights are ready."""
    return model_path() is not None


def _get_session(threads: int = 4):
    global _CACHED_SESSION, _CACHED_MODEL_PATH
    path = model_path()
    if path is None:
        return None
    with _SESSION_LOCK:
        if _CACHED_SESSION is not None and _CACHED_MODEL_PATH == path:
            return _CACHED_SESSION
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, min(6, int(threads)))
        options.inter_op_num_threads = 1
        options.add_session_config_entry('session.intra_op.allow_spinning', '0')
        _CACHED_SESSION = ort.InferenceSession(
            native_path(path),
            options,
            providers=['CPUExecutionProvider'],
        )
        _CACHED_MODEL_PATH = path
        return _CACHED_SESSION


def _to_mono_float32(audio) -> 'np.ndarray':
    import numpy as np

    arr = np.asarray(audio)
    if arr.ndim == 2:
        if arr.shape[1] == 0:
            raise ValueError('SwiftF0 音频缺少声道。')
        arr = arr[:, 0] if arr.shape[1] == 1 else arr.mean(axis=1)
    elif arr.ndim != 1:
        raise ValueError('SwiftF0 仅支持单声道或双声道音频。')
    signal = np.asarray(arr, dtype=np.float32)
    if not np.isfinite(signal).all():
        raise ValueError('SwiftF0 音频包含非有限采样值。')
    return np.ascontiguousarray(signal)


def _run_window(session, window, fmin: float, fmax: float):
    import numpy as np

    pitch, confidence = session.run(
        ['pitch', 'confidence'],
        {
            'audio': window[None, :],
            'fmin': np.asarray(fmin, dtype=np.float32),
            'fmax': np.asarray(fmax, dtype=np.float32),
        },
    )
    pitch = np.asarray(pitch[0], dtype=np.float64)
    confidence = np.asarray(confidence[0], dtype=np.float64)
    n = len(confidence)
    if n == 0:
        return pitch, confidence
    hops = window[: n * HOP].reshape(n, HOP) if len(window) >= HOP else window[None, :]
    confidence[np.abs(hops).max(axis=1) < SILENCE_PEAK] = 0.0
    return pitch, confidence


def detect(
    audio,
    sample_rate: int | float,
    *,
    fmin: float | None = None,
    fmax: float | None = None,
    cancel_checker=None,
):
    """Run SwiftF0 on audio and return ``(timestamps, pitch_hz, confidence)``."""
    import numpy as np

    if cancel_checker and cancel_checker():
        raise InterruptedError('音高提取已取消。')
    session = _get_session()
    if session is None:
        return None
    rate = float(sample_rate)
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError('SwiftF0 采样率无效。')
    lo = FMIN if fmin is None else max(FMIN, float(fmin))
    hi = FMAX if fmax is None else min(FMAX, float(fmax))
    if not lo < hi or hi < lo * BIN_RATIO:
        raise ValueError('SwiftF0 频率范围无效。')
    signal = _to_mono_float32(audio)
    if signal.size == 0:
        empty = np.zeros(0, dtype=np.float64)
        return empty, empty, empty
    if int(round(rate)) != SAMPLE_RATE:
        import soxr

        signal = np.ascontiguousarray(soxr.resample(signal, rate, float(SAMPLE_RATE)), dtype=np.float32)
        if signal.size == 0:
            empty = np.zeros(0, dtype=np.float64)
            return empty, empty, empty

    n = max(1, len(signal) // HOP)
    pitches = []
    confidences = []
    for start in range(0, n, WINDOW_FRAMES):
        if cancel_checker and cancel_checker():
            raise InterruptedError('音高提取已取消。')
        end = min(start + WINDOW_FRAMES, n)
        left = max(0, start - LEFT_FRAMES)
        window = signal[left * HOP : (end + LOOKAHEAD_FRAMES) * HOP] if end < n else signal[left * HOP :]
        p, c = _run_window(session, window, lo, hi)
        pitches.append(p[start - left : end - left])
        confidences.append(c[start - left : end - left])
    pitch_hz = np.concatenate(pitches)
    confidence = np.clip(np.concatenate(confidences), 0.0, 1.0)
    timestamps = np.arange(len(pitch_hz), dtype=np.float64) * FRAME_PERIOD
    return timestamps, pitch_hz, confidence


def detect_on_grid(
    audio,
    sample_rate: int | float,
    target_times,
    *,
    cancel_checker=None,
):
    """Run SwiftF0 and resample ``(swift_midi, swift_confidence)`` onto ``target_times``."""
    import numpy as np

    grid = np.asarray(target_times, dtype=np.float64)
    if grid.ndim != 1:
        raise ValueError('target_times 必须是一维时间数组。')
    if grid.size == 0:
        empty = np.zeros(0, dtype=np.float32)
        return empty, empty
    detected = detect(audio, sample_rate, cancel_checker=cancel_checker)
    if detected is None:
        return None
    timestamps, pitch_hz, confidence = detected
    if timestamps.size == 0:
        return np.full(grid.size, np.nan, dtype=np.float32), np.zeros(grid.size, dtype=np.float32)
    midi_raw = 69.0 + 12.0 * np.log2(np.maximum(pitch_hz, 1.0) / 440.0)
    swift_midi = np.interp(grid, timestamps, midi_raw).astype(np.float32)
    swift_confidence = np.clip(
        np.interp(grid, timestamps, confidence, left=0.0, right=0.0),
        0.0,
        1.0,
    ).astype(np.float32)
    return swift_midi, swift_confidence
