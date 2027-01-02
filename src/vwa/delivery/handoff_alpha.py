"""Silent straight-alpha lyric and sprite overlays using bundled FFmpeg and libass."""
import json
import math
import re
from pathlib import Path
import subprocess

from vwa.app.common import load_config
from vwa.app.vwa_io import resilient_tempdir
from vwa.delivery.pv_still import _escape_ffmpeg_filter_path, _run_ffmpeg_progress, rgba_input, run_rgba_stream

_OUTPUTS = {'prores_4444': 'overlays/Lyrics-4444.mov', 'png_sequence': 'overlays/png/Lyrics_%06d.png'}
SUPPORTED_ALPHA_FPS = (24, 25, 30, 60)


def _frames(duration_seconds, preset, fps):
    if preset not in _OUTPUTS or fps not in SUPPORTED_ALPHA_FPS or duration_seconds <= 0:
        raise ValueError('Invalid alpha overlay settings')
    return math.ceil(round(duration_seconds * fps, 9))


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
    return _encode_command(ffmpeg_path, ['-f', 'lavfi', '-i', source], filters, output_path, preset, count)


def _encode_command(ffmpeg_path, inputs, filters, output_path, preset, count):
    if preset == 'prores_4444':
        filters += ',scale=out_color_matrix=bt709,format=yuva444p10le'
        codec = ['-c:v', 'prores_ks', '-profile:v', '4', '-vendor', 'apl0', '-alpha_bits', '16',
                 '-pix_fmt', 'yuva444p10le', '-color_primaries', 'bt709', '-color_trc', 'bt709',
                 '-colorspace', 'bt709', '-thread_type', 'slice', '-threads', '8']
    else:
        codec = ['-c:v', 'png', '-threads', '4', '-pix_fmt', 'rgba', '-start_number', '0']
    return [str(ffmpeg_path), '-nostdin', '-v', 'error', *inputs, '-vf', filters,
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
    return _verify(ffmpeg, output, name, preset, fps, duration_seconds, count, cancel)


def render_rgba_stream_overlay(stage_dir, frame_iter, *, name_stem='Sprite', duration_seconds, preset,
                               fps=30, width=1920, height=1080, ffmpeg_path=None, progress=None, cancel=None):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', name_stem):
        raise ValueError('Invalid overlay name')
    count = _frames(duration_seconds, preset, fps)
    ffmpeg = str(ffmpeg_path or load_config()['ffmpeg'])
    name = _OUTPUTS[preset].replace('Lyrics', name_stem)
    output = Path(stage_dir) / name
    output.parent.mkdir(parents=True, exist_ok=True)
    cmd = _encode_command(ffmpeg, rgba_input(width, height, fps), 'format=rgba', output, preset, count)
    run_rgba_stream(cmd, frame_iter, width=width, height=height, fps=fps, count=count,
                    progress=progress, cancel=cancel, phase='overlay')
    return dict(_verify(ffmpeg, output, name, preset, fps, duration_seconds, count, cancel), role='sprite_overlay')


def _verify(ffmpeg, output, name, preset, fps, duration_seconds, count, cancel):
    sequence = preset == 'png_sequence'
    if cancel and cancel():
        raise InterruptedError('Overlay cancelled')
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    if sequence:
        first_frame = Path(str(output) % 0)
        last_frame = Path(str(output) % (count - 1))
        if not first_frame.is_file() or not last_frame.is_file():
            raise ValueError('Incomplete alpha overlay')
        prefix = Path(str(output)).name.split('%', 1)[0]
        actual = sum(1 for p in first_frame.parent.glob(f'{prefix}*.png') if p.is_file())
        if actual < count:
            raise ValueError('Incomplete alpha overlay')
        probe_target = first_frame
    else:
        out_path = Path(output)
        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ValueError('Incomplete alpha overlay')
        ffprobe = Path(ffmpeg).with_name('ffprobe.exe' if Path(ffmpeg).suffix.lower() == '.exe' else 'ffprobe')
        if ffprobe.is_file():
            probe = subprocess.run(
                [str(ffprobe), '-v', 'error', '-select_streams', 'v:0',
                 '-show_entries', 'stream=pix_fmt,nb_frames,duration', '-of', 'json', str(out_path)],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=30, creationflags=creationflags,
            )
            if probe.returncode == 0 and probe.stdout.strip():
                try:
                    streams = json.loads(probe.stdout).get('streams') or []
                    if streams:
                        pix_fmt = str(streams[0].get('pix_fmt') or '').lower()
                        if pix_fmt and 'a' not in pix_fmt:
                            raise ValueError('Alpha overlay missing alpha channel')
                        raw_nb = streams[0].get('nb_frames')
                        if raw_nb and str(raw_nb).isdigit() and int(raw_nb) != count:
                            raise ValueError('Incomplete alpha overlay')
                except json.JSONDecodeError:
                    pass
        probe_target = out_path
    if cancel and cancel():
        raise InterruptedError('Overlay cancelled')
    # Fast 1-frame alphaextract check confirms an alpha plane without decoding every frame.
    subprocess.run(
        [ffmpeg, '-nostdin', '-v', 'error', '-i', str(probe_target),
         '-vf', 'alphaextract', '-frames:v', '1', '-f', 'null', '-'],
        capture_output=True, check=True, timeout=30, creationflags=creationflags,
    )
    return dict(path=name % 0 if sequence else name, preset=preset, frame_count=count,
                alpha_mode='straight', source_alpha_bits=8, encoded_alpha_bits=8 if sequence else 16,
                color_primaries='bt709', frame_rate=dict(num=fps, den=1), audio=False)
