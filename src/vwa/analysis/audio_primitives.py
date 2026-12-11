"""Shared low-level audio/media primitives (ffprobe JSON probe, MIDI/Hz math, resampling).

Avoids top-level heavy imports (numpy/scipy/soxr) to keep startup fast and clean.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import subprocess
from typing import Any


@dataclass(frozen=True)
class MediaProbeResult:
    path: str
    duration: float | None
    sample_rate: int | None
    channels: int | None
    has_audio: bool
    has_video: bool
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    source: str = "ffprobe"


def midi_to_hz(midi: float, *, a4_hz: float = 440.0) -> float:
    """Convert MIDI note number (fractional allowed) to frequency in Hz."""
    return float(a4_hz) * (2.0 ** ((float(midi) - 69.0) / 12.0))


def hz_to_midi(hz: float, *, a4_hz: float = 440.0) -> float:
    """Convert positive frequency in Hz to fractional MIDI note number."""
    freq = float(hz)
    if not math.isfinite(freq) or freq <= 0.0:
        raise ValueError(f"Frequency must be positive and finite, got {hz!r}")
    return 69.0 + 12.0 * math.log2(freq / float(a4_hz))


def resample_audio(samples: Any, src_rate: int, dst_rate: int, *, quality: str = "HQ") -> Any:
    """Resample 1-D or 2-D float32 audio lazily using soxr (preferred) or scipy fallback."""
    import numpy as np

    arr = np.asarray(samples, dtype=np.float32)
    src = int(src_rate)
    dst = int(dst_rate)
    if src <= 0 or dst <= 0:
        raise ValueError(f"Invalid sample rates: {src} -> {dst}")
    if src == dst or arr.size == 0:
        return arr
    try:
        import soxr

        return np.asarray(soxr.resample(arr, src, dst, quality=quality), dtype=np.float32)
    except ImportError:
        from scipy.signal import resample_poly

        gcd = math.gcd(src, dst)
        return np.asarray(resample_poly(arr, dst // gcd, src // gcd, axis=0), dtype=np.float32)


def _sibling_ffprobe(ffmpeg: str | Path | None) -> Path | None:
    if not ffmpeg:
        return None
    ff = Path(ffmpeg)
    suffix = ff.suffix
    candidate = ff.with_name("ffprobe" + suffix)
    return candidate if candidate.is_file() else None


def _parse_fps(rate_text: Any) -> float | None:
    if not rate_text or not isinstance(rate_text, str):
        return None
    text = rate_text.strip()
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            n_val, d_val = float(num), float(den)
            if d_val > 0.0 and n_val > 0.0:
                return n_val / d_val
        except ValueError:
            return None
        return None
    try:
        val = float(text)
        return val if math.isfinite(val) and val > 0.0 else None
    except ValueError:
        return None


def probe_media_json(
    path: str | Path,
    *,
    ffmpeg: str | Path | None = None,
    ffprobe: str | Path | None = None,
    timeout: float = 30.0,
) -> MediaProbeResult | None:
    """Probe media metadata using structured ``ffprobe -print_format json``.

    Returns ``None`` if ``ffprobe`` is unavailable so callers can gracefully fall back
    to their legacy ``ffmpeg -i`` path without breaking minimal installations.
    """
    probe_exe = Path(ffprobe) if ffprobe else _sibling_ffprobe(ffmpeg)
    if probe_exe is None or not probe_exe.is_file():
        return None
    target = Path(path)
    cmd = [
        str(probe_exe),
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(target),
    ]
    result = subprocess.run(
        cmd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=timeout,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        doc = json.loads(result.stdout)
    except ValueError:
        return None

    streams = doc.get("streams") if isinstance(doc.get("streams"), list) else []
    fmt = doc.get("format") if isinstance(doc.get("format"), dict) else {}

    audio_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
    video_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)

    duration: float | None = None
    for raw_dur in (
        fmt.get("duration"),
        audio_stream.get("duration") if audio_stream else None,
        video_stream.get("duration") if video_stream else None,
    ):
        try:
            val = float(raw_dur)
            if math.isfinite(val) and val > 0.0:
                duration = val
                break
        except (TypeError, ValueError):
            continue

    sample_rate: int | None = None
    channels: int | None = None
    if audio_stream:
        try:
            sr = int(audio_stream.get("sample_rate"))
            if sr > 0:
                sample_rate = sr
        except (TypeError, ValueError):
            pass
        try:
            ch = int(audio_stream.get("channels"))
            if ch > 0:
                channels = ch
        except (TypeError, ValueError):
            pass

    width = height = None
    fps = None
    if video_stream:
        try:
            w = int(video_stream.get("width"))
            h = int(video_stream.get("height"))
            if w > 0 and h > 0:
                width, height = w, h
        except (TypeError, ValueError):
            pass
        fps = _parse_fps(video_stream.get("avg_frame_rate")) or _parse_fps(video_stream.get("r_frame_rate"))

    return MediaProbeResult(
        path=str(target),
        duration=duration,
        sample_rate=sample_rate,
        channels=channels,
        has_audio=audio_stream is not None,
        has_video=video_stream is not None,
        width=width,
        height=height,
        fps=fps,
        source="ffprobe",
    )
