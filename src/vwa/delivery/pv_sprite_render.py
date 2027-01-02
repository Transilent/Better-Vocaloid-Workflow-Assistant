"""Wrap the bundled FFmpeg decoder and still-PV chain with a bounded straight-RGBA stream."""
from pathlib import Path
import subprocess

import numpy as np

from vwa.app.common import load_config
from vwa.delivery.choreography_sources import build_song_choreography
from vwa.delivery.handoff_alpha import render_rgba_stream_overlay
from vwa.delivery.pv_sections import slice_choreography_range
from vwa.delivery.pv_sprite import build_sprite_plan
from vwa.delivery.pv_still import probe_audio_clock, probe_sample_clock, render_still_pv


def _decode(path, ffmpeg, width, height):
    filters = (f'scale={width}:{height}:force_original_aspect_ratio=decrease,format=rgba,'
               f'pad={width}:{height}:(ow-iw)/2:oh-ih:color=black@0')
    data = subprocess.check_output(
        [ffmpeg, '-nostdin', '-v', 'error', '-i', str(path), '-vf', filters,
         '-frames:v', '1', '-pix_fmt', 'rgba', '-f', 'rawvideo', 'pipe:1'],
        timeout=60, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4)


def compose_sprite_frame(canvas_rgba, sprite_rgba, *, flip_x, scale, offset_y, anchor_y):
    """Composite in place, sampling only visible pixels. Keep RGB straight even at soft edges."""
    h, w = canvas_rgba.shape[:2]
    sh, sw = sprite_rgba.shape[:2]
    rw, rh = round(sw * scale), round(sh * scale)
    x, y = (w - rw) // 2, round(anchor_y * h + offset_y) - rh
    left, top = max(0, x), max(0, y)
    right, bottom = min(w, x + rw), min(h, y + rh)
    if left >= right or top >= bottom:
        return canvas_rgba
    src = sprite_rgba[:, ::-1] if flip_x else sprite_rgba
    if (rw, rh) == (sw, sh):
        src = src[top-y:bottom-y, left-x:right-x]
    else:
        cols = ((np.arange(left, right) - x + .5) * sw / rw).astype(int)
        rows = ((np.arange(top, bottom) - y + .5) * sh / rh).astype(int)
        src = src[rows[:, None], cols]
    dst = canvas_rgba[top:bottom, left:right]
    if not dst[..., 3].any():
        dst[:] = src
    else:
        a = src[..., 3:].astype(np.float32) / 255
        b = dst[..., 3:] * ((1 - a) / 255)
        rgb = (src[..., :3] * a + dst[..., :3] * b) / np.maximum(a + b, 1e-8)
        dst[..., :3] = np.rint(rgb)
        dst[..., 3:] = np.rint((a + b) * 255)
    return canvas_rgba


def sprite_frames(clip, config, *, width, height, fps, ffmpeg_path, cancel=None, **plan_options):
    images = config.images()
    if 'closed' not in images or not 0 < config.scale_ratio <= 1:
        raise ValueError('A base sprite and valid scale are required')
    size = max(1, round(min(width, height) * config.scale_ratio))
    decoded = {}
    for path in dict.fromkeys(images.values()):
        if cancel and cancel():
            raise InterruptedError('Sprite decode cancelled')
        decoded[path] = _decode(path, ffmpeg_path, size, size)
    events = build_sprite_plan(clip, config, fps=fps, **plan_options)
    for event in events:
        state = 'blink' if event.state == 'open_blink' else event.state
        canvas = np.zeros((height, width, 4), dtype=np.uint8)
        yield compose_sprite_frame(canvas, decoded[images[state]], flip_x=event.flip_x, scale=event.scale,
                                   offset_y=event.offset_y * height / 1080, anchor_y=config.anchor_y)


def render_sprite_overlay(stage_dir, clip, sprite_config, *, preset, fps=30, width=1920, height=1080,
                          ffmpeg_path=None, cancel=None, progress=None, **plan_options):
    options = dict(width=width, height=height, fps=fps, ffmpeg_path=str(ffmpeg_path or load_config()['ffmpeg']),
                   cancel=cancel)
    frames = sprite_frames(clip, sprite_config, **options, **plan_options)
    return render_rgba_stream_overlay(stage_dir, frames, preset=preset, progress=progress,
                                      duration_seconds=clip.clock.duration_frames / clip.clock.sample_rate, **options)


def aligned_vocal(stems, clock):
    """Accept a vocal stem whose duration aligns with the mix clock, even across 44.1k/48k rates."""
    if not stems or clock.sample_rate <= 0 or clock.duration_frames <= 0:
        return None
    source = stems.get('vocals') or stems.get('lead')
    if not source:
        return None
    stem_path = Path(source)
    probed = probe_sample_clock(stem_path) or probe_audio_clock(stem_path)
    if not probed or probed[0] <= 0 or probed[1] <= 0:
        return None
    mix_dur = clock.duration_frames / clock.sample_rate
    stem_dur = probed[1] / probed[0]
    tolerance = min(0.5, max(0.02, 0.05 * mix_dur))
    if abs(stem_dur - mix_dur) <= tolerance:
        return source
    return None


def render_sprite_pv(image_path, audio_path, output_path, *, sprite_config, ir=None, job_dir=None,
                     lyrics_source=None, vocal_audio_path=None, **options):
    """Use one range-relative animation clock for the frame, clip and final PV."""
    ir = ir or build_song_choreography(job_dir or Path(audio_path).parent, mix_audio_path=audio_path,
                                       lyrics_source=lyrics_source)
    start = options.get('start_frame') or 0
    clip = slice_choreography_range(ir, start, options.get('end_frame') or ir.clock.duration_frames)
    if not vocal_audio_path and job_dir and not (clip.notes or clip.vocal_activity):
        from vwa.state.project_state import read_project, resolve_paths
        stems = resolve_paths(job_dir, read_project(job_dir)).get('preparation', {}).get('stems', {})
        vocal_audio_path = aligned_vocal(stems, ir.clock)

    def frames(width, height, fps, offset, count, ffmpeg):
        return sprite_frames(clip, sprite_config, width=width, height=height, fps=fps, ffmpeg_path=ffmpeg,
                             start_frame=offset, end_frame=offset + count, audio_offset_samples=start,
                             vocal_audio_path=vocal_audio_path, mix_audio_path=audio_path, cancel=options.get('cancel'))

    return render_still_pv(image_path, audio_path, output_path, sprite_frames=frames, **options)


def render_sprite_preview_frame(image_path, audio_path, output_png, **options):
    return Path(render_sprite_pv(image_path, audio_path, output_png, preview_kind='frame', **options)['output'])


def render_sprite_preview_clip(image_path, audio_path, output_mp4, **options):
    return Path(render_sprite_pv(image_path, audio_path, output_mp4, preview_kind='clip', **options)['output'])
