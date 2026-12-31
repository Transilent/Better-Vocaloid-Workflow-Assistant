"""Silent straight-alpha lyric overlays using bundled FFmpeg and libass."""
import math
from pathlib import Path
import subprocess

from vwa.app.common import load_config
from vwa.app.vwa_io import resilient_tempdir
from vwa.delivery.pv_still import _escape_ffmpeg_filter_path, _run_ffmpeg_progress

_OUTPUTS = {'prores_4444': 'overlays/Lyrics-4444.mov', 'png_sequence': 'overlays/png/Lyrics_%06d.png'}


def _frames(duration_seconds, preset, fps):
    if preset not in _OUTPUTS or fps not in (30, 60) or duration_seconds <= 0:
        raise ValueError('Invalid alpha overlay settings')
    return math.ceil(duration_seconds * fps)


def estimate_alpha_overlay_bytes(duration_seconds, preset, fps=30):
    """Approximate compressed bytes for two lines of 1080p karaoke, content dependent."""
    if preset == 'none' or not duration_seconds:
        return 0
    return _frames(duration_seconds, preset, fps) * (140000 if preset == 'prores_4444' else 42000)


def build_alpha_overlay_command(ffmpeg_path, ass_path, output_path, *, duration_seconds, preset,
                                fps=30, width=1920, height=1080):
    count = _frames(duration_seconds, preset, fps)
    source = f'color=c=black@0.0:s={width}x{height}:r={fps}:d={duration_seconds},format=rgba'
    # On transparent black libass writes coverage-weighted RGB. Convert once in planar RGB.
    filters = f"ass='{_escape_ffmpeg_filter_path(Path(ass_path))}':alpha=1,format=gbrap,unpremultiply=inplace=1"
    if preset == 'prores_4444':
        filters += ',scale=out_color_matrix=bt709,format=yuva444p10le'
        codec = ['-c:v', 'prores_ks', '-profile:v', '4', '-vendor', 'apl0', '-alpha_bits', '16',
                 '-pix_fmt', 'yuva444p10le', '-color_primaries', 'bt709', '-color_trc', 'bt709',
                 '-colorspace', 'bt709']
    else:
        codec = ['-c:v', 'png', '-pix_fmt', 'rgba', '-start_number', '0']
    return [str(ffmpeg_path), '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', source, '-vf', filters,
            '-frames:v', str(count), '-an', *codec, '-progress', 'pipe:1', str(output_path)]


def render_alpha_overlay(stage_dir, ass_text, *, duration_seconds, preset, fps=30, width=1920,
                         height=1080, ffmpeg_path=None, progress=None, cancel=None):
    count = _frames(duration_seconds, preset, fps)
    ffmpeg = str(ffmpeg_path or load_config()['ffmpeg'])
    name = _OUTPUTS[preset]
    output = Path(stage_dir) / name
    output.parent.mkdir(parents=True, exist_ok=True)
    with resilient_tempdir(prefix='vwa-alpha-') as tmp:
        ass = tmp / 'lyrics.ass'
        ass.write_text(ass_text, encoding='utf-8')
        cmd = build_alpha_overlay_command(ffmpeg, ass, output, duration_seconds=duration_seconds,
                                          preset=preset, fps=fps, width=width, height=height)
        _run_ffmpeg_progress(cmd, duration=duration_seconds, progress=progress, cancel=cancel,
                             phase='overlay', label='Alpha overlay')
    sequence = preset == 'png_sequence'
    if cancel and cancel():
        raise InterruptedError('Overlay cancelled')
    # Decoding through alphaextract rejects video without an alpha plane. Count every frame.
    result = subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-xerror',
                             *(['-framerate', str(fps), '-start_number', '0'] if sequence else []),
                             '-i', str(output), '-vf', 'alphaextract', '-progress', 'pipe:1', '-f', 'null', '-'],
                            capture_output=True, check=True, timeout=max(90, duration_seconds * 4),
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    frames = [int(line[6:]) for line in result.stdout.splitlines() if line.startswith(b'frame=')]
    if not frames or frames[-1] != count:
        raise ValueError('Incomplete alpha overlay')
    return dict(path=name % 0 if sequence else name, preset=preset, frame_count=count,
                alpha_mode='straight', source_alpha_bits=8, encoded_alpha_bits=8 if sequence else 16,
                color_primaries='bt709', frame_rate=dict(num=fps, den=1), audio=False)
