"""Fast native Still-Image / Illustration PV renderer using bundled FFmpeg (GPU/CPU) + optional ASS & waveform."""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable
from uuid import uuid4

from vwa.app.common import atomic_json, load_config
from vwa.app.vwa_io import cached_file_hash, replace_file, resilient_tempdir
from vwa.delivery.pv_templates import resolve_template_config

ASPECT_DIMENSIONS = {
    '16:9': (1920, 1080),
    '9:16': (1080, 1920),
    '16:9_2k': (2560, 1440),
    '16:9_4k': (3840, 2160),
    '9:16_4k': (2160, 3840),
    '1:1': (1080, 1080),
    '4:3': (1440, 1080),
}
IMAGE_EXTENSIONS = frozenset({'.png', '.jpg', '.jpeg', '.webp', '.bmp'})
# Sample-addressable formats directly readable by libsndfile without FFmpeg decoding.
_SAMPLE_CLOCK_EXTENSIONS = frozenset({'.wav', '.flac', '.ogg'})
_AAC_SAMPLE_RATES = frozenset({8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000})


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape a Windows or POSIX file path for FFmpeg libass/filter options."""
    posix = path.resolve().as_posix()
    posix = posix.replace('\\', '/').replace(':', r'\:').replace("'", r"\'")
    return posix


@lru_cache(maxsize=4)
def detect_h264_encoder(ffmpeg_path: str) -> tuple[str, list[str]]:
    """Probe bundled FFmpeg for the fastest working H.264 encoder, falling back to libx264."""
    candidates = [
        ('h264_nvenc', ['-c:v', 'h264_nvenc', '-preset', 'p4', '-cq', '20', '-pix_fmt', 'yuv420p']),
        ('h264_amf', ['-c:v', 'h264_amf', '-quality', 'balanced', '-rc', 'cqp', '-qp_i', '20', '-qp_p', '20', '-pix_fmt', 'yuv420p']),
        ('h264_qsv', ['-c:v', 'h264_qsv', '-preset', 'faster', '-global_quality', '21', '-pix_fmt', 'yuv420p']),
    ]
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    for name, flags in candidates:
        cmd = [
            ffmpeg_path, '-nostdin', '-hide_banner', '-loglevel', 'error',
            '-f', 'lavfi', '-i', 'color=c=black:s=256x144:r=24:d=0.1',
            *flags, '-f', 'null', '-',
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=8, creationflags=creationflags)
            if proc.returncode == 0:
                return name, flags
        except (OSError, subprocess.SubprocessError):
            continue
    return 'libx264', ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '19', '-pix_fmt', 'yuv420p']


def probe_sample_clock(audio_path: Path) -> tuple[int, int] | None:
    """Return native sample rate and frame count for sample-addressable media."""
    if audio_path.suffix.lower() in _SAMPLE_CLOCK_EXTENSIONS:
        try:
            import soundfile
            info = soundfile.info(str(audio_path))
            if info.samplerate > 0 and info.frames > 0:
                return info.samplerate, info.frames
        except (ImportError, OSError, RuntimeError, ValueError):
            import wave
            try:
                with wave.open(str(audio_path), 'rb') as stream:
                    return stream.getframerate(), stream.getnframes()
            except (wave.Error, OSError, EOFError):
                return None
    return None


def probe_audio_clock(audio_path: Path, ffmpeg_path: str | None = None) -> tuple[int, int] | None:
    """Return (sample_rate, duration_frames) for any readable audio file, including MP3/M4A/AAC."""
    audio_path = Path(audio_path)
    native = probe_sample_clock(audio_path)
    if native:
        return native
    if not audio_path.is_file():
        return None
    ffmpeg = str(ffmpeg_path or load_config().get('ffmpeg') or '')
    if not ffmpeg:
        return None
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    ffprobe = Path(ffmpeg).with_name('ffprobe.exe' if Path(ffmpeg).suffix.lower() == '.exe' else 'ffprobe')
    if ffprobe.is_file():
        try:
            out = subprocess.check_output(
                [str(ffprobe), '-v', 'error', '-select_streams', 'a:0',
                 '-show_entries', 'stream=sample_rate,duration:format=duration',
                 '-of', 'json', str(audio_path)],
                timeout=20, creationflags=creationflags,
            ).decode('utf-8', errors='replace')
            payload = json.loads(out)
            streams = payload.get('streams') or []
            fmt = payload.get('format') or {}
            rate = int(streams[0].get('sample_rate') or 0) if streams else 0
            raw_dur = (streams[0].get('duration') if streams else None) or fmt.get('duration')
            dur = float(raw_dur) if raw_dur not in (None, 'N/A', '') else 0.0
            if rate > 0 and math.isfinite(dur) and dur > 0:
                return rate, max(1, round(dur * rate))
        except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError):
            pass
    try:
        proc = subprocess.run(
            [ffmpeg, '-nostdin', '-hide_banner', '-i', str(audio_path)],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=20, creationflags=creationflags,
        )
        text = proc.stderr or ''
        m_dur = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', text)
        m_rate = re.search(r'Audio:[^\n]*?\b(\d{4,6})\s*Hz', text)
        if m_dur:
            h, mn, sec = m_dur.groups()
            dur = int(h) * 3600 + int(mn) * 60 + float(sec)
            rate = int(m_rate.group(1)) if m_rate else 48000
            if rate > 0 and dur > 0:
                return rate, max(1, round(dur * rate))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def decode_audio_to_wav(
    source: Path,
    target: Path,
    *,
    sample_rate: int | None = None,
    ffmpeg_path: str | None = None,
    cancel: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    """Decode any FFmpeg-readable audio file to PCM WAV and return its native (sample_rate, frames)."""
    if cancel and cancel():
        raise InterruptedError('音频解码已取消。')
    ffmpeg = str(ffmpeg_path or load_config()['ffmpeg'])
    cmd = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(source), '-vn']
    if sample_rate:
        cmd.extend(['-ar', str(int(sample_rate))])
    cmd.extend(['-c:a', 'pcm_s16le', str(target)])
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=180, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    if cancel and cancel():
        target.unlink(missing_ok=True)
        raise InterruptedError('音频解码已取消。')
    if proc.returncode != 0 or not target.is_file():
        raise RuntimeError(f'无法解码音频文件：{(proc.stderr or "").strip()[-400:]}')
    clock = probe_sample_clock(target)
    if not clock:
        raise RuntimeError('解码后的 WAV 无法读取采样时钟。')
    return clock


def _composite_rgba_streams(bottom_frames, top_frames):
    """Composite two straight-RGBA frame iterators (top alpha-over bottom)."""
    import numpy as np

    for bottom, top in zip(bottom_frames, top_frames):
        b = np.asarray(bottom, dtype=np.uint8)
        t = np.asarray(top, dtype=np.uint8)
        if not t[..., 3].any():
            yield b
            continue
        if not b[..., 3].any():
            yield t
            continue
        out = b.copy()
        ta = t[..., 3:].astype(np.float32) / 255.0
        ba = b[..., 3:].astype(np.float32) / 255.0 * (1.0 - ta)
        oa = ta + ba
        rgb = (t[..., :3].astype(np.float32) * ta + b[..., :3].astype(np.float32) * ba) / np.maximum(oa, 1e-8)
        out[..., :3] = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
        out[..., 3:] = np.clip(np.rint(oa * 255.0), 0, 255).astype(np.uint8)
        yield out


def _verify_still_output(ffmpeg: str, pending: Path, *, frame: bool, silent: bool, cancel=None) -> None:
    """Fast container/stream + 1-frame decode verification (no full-stream CPU -xerror)."""
    if cancel and cancel():
        raise InterruptedError('已取消 PV 导出。')
    if not pending.is_file() or pending.stat().st_size < (24 if frame else 1024):
        raise RuntimeError('成品视频校验失败：输出文件为空或不完整。')
    if frame:
        if pending.read_bytes()[:8] != b'\x89PNG\r\n\x1a\n':
            raise RuntimeError('成品预览图校验失败：非有效 PNG 文件。')
        return
    from vwa.formats.project_io import inspect_video
    info = inspect_video(pending, ffmpeg=ffmpeg, require_audio=not silent)
    if not info.get('duration') or float(info['duration']) <= 0:
        raise RuntimeError('成品视频校验失败：未能读取有效时长。')
    if cancel and cancel():
        raise InterruptedError('已取消 PV 导出。')
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    probe = subprocess.run(
        [ffmpeg, '-nostdin', '-v', 'error', '-i', str(pending),
         '-map', '0:v:0', '-frames:v', '1', '-f', 'null', '-'],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=30, creationflags=creationflags,
    )
    if probe.returncode != 0:
        raise RuntimeError(f'成品视频校验失败：{(probe.stderr or "").strip()[:400]}')


def probe_audio_duration(ffmpeg_path: str, audio_path: Path) -> float:
    """Prefer exact native sample counts, then ffprobe or ffmpeg."""
    clock = probe_sample_clock(Path(audio_path))
    if clock:
        return clock[1] / clock[0]
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    ffprobe = Path(ffmpeg_path).with_name('ffprobe.exe' if Path(ffmpeg_path).suffix.lower() == '.exe' else 'ffprobe')
    if ffprobe.is_file():
        try:
            out = subprocess.check_output(
                [str(ffprobe), '-v', 'error', '-show_entries', 'format=duration',
                 '-of', 'default=noprint_wrappers=1:nokey=1', str(audio_path)],
                timeout=20, creationflags=creationflags,
            ).decode('utf-8', errors='replace').strip()
            val = float(out)
            if val > 0.05:
                return val
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    proc = subprocess.run(
        [ffmpeg_path, '-nostdin', '-hide_banner', '-i', str(audio_path)],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=20, creationflags=creationflags,
    )
    m = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', proc.stderr or '')
    if m:
        h, mn, sec = m.groups()
        val = int(h) * 3600 + int(mn) * 60 + float(sec)
        if val > 0.05:
            return val
    raise ValueError('无法读取音频时长，请确认音频文件完整可读。')


def _run_ffmpeg_progress(
    cmd: list[str],
    *,
    duration: float,
    progress: Callable[[dict[str, Any]], None] | None,
    cancel: Callable[[], bool] | None,
    phase: str,
    label: str,
) -> None:
    import threading
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding='utf-8', errors='replace', creationflags=creationflags,
    )
    stderr_lines: list[str] = []
    assert proc.stdout is not None and proc.stderr is not None

    def _drain_stderr():
        try:
            for chunk in proc.stderr:
                stderr_lines.append(chunk)
        except OSError:
            pass

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()
    try:
        for line in proc.stdout:
            if cancel and cancel():
                proc.kill()
                proc.wait()
                raise InterruptedError('已取消 PV 导出。')
            text = line.strip()
            if text.startswith('out_time_us='):
                try:
                    sec = int(text.split('=', 1)[1]) / 1_000_000.0
                    if progress:
                        progress({
                            'phase': phase,
                            'message': label,
                            'media_seconds': max(0.0, sec),
                            'duration': duration,
                        })
                except ValueError:
                    pass
        proc.wait(timeout=30)
        stderr_thread.join(timeout=5)
    except Exception:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        stderr_thread.join(timeout=2)
        raise
    finally:
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
    if proc.returncode != 0:
        detail = '\n'.join(stderr_lines).strip()
        raise RuntimeError(f'FFmpeg PV 渲染失败：{detail[-600:] if detail else proc.returncode}')


def rgba_input(width, height, fps):
    return ['-thread_queue_size', '1', '-f', 'rawvideo', '-pix_fmt', 'rgba',
            '-s', f'{width}x{height}', '-r', str(fps), '-i', 'pipe:0']


def run_rgba_stream(cmd, frames, *, width, height, fps, count, progress, cancel, phase):
    """A blocking pipe bounds the producer. Keep FFmpeg diagnostics off the pipe."""
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as proc:
        try:
            iterator = iter(frames)
            for i in range(count):
                if cancel and cancel():
                    raise InterruptedError('RGBA render cancelled')
                frame = next(iterator, None)
                if frame is None:
                    raise ValueError('Incomplete RGBA stream')
                data = memoryview(frame)
                if (data.nbytes != width * height * 4 or data.format != 'B'
                        or data.shape not in ((height, width, 4), (data.nbytes,))):
                    raise ValueError('Invalid RGBA frame')
                proc.stdin.write(data if data.c_contiguous else data.tobytes())
                if progress and (i % max(1, fps // 5) == 0 or i + 1 == count):
                    progress(dict(phase=phase, message='RGBA', media_seconds=(i + 1) / fps,
                                  duration=count / fps))
            proc.stdin.close()
            proc.wait(timeout=90)
        except BrokenPipeError:
            proc.kill()
            proc.wait()
            if not proc.returncode:
                raise RuntimeError('FFmpeg closed the RGBA input early')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if proc.returncode:
            errors.seek(max(0, errors.tell() - 1000))
            detail = errors.read().decode('utf8', 'replace').strip()
            raise RuntimeError(f'FFmpeg RGBA render failed: {detail or proc.returncode}')


def build_still_filter_graph(*, width=1920, height=1080, duration=1., fps=30, audio_visual='none',
                             start_frame=None, end_frame=None, subtle_zoom=False, ass_file=None,
                             offset_frames=0, frame_count=None, sprite=False, clips=False, silent=False):
    target_fps = int(fps)
    if target_fps <= 0:
        raise ValueError('Invalid frame rate')
    audio = '[1:a]'
    if start_frame is not None or end_frame is not None:
        if start_frame is None or end_frame is None or not 0 <= start_frame < end_frame:
            raise ValueError('Invalid frame range')
        audio += f'atrim=start_sample={start_frame}:end_sample={end_frame},asetpts=PTS-STARTPTS,'
    audio += 'anull[a_out]' if audio_visual == 'none' else 'asplit=2[a_out][a_vis]'
    count = frame_count or max(1, math.ceil(duration * target_fps))
    if clips:
        # MP4 time bases differ from the video frame clock used by the ASS offset below.
        filters = [f'[0:v]settb=1/{target_fps},setpts=N[still]']
    else:
        filters: list[str] = [
            f'[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},'
            f'boxblur=24:4,eq=brightness=-0.12:saturation=0.85[bg]',
            f'[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease[fg]',
            '[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[base]',
        ]
        # Composite the static artwork once, then repeat it before any animated filters.
        filters.append(f'[base]loop=loop={count - 1}:size=1:start=0,setpts=N/({target_fps}*TB)[still]')
    cur = '[still]'
    if subtle_zoom:
        total_frames = max(2, int(round(duration * target_fps)))
        filters.append(
            f"{cur}zoompan=z='1+0.05*((on+{offset_frames})/{total_frames})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d=1:s={width}x{height}:fps={target_fps}[zoomed]"
        )
        cur = '[zoomed]'

    if sprite:
        filters.append(f'{cur}[{1 if silent else 2}:v]overlay=alpha=straight:shortest=1[character]')
        cur = '[character]'
    if not silent:
        filters.insert(0, audio)
    if audio_visual != 'none':
        visual = {'waveform': 'showwaves', 'spectrum': 'showfreqs'}[audio_visual]
        mode = 'cline' if visual == 'showwaves' else 'bar'
        w, h = int(width * .72), int(height * .055)
        y = int(height * (.81 if height > width else .93))
        filters.append(f'[a_vis]{visual}=s={w}x{h}:mode={mode}:colors=0xFFFFFF@0.68:rate={target_fps},'
                       # Bound the visual branch too. Otherwise FFmpeg can keep buffering at EOF.
                       f'format=rgba,fps={target_fps},trim=start_frame={offset_frames}:end_frame={offset_frames + count},'
                       'setpts=PTS-STARTPTS[wave]')
        filters.append(f'{cur}[wave]overlay=(W-w)/2:{y}:eof_action=pass[waved]')
        cur = '[waved]'
    if ass_file is not None:
        escaped = _escape_ffmpeg_filter_path(Path(ass_file))
        filters.append(f"{cur}setpts=PTS+{offset_frames},ass='{escaped}',setpts=PTS-STARTPTS[subbed]")
        cur = '[subbed]'
    if offset_frames and not silent:
        filters[0] = audio.replace('[a_out]', '[full_audio]')
        filters.append(f'[full_audio]atrim=start={offset_frames / target_fps},asetpts=PTS-STARTPTS[a_out]')
    filters.append(f'{cur}null[v_out]')
    return ';'.join(filters)


def render_still_pv(
    image_path: str | Path | None,
    audio_path: str | Path | None,
    output_path: str | Path,
    *,
    aspect: str = '16:9',
    ass_text: str | None = None,
    subtle_zoom: bool = False,
    spectrum_bar: bool = False,
    template: str = 'classic',
    audio_visual: str | None = None,
    start_frame: int | None = None,
    end_frame: int | None = None,
    sample_rate: int | None = None,
    fps: int = 30,
    sprite_frames=None,
    piano_frames=None,
    silent_clock=None,
    clip_input=None,
    preview_kind: str | None = None,
    timestamp_seconds: float = 0.0,
    ffmpeg_path: str | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Render a polished 1080p still-image PV MP4 with blurred backdrop, optional ASS lyrics & waveform."""
    img = Path(image_path).expanduser().resolve() if image_path else None
    silent = silent_clock is not None and piano_frames is not None and audio_path is None
    aud = None if silent else Path(audio_path).expanduser().resolve()
    if piano_frames is not None and sprite_frames is not None:
        def stream(w, h, r, off, cnt, ff):
            return _composite_rgba_streams(
                piano_frames(w, h, r, off, cnt, ff),
                sprite_frames(w, h, r, off, cnt, ff),
            )
    else:
        stream = piano_frames or sprite_frames
    out = Path(output_path).expanduser().resolve()
    if ((img is None and stream is None and clip_input is None) or
            (img and (not img.is_file() or img.suffix.lower() not in IMAGE_EXTENSIONS))):
        raise ValueError('请选择有效的 PNG / JPG / WebP 曲绘图片。')
    if not silent and not aud.is_file():
        raise ValueError('请选择有效的成品混音音频文件。')
    if aspect not in ASPECT_DIMENSIONS:
        raise ValueError('画幅仅支持已定义的输出比例。')

    if silent:
        audio_visual = 'none'
    if audio_visual is None:
        audio_visual = 'waveform' if spectrum_bar else 'none'
    aspect = resolve_template_config(template, aspect=aspect, audio_visual=audio_visual)['aspect']
    width, height = ASPECT_DIMENSIONS[aspect]
    ffmpeg = str(ffmpeg_path or load_config()['ffmpeg'])
    needs_decode_for_range = False
    if silent or start_frame is not None or end_frame is not None:
        native = (silent_clock.sample_rate, silent_clock.duration_frames) if silent else probe_sample_clock(aud)
        if not native and not silent:
            native = probe_audio_clock(aud, ffmpeg)
            needs_decode_for_range = native is not None
        if not native or sample_rate not in (None, native[0]):
            raise ValueError('A matching native audio clock is required')
        sample_rate, length = native
        start_frame = 0 if start_frame is None else start_frame
        end_frame = length if end_frame is None else end_frame
        if not 0 <= start_frame < end_frame <= length:
            raise ValueError('Invalid clip range')
        duration = (end_frame - start_frame) / sample_rate
    else:
        duration = probe_audio_duration(ffmpeg, aud)
        if sample_rate is None and aud is not None:
            probed_clock = probe_audio_clock(aud, ffmpeg)
            if probed_clock:
                sample_rate = probed_clock[0]

    from vwa.state.storage import require_free_space
    out.parent.mkdir(parents=True, exist_ok=True)
    if preview_kind == 'frame':
        needed_space = 32 * 1024**2
    elif preview_kind == 'clip':
        needed_space = 64 * 1024**2
    else:
        needed_space = max(256 * 1024**2, (aud.stat().st_size if aud else 0) * 2 + 128 * 1024**2)
    require_free_space(out.parent, needed_space, '生成一图流 PV')

    frame = preview_kind == 'frame'
    encoder_name, encoder_flags = ('png', ['-c:v', 'png']) if frame else detect_h264_encoder(ffmpeg)
    # Use static low input fps when no zoom/spectrum/subtitles; full fps when animated/subtitled
    animated = bool(clip_input or stream or subtle_zoom or audio_visual != 'none' or ass_text)
    target_fps = int(fps) if animated else 24

    full_duration = duration
    offset = 0
    if preview_kind:
        start = max(0., timestamp_seconds)
        if not frame:
            start = min(max(0., start - 1.), max(0., duration - 5.))
        offset = min(int(start * target_fps), math.ceil(duration * target_fps) - 1)
        duration = min(duration - offset / target_fps, 1 / target_fps if frame else 5.)

    pending = out.with_name(f'.{out.stem}.{uuid4().hex[:8]}.pending.' + ('png' if frame else 'mp4'))

    with resilient_tempdir(prefix='vwa-still-pv-') as tmp:
        effective_aud = aud
        if needs_decode_for_range and aud is not None:
            decoded_wav = tmp / 'mix.wav'
            dec_rate, dec_len = decode_audio_to_wav(
                aud, decoded_wav, sample_rate=sample_rate, ffmpeg_path=ffmpeg, cancel=cancel,
            )
            effective_aud = decoded_wav
            sample_rate = dec_rate
            if end_frame is not None and end_frame > dec_len:
                end_frame = dec_len
            if start_frame is not None and start_frame >= end_frame:
                raise ValueError('Invalid clip range')
            full_duration = (end_frame - start_frame) / sample_rate
            if not preview_kind:
                duration = full_duration
        # Copy image & optional ASS into ASCII temp dir so FFmpeg libass never hits CJK/quote path bugs
        if img:
            tmp_img = tmp / f'cover{img.suffix.lower()}'
            shutil.copyfile(img, tmp_img)
            background = ['-framerate', str(target_fps), '-i', str(tmp_img)]
        else:
            background = ['-f', 'lavfi', '-i', f'color=c=0x181820:s={width}x{height}:r={target_fps}:d=0.01']
        ass_file: Path | None = None
        if ass_text and ass_text.strip():
            ass_file = tmp / 'lyrics.ass'
            ass_file.write_text(ass_text, encoding='utf-8')

        count = 1 if frame else math.ceil(round(duration * target_fps, 9))
        if clip_input:
            background = clip_input(tmp, width, height, target_fps, offset, count, ffmpeg)
        filter_graph = build_still_filter_graph(
            width=width, height=height, duration=full_duration, fps=target_fps, audio_visual=audio_visual,
            offset_frames=offset, frame_count=count, sprite=stream is not None, clips=bool(clip_input), silent=silent,
            start_frame=start_frame, end_frame=end_frame, subtle_zoom=subtle_zoom, ass_file=ass_file)
        if frame and not silent:
            filter_graph += ';[a_out]anullsink'
        out_ar = sample_rate if sample_rate in _AAC_SAMPLE_RATES else 48000
        output_flags = ['-frames:v', '1', '-an', '-update', '1'] if frame else [
            '-map', '[a_out]', '-r', str(target_fps), '-c:a', 'aac', '-b:a', '320k',
            '-ar', str(out_ar), '-t', f'{duration:.6f}', '-shortest', '-movflags', '+faststart']
        if silent and not frame:
            output_flags = ['-an', '-frames:v', str(count), '-r', str(target_fps), '-movflags', '+faststart']
        cmd = [
            ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
            '-filter_complex_threads', '4', *background, *([] if silent else ['-i', str(effective_aud)]),
            *(rgba_input(width, height, target_fps) if stream else []),
            '-filter_complex', filter_graph,
            '-map', '[v_out]', *encoder_flags, *output_flags,
            '-progress', 'pipe:1',
            str(pending),
        ]
        try:
            if stream:
                frames = stream(width, height, target_fps, offset, count, ffmpeg)
                run_rgba_stream(cmd, frames, width=width, height=height, fps=target_fps, count=count,
                                progress=progress, cancel=cancel, phase='muxing')
            else:
                _run_ffmpeg_progress(
                    cmd, duration=duration, progress=progress, cancel=cancel,
                    phase='muxing', label=f'正在渲染一图流 PV（{encoder_name}）…',
                )
            if progress:
                progress({'phase': 'validation', 'message': '正在校验成品 MP4 视频与音轨…', 'media_seconds': duration, 'duration': duration})
            _verify_still_output(ffmpeg, pending, frame=frame, silent=silent, cancel=cancel)
            replace_file(pending, out)
        finally:
            pending.unlink(missing_ok=True)

    receipt = {
        'version': 1,
        'video_policy': 'pianoroll_pv' if piano_frames else 'clip_pv' if clip_input else 'sprite_pv' if sprite_frames else 'still_image_pv',
        'output': str(out),
        'sha256': cached_file_hash(out),
        'encoder': encoder_name,
        'aspect': aspect,
        'width': width,
        'height': height,
        'duration_seconds': round(duration, 3),
        'has_subtitles': bool(ass_text and ass_text.strip()),
        'subtle_zoom': bool(subtle_zoom),
        'spectrum_bar': audio_visual != 'none',
        'template': template, 'audio_visual': audio_visual,
        'start_frame': start_frame, 'end_frame': end_frame, 'sample_rate': sample_rate,
    }
    if not preview_kind:
        atomic_json(out.with_suffix('.mixdown.json'), receipt)
    return receipt


def render_still_preview_frame(image_path, audio_path, output_png, *, timestamp_seconds=0.0, aspect='16:9',
                               ass_text=None, template='classic', audio_visual='none', subtle_zoom=False,
                               start_frame=None, end_frame=None, sample_rate=None, ffmpeg_path=None, cancel=None) -> Path:
    """Render a single frame at a range-relative timestamp."""
    receipt = render_still_pv(image_path, audio_path, output_png, preview_kind='frame',
                              timestamp_seconds=timestamp_seconds, aspect=aspect, ass_text=ass_text,
                              template=template, audio_visual=audio_visual, subtle_zoom=subtle_zoom,
                              start_frame=start_frame, end_frame=end_frame, sample_rate=sample_rate,
                              ffmpeg_path=ffmpeg_path, cancel=cancel)
    return Path(receipt['output'])


def render_still_preview_clip(image_path, audio_path, output_mp4, *, timestamp_seconds=0.0, **options) -> Path:
    """Include up to one second of lead-in without running past the selected range."""
    receipt = render_still_pv(image_path, audio_path, output_mp4, preview_kind='clip',
                              timestamp_seconds=timestamp_seconds, **options)
    return Path(receipt['output'])
