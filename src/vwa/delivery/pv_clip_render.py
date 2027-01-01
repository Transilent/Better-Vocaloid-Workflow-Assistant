"""Wrap FFmpeg concat using silent, independently seekable all-intra sources."""
from dataclasses import replace
from pathlib import Path

from vwa.app.common import load_config
from vwa.delivery.choreography_sources import build_song_choreography
from vwa.delivery.pv_clip_slicer import ClipSliceConfig, build_clip_plan
from vwa.delivery.pv_sections import slice_choreography_range
from vwa.delivery.pv_sprite_render import aligned_vocal
from vwa.delivery.pv_still import _run_ffmpeg_progress, render_still_pv
from vwa.formats.project_io import inspect_video


def probe_clip_duration(path, ffmpeg_path):
    return inspect_video(path, ffmpeg=ffmpeg_path, require_audio=False)['duration']


def probed_sources(sources, ffmpeg_path):
    durations = {}
    result = []
    for source in sources:
        if source.duration_seconds is None:
            if source.path not in durations:
                durations[source.path] = probe_clip_duration(source.path, ffmpeg_path)
            source = replace(source, duration_seconds=durations[source.path])
        result.append(source)
    return result


def _concat(tmp, events, sources, width, height, fps, offset, count, ffmpeg, cancel):
    # Intersect before normalizing. Only the longest consumed prefix of each variant is needed.
    segments, lengths = [], {}

    def segment(key, first, length):
        if length > 0:
            segments.append((key, first, length))
            lengths[key] = max(lengths.get(key, 0), first + length)

    cursor, limit = offset, offset + count
    for event in events:
        if event.start_frame >= limit:
            break
        if event.end_frame <= offset:
            continue
        segment(None, 0, event.start_frame - cursor)
        start, cursor = max(offset, event.start_frame), min(limit, event.end_frame)
        source = sources[event.source_index]
        key = (source.path, event.source_start_seconds, event.flip_x)
        segment(key, start - event.start_frame, cursor - start)
    segment(None, 0, limit - cursor)

    files = {}
    for i, (key, length) in enumerate(lengths.items()):
        if cancel and cancel():
            raise InterruptedError('Clip render cancelled')
        name = files[key] = f'part{i}.mp4'
        if key is None:
            inputs = ['-f', 'lavfi', '-i', f'color=black:s={width}x{height}:r={fps}']
        else:
            path, trim, flip = key
            filters = (f'fps={fps}:round=up,scale={width}:{height}:force_original_aspect_ratio=decrease,'
                       f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,'
                       + ('hflip,' if flip else '') + 'tpad=stop_mode=clone:stop=-1')
            inputs = ['-ss', str(trim), '-threads', '4', '-i', str(Path(path).resolve()), '-vf', filters]
        cmd = [ffmpeg, '-nostdin', '-loglevel', 'error', '-filter_threads', '4', *inputs, '-map', '0:v:0',
               '-an', '-frames:v', str(length), '-c:v', 'libx264', '-threads', '4', '-g', '1', '-preset',
               'ultrafast', '-crf', '13', '-pix_fmt', 'yuv420p', '-progress', 'pipe:1', str(tmp / name)]
        _run_ffmpeg_progress(cmd, duration=length / fps, progress=None, cancel=cancel,
                             phase='normalizing', label='Clips')
    playlist = tmp / 'clips.ffconcat'
    with playlist.open('w', encoding='ascii', newline='\n') as stream:
        for key, first, length in segments:
            # Seek backward inside the first sample and stop between samples to avoid microsecond ties.
            stream.write(f'file {files[key]}\ninpoint {(first + .1) / fps:.6f}\n'
                         f'outpoint {(first + length - .5) / fps:.6f}\nduration {length / fps:.6f}\n')
    return ['-threads', '4', '-f', 'concat', '-i', str(playlist)]


def render_clip_pv(clip_sources, audio_path, output_path, *, clip_config=None, ir=None, job_dir=None,
                   lyrics_source=None, vocal_audio_path=None, **options):
    config = clip_config or ClipSliceConfig()
    if not 1 <= len(clip_sources) <= 4 or config.polyphony_policy == 'split_tracks':
        raise ValueError('Direct preview requires one cut track and one to four sources')
    ffmpeg = str(options.get('ffmpeg_path') or load_config()['ffmpeg'])
    sources = probed_sources(clip_sources, ffmpeg)
    root = job_dir or Path(audio_path).parent
    ir = ir or build_song_choreography(root, mix_audio_path=audio_path, lyrics_source=lyrics_source)
    start = options.get('start_frame') or 0
    end = options.get('end_frame')
    clip = slice_choreography_range(ir, start, ir.clock.duration_frames if end is None else end)
    if not vocal_audio_path and not (clip.notes or clip.vocal_activity):
        from vwa.state.project_state import read_project, resolve_paths
        stems = resolve_paths(root, read_project(root)).get('preparation', {}).get('stems', {})
        vocal_audio_path = aligned_vocal(stems, ir.clock)

    def inputs(tmp, width, height, fps, offset, count, executable):
        events = build_clip_plan(clip, sources, config, fps=fps, vocal_audio_path=vocal_audio_path,
                                 mix_audio_path=audio_path, audio_offset_samples=start)
        return _concat(tmp, events, sources, width, height, fps, offset, count, executable, options.get('cancel'))

    return render_still_pv(None, audio_path, output_path, clip_input=inputs, **options)


def render_clip_preview_frame(clip_sources, audio_path, output_png, **options):
    return Path(render_clip_pv(clip_sources, audio_path, output_png, preview_kind='frame', **options)['output'])


def render_clip_preview_clip(clip_sources, audio_path, output_mp4, **options):
    return Path(render_clip_pv(clip_sources, audio_path, output_mp4, preview_kind='clip', **options)['output'])
