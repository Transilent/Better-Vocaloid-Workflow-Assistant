"""Build the VWA-specific score/F0 layer on the shared PCM and straight-RGBA pipeline.

MIDI-only visualizers lack the vocal analysis and sliced sample clock. MoviePy-based
renderers would add a core dependency.
Keep the rasterizer replaceable at the frame iterator boundary.
"""
from dataclasses import dataclass
import math
from pathlib import Path

import numpy as np

from vwa.delivery.choreography_sources import build_song_choreography, load_aligned_pitch_curve
from vwa.delivery.handoff_alpha import render_rgba_stream_overlay
from vwa.delivery.pv_sections import slice_choreography_range
from vwa.delivery.pv_still import render_still_pv

PIANOROLL_LAYOUTS = ('scroll', 'waterfall')
_COLORS = ((68, 203, 237), (183, 133, 255), (84, 221, 173), (250, 122, 155), (118, 149, 255))
_BLACK = {1, 3, 6, 8, 10}


@dataclass(frozen=True)
class PianoRollConfig:
    layout: str = 'scroll'
    show_f0: bool = True
    show_grid: bool = True
    window_seconds: float = 4.0
    playhead_ratio: float = 0.28
    pitch_padding: int = 4
    min_pitch: int | None = None
    max_pitch: int | None = None
    opacity: float = 0.92


def _bounds(notes, curve, config):
    pitches = [n.pitch for n in notes]
    if curve is not None:
        _, values, mask = curve
        if mask.any():
            pitches.extend((math.floor(values[mask].min()), math.ceil(values[mask].max())))
    low = min(pitches, default=48) - config.pitch_padding if config.min_pitch is None else config.min_pitch
    high = max(pitches, default=72) + config.pitch_padding if config.max_pitch is None else config.max_pitch
    return max(24, min(108, low)), max(24, min(108, high))


def _ribbon(lanes, curve, left, speed, low, step, alpha):
    """Sample the major axis of each adjacent voiced pair, including steep slides."""
    h, w = lanes.shape[:2]
    times, pitches, voiced = curve
    i, j = times.searchsorted([left, left + w / speed])
    window = slice(max(0, i - 1), j + 1)
    mask = voiced[window]
    x = (times[window] - left) * speed
    y = (pitches[window] - low + .5) * step
    valid = mask & (y >= 0) & (y < h)
    indices = np.flatnonzero(valid)
    if not indices.size:
        return
    # Isolated voiced points end at themselves. Never interpolate through silence.
    following = np.minimum(indices + 1, len(valid) - 1)
    following = np.where(valid[following], following, indices)
    for start in range(0, len(indices), 256):
        a, b = indices[start:start + 256], following[start:start + 256]
        dx, dy = x[b] - x[a], y[b] - y[a]
        sizes = np.ceil(np.maximum(abs(dx), abs(dy))).clip(1, max(h, w)).astype(int)
        segment = np.repeat(np.arange(len(a)), sizes)
        fraction = (np.arange(len(segment)) - (sizes.cumsum() - sizes)[segment]) / sizes[segment]
        cols = np.rint(x[a[segment]] + fraction * dx[segment]).astype(int)
        rows = np.rint(y[a[segment]] + fraction * dy[segment]).astype(int)
        radius = max(1, round(min(h, w) / 520))
        for shift in range(-radius, radius + 1):
            inside = (cols >= 0) & (cols < w) & (rows + shift >= 0) & (rows + shift < h)
            lanes[rows[inside] + shift, cols[inside]] = (255, 219, 92, alpha)


def pianoroll_frames(clip, config, *, width, height, fps, pitch_curve=None, start_frame=0,
                     end_frame=None, transparent=True, cancel=None):
    """Yield half-open video frame ranges. Only retain notes intersecting the moving window."""
    if (config.layout not in PIANOROLL_LAYOUTS or min(width, height) < 2 or fps <= 0
            or not 0 <= config.opacity <= 1 or not 0 < config.playhead_ratio < 1
            or not 0 < config.window_seconds < math.inf or config.pitch_padding < 0):
        raise ValueError('Invalid piano roll settings')
    rate = clip.clock.sample_rate
    total = (clip.clock.duration_frames * fps + rate - 1) // rate
    stop = total if end_frame is None else min(total, end_frame)
    if not 0 <= start_frame <= stop:
        raise ValueError('Invalid piano roll frame window')
    curve = None
    if config.show_f0 and pitch_curve is not None:
        times, pitches, voiced = pitch_curve
        curve = np.asarray(times, float), np.asarray(pitches, float), np.asarray(voiced, bool)
    low, high = _bounds(clip.notes, curve, config)
    if low > high:
        raise ValueError('Invalid pitch bounds')
    falling = config.layout == 'waterfall'
    line = min(height - 1, round(height * .86))
    head = 0 if falling else min(width - 1, round(config.playhead_ratio * width))
    base = np.zeros((height, width, 4), np.uint8)
    if not transparent:
        base[:] = (18, 22, 36, 255)

    def axes(image):
        # In either view, rows increase in pitch and columns increase in time.
        return image[:line][::-1].swapaxes(0, 1) if falling else image[::-1]

    lanes = axes(base)
    step = lanes.shape[0] / (high - low + 1)
    speed = lanes.shape[1] / config.window_seconds
    alpha = round(config.opacity * 255)
    if falling:
        base[line:] = (210, 222, 242, alpha)
    keys = {}
    for pitch in range(low, high + 1):
        row = round((pitch - low) * step)
        end = max(row + 1, round((pitch + 1 - low) * step))
        black = pitch % 12 in _BLACK
        if config.show_grid:
            if black:
                lanes[row:end] = (9, 12, 25, round(alpha * .24))
            if pitch % 12 == 0:
                lanes[row] = (158, 175, 218, round(alpha * .4))
        if falling:
            if not black:
                edge = round(row - step / 2) if (pitch - 1) % 12 in _BLACK else row
                if edge > 0:
                    base[line:, edge - 1:edge] = (37, 43, 65, alpha)
            bottom = round(line + (height - line) * .66) if black else height
            keys[pitch] = (slice(line, bottom), slice(row, max(row + 1, end - 1)))
            base[keys[pitch]] = (*((35, 39, 57) if black else (210, 222, 242)), alpha)
    notes = iter(sorted(clip.notes, key=lambda n: n.start))
    pending = next(notes, None)
    visible = []
    for index in range(start_frame, stop):
        if cancel and cancel():
            raise InterruptedError('Piano roll cancelled')
        now = index / fps
        left = now - head / speed
        right = left + config.window_seconds
        while pending and pending.start < right * rate:
            if low <= pending.pitch <= high:
                visible.append(pending)
            pending = next(notes, None)
        visible = [n for n in visible if n.end > left * rate]
        frame = base.copy()
        lanes = axes(frame)
        for note in visible:
            active = note.start * fps <= index * rate < note.end * fps
            color = _COLORS[note.track_index % len(_COLORS)]
            center = (note.pitch - low + .5) * step
            y = max(0, int(center - step * .36))
            z = max(y + 1, round(center + step * .36))
            x = max(0, int((note.start / rate - left) * speed))
            end = max(x + 1, round((note.end / rate - left) * speed))
            if active:
                lanes[max(0, y-2):z+2, max(0, x-2):end+2] = (*color, alpha // 3)
                if falling:
                    frame[keys[note.pitch]] = (*color, alpha)
                color = tuple(v + (255 - v) // 3 for v in color)
            bar = lanes[y:z, x:end]
            bar[:] = (*color, alpha)
            if min(bar.shape[:2]) > 2:
                bar[[0, -1]] = bar[:, [0, -1]] = (208, 244, 255, alpha)
        lanes[:, head:head + max(1, width // 900)] = (241, 248, 255, alpha)
        if curve is not None:
            _ribbon(lanes, curve, left, speed, low, step, alpha)
        if not transparent:
            frame[..., 3] = 255
        yield frame


def render_pianoroll_overlay(stage_dir, clip, config, *, preset, fps=30, width=1920, height=1080,
                             pitch_curve=None, ffmpeg_path=None, progress=None, cancel=None):
    options = dict(width=width, height=height, fps=fps, cancel=cancel)
    frames = pianoroll_frames(clip, config, pitch_curve=pitch_curve, **options)
    result = render_rgba_stream_overlay(stage_dir, frames, name_stem='PianoRoll', preset=preset,
                                        duration_seconds=clip.clock.duration_frames / clip.clock.sample_rate,
                                        ffmpeg_path=ffmpeg_path, progress=progress, **options)
    return dict(result, role='pianoroll_overlay')


def render_pianoroll_pv(image_path, audio_path, output_path, *, config=None, ir=None, job_dir=None,
                        lyrics_source=None, score_path=None, **options):
    config = config or PianoRollConfig()
    root = job_dir or Path(audio_path or score_path or output_path).parent
    ir = ir or build_song_choreography(root, mix_audio_path=audio_path, lyrics_source=lyrics_source,
                                       score_path=score_path)
    end = options.get('end_frame')
    clip = slice_choreography_range(ir, options.get('start_frame') or 0,
                                    ir.clock.duration_frames if end is None else end)
    curve = load_aligned_pitch_curve(root, clip) if config.show_f0 else None

    def frames(width, height, fps, offset, count, ffmpeg):
        return pianoroll_frames(clip, config, width=width, height=height, fps=fps, pitch_curve=curve,
                                start_frame=offset, end_frame=offset + count, cancel=options.get('cancel'))

    return render_still_pv(image_path, audio_path, output_path, piano_frames=frames,
                           silent_clock=ir.clock if audio_path is None else None, **options)


def render_pianoroll_preview_frame(image_path, audio_path, output_png, **options):
    return Path(render_pianoroll_pv(image_path, audio_path, output_png, preview_kind='frame', **options)['output'])


def render_pianoroll_preview_clip(image_path, audio_path, output_mp4, **options):
    return Path(render_pianoroll_pv(image_path, audio_path, output_mp4, preview_kind='clip', **options)['output'])
