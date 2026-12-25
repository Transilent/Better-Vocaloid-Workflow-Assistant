"""Portable video contact sheets without a font or graphics runtime."""
import math
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from vwa.app.common import load_config, resolve_tools
from vwa.app.vwa_io import replace_file
from vwa.delivery.video_mixdown import _probe_audio_duration


def _duration(video, ffmpeg, ffprobe):
    if ffprobe:
        probe = subprocess.run([ffprobe, '-v', 'error', '-show_entries', 'format=duration',
                                '-of', 'default=nw=1:nk=1', str(video)],
                               capture_output=True, text=True, timeout=30,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            duration = float(probe.stdout)
        except ValueError:
            duration = None
        if duration and math.isfinite(duration) and duration > 0:
            return duration
    duration = _probe_audio_duration(str(ffmpeg), video)
    if not duration or duration <= 0:
        raise ValueError('无法读取视频时长。')
    return duration


def build_contact_sheet(video_path, output_path, *, cols=3, rows=2, tile_width=480,
                        timestamps_s=None, ffmpeg=None, ffprobe=None):
    video, output = Path(video_path).resolve(), Path(output_path).absolute()
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    if output.suffix.lower() != '.png' or not video.is_file():
        raise ValueError('请选择视频文件和新的 PNG 文件名。')
    if not all(type(x) is int and x > 0 for x in (cols, rows, tile_width)) or cols * rows > 64 or tile_width > 1920:
        raise ValueError('缩略图尺寸或数量无效。')
    if not ffmpeg:
        configured = resolve_tools(load_config(False)).get('ffmpeg')
        ffmpeg = configured if configured and Path(configured).is_file() else shutil.which('ffmpeg')
        if not ffmpeg:
            from vwa.mixdown.mixdown_ffmpeg import _ffmpeg_executable
            ffmpeg = _ffmpeg_executable()
    sibling = Path(ffmpeg).with_name('ffprobe' + Path(ffmpeg).suffix)
    ffprobe = ffprobe or (str(sibling) if sibling.is_file() else shutil.which('ffprobe'))
    duration = _duration(video, ffmpeg, ffprobe)
    count = cols * rows
    times = (list(timestamps_s) if timestamps_s is not None else
             [duration * (.05 + .9 * i / (count - 1) if count > 1 else .5) for i in range(count)])
    if not 0 < len(times) <= count or any(not 0 <= t < duration for t in times):
        raise ValueError('取帧时间或数量超出范围。')
    output.parent.mkdir(parents=True, exist_ok=True)

    def run(*args):
        result = subprocess.run([str(ffmpeg), '-nostdin', '-v', 'error', '-n', *args],
                                capture_output=True, timeout=120,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode:
            raise RuntimeError(result.stderr.decode('utf-8', 'replace')[-600:])

    with TemporaryDirectory(dir=output.parent, ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        for i, seconds in enumerate(times):
            frame = root / f'{i:03}.png'
            run('-ss', str(seconds), '-i', str(video), '-frames:v', '1', '-vf',
                f'scale={tile_width}:-2', str(frame))
            if not frame.is_file():
                raise ValueError(f'视频在 {seconds:.3f} 秒处没有可用画面。')
        pending = root / 'sheet.png'
        run('-i', str(root / '%03d.png'), '-vf', f'tile={cols}x{rows}:nb_frames={len(times)}',
            '-frames:v', '1', str(pending))
        size = pending.stat().st_size
        output.touch(exist_ok=False)
        try:
            replace_file(pending, output)
        except OSError:
            output.unlink(missing_ok=True)
            raise
    return dict(image_path=str(output), video_path=str(video), cols=cols, rows=rows,
                frame_count=len(times), timestamps_s=times, duration_s=duration, bytes=size)
