"""Wrap the optional user-installed MIT kosua20/MIDIVisualizer v7.3 PNG CLI.

https://github.com/kosua20/MIDIVisualizer/tree/v7.3#command-line-use
Detection never executes a program supplied by a project.
"""
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

PIANOROLL_ENGINES = ('builtin', 'midivisualizer')


def detect_midivisualizer(configured_path: str = '') -> dict:
    from vwa.delivery.pv_optional_components import midivisualizer_exe

    def candidates():
        yield configured_path
        yield midivisualizer_exe()
        yield shutil.which('MIDIVisualizer')
        for key in ('LOCALAPPDATA', 'ProgramFiles', 'USERPROFILE'):
            if root := os.getenv(key):
                for folder in ('', 'Programs', 'Downloads'):
                    yield Path(root) / folder / 'MIDIVisualizer/MIDIVisualizer.exe'

    for value in candidates():
        if value and Path(value).is_file():
            path = Path(value).resolve()
            version = re.search(r'\bv?(\d+\.\d+(?:\.\d+)?)', str(path.parent), re.I)
            return dict(available=True, path=str(path), version_hint=version[1] if version else '', reason='')
    return dict(available=False, path='', version_hint='', reason='Select a local MIDIVisualizer executable.')


def _delta(value):
    if not 0 <= value <= 0x0fffffff:
        raise ValueError('Invalid MIDI delta')
    encoded = bytearray([value & 127])
    while value >> 7:
        value >>= 7
        encoded.append(128 | (value & 127))
    return encoded[::-1]


def write_notes_midi(notes, sample_rate, output_mid_path, *, tempo_bpm=120.0):
    """Write SMF 1 with a conductor track. Quantize absolute PCM positions only once."""
    if sample_rate <= 0 or not tempo_bpm > 0:
        raise ValueError('Invalid MIDI clock')
    tempo = round(60_000_000 / tempo_bpm)
    if not 1 <= tempo <= 0xffffff:
        raise ValueError('Invalid MIDI tempo')
    ppq = 960
    scale = ppq * 1_000_000 / (sample_rate * tempo)
    tracks = {}
    for note in notes:
        events = tracks.setdefault(note.track_index, [])
        start = round(note.start * scale)
        end = max(start + 1, round(note.end * scale))
        channel = note.channel if note.channel is not None else note.track_index % 16
        events.append((start, 0x90 | channel, note.pitch, max(1, note.velocity if note.velocity is not None else 96)))
        events.append((end, 0x80 | channel, note.pitch, 0))
    output = bytearray(struct.pack('>4sIHHH', b'MThd', 6, 1, len(tracks) + 1, ppq))

    def append_track(data):
        output.extend(struct.pack('>4sI', b'MTrk', len(data) + 4))
        output.extend(data)
        output.extend(b'\x00\xff\x2f\x00')

    append_track(b'\x00\xff\x51\x03' + tempo.to_bytes(3, 'big'))
    for index in sorted(tracks):
        data = bytearray()
        previous = 0
        for tick, status, pitch, velocity in sorted(tracks[index]):
            data.extend(_delta(tick - previous))
            data.extend((status, pitch, velocity))
            previous = tick
        append_track(data)
    path = Path(output_mid_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(output)
    return path


def build_midivisualizer_command(exe_path, midi_path, output_dir, *, width=1920, height=1080, fps=30,
                                 transparent=True, config_path=None) -> list[str]:
    if min(width, height, fps) <= 0 or int(fps) != fps:
        raise ValueError('Invalid MIDIVisualizer dimensions or frame rate')
    alpha = '1' if transparent else '0'
    return [str(exe_path), '--midi', str(midi_path), '--size', str(width), str(height),
            *(['--config', str(config_path)] if config_path else []),
            '--export', str(output_dir), '--format', 'PNG', '--framerate', str(int(fps)),
            '--preroll', '0', '--postroll', '0', '--out-alpha', alpha,
            '--fix-premultiply', alpha, '--hide-window', '1']


def render_midivisualizer_overlay(stage_dir, midi_path, *, exe_path, width=1920, height=1080, fps=30,
                                  transparent=True, config_path=None, preset='png_sequence',
                                  ffmpeg_path=None, cancel=None) -> dict:
    from vwa.app.common import load_config
    from vwa.delivery.handoff_alpha import _encode_command, _verify

    if preset not in ('png_sequence', 'prores_4444'):
        raise ValueError('Invalid MIDIVisualizer overlay preset')
    if not exe_path or not Path(exe_path).is_file():
        raise FileNotFoundError('Select a local MIDIVisualizer executable.')
    stage = Path(stage_dir).resolve()
    stage.mkdir(parents=True, exist_ok=True)
    target = stage / 'overlays/png'
    if preset == 'png_sequence' and any(target.glob('MidiVis_*.png')):
        raise FileExistsError('Use an empty MIDIVisualizer staging directory')

    def check():
        if cancel and cancel():
            raise InterruptedError('MIDIVisualizer cancelled')

    check()
    ffmpeg = str(ffmpeg_path or load_config()['ffmpeg'])
    with tempfile.TemporaryDirectory(dir=stage, ignore_cleanup_errors=True) as folder:
        temp = Path(folder)
        cmd = build_midivisualizer_command(Path(exe_path).resolve(), Path(midi_path).resolve(), temp,
                                            width=width, height=height, fps=fps, transparent=transparent,
                                            config_path=Path(config_path).resolve() if config_path else None)
        hint = 'Check the MIDI file and run MIDIVisualizer on a desktop with OpenGL 3.2 support.'
        with tempfile.TemporaryFile() as log, subprocess.Popen(
                cmd, cwd=temp, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
            try:
                while process.poll() is None:
                    check()
                    try:
                        process.wait(timeout=.2)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            if process.returncode:
                log.seek(max(0, log.tell() - 500))
                raise RuntimeError(f'{hint} {log.read().decode("utf8", "replace")}')
        frames = {}
        for path in temp.glob('*.png'):
            match = re.search(r'(\d+)$', path.stem)
            if match:
                frames[int(match[1])] = path
        if not frames:
            raise RuntimeError('MIDIVisualizer produced no frames. ' + hint)
        count = len(frames)
        if max(frames) - min(frames) + 1 != count:
            raise ValueError('Incomplete MIDIVisualizer sequence')
        name = 'overlays/png/MidiVis_%06d.png'
        (temp / 'overlays/png').mkdir(parents=True)
        for i, index in enumerate(sorted(frames)):
            check()
            path = frames[index]
            with path.open('rb') as stream:
                header = stream.read(24)
            if header[:8] != b'\x89PNG\r\n\x1a\n' or header[16:] != struct.pack('>II', width, height):
                raise ValueError('Invalid MIDIVisualizer PNG or unexpected export resolution')
            path.rename(temp / (name % i))
        if preset == 'prores_4444':
            mov_rel = 'overlays/MidiVis-4444.mov'
            temp_mov = temp / mov_rel
            temp_mov.parent.mkdir(parents=True, exist_ok=True)
            encode_cmd = _encode_command(
                ffmpeg,
                ['-framerate', str(int(fps)), '-start_number', '0', '-i', str(temp / name)],
                'format=rgba', temp_mov, 'prores_4444', count,
            )
            proc = subprocess.run(
                encode_cmd, capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=max(90, int(count / fps * 6)),
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            if proc.returncode != 0 or not temp_mov.is_file():
                raise RuntimeError(f'MIDIVisualizer ProRes encode failed: {(proc.stderr or "").strip()[-500:]}')
            result = _verify(ffmpeg, temp_mov, mov_rel, 'prores_4444', fps, count / fps, count, cancel)
            check()
            dest = stage / mov_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            temp_mov.replace(dest)
            return dict(result, role='midivisualizer_overlay', engine='midivisualizer')
        result = _verify(ffmpeg, temp / name, name, 'png_sequence', fps, count / fps, count, cancel)
        check()
        target.mkdir(parents=True, exist_ok=True)
        for i in range(count):
            (temp / (name % i)).rename(stage / (name % i))
        return dict(result, role='midivisualizer_overlay', engine='midivisualizer')


def _png_sequence_rgba_frames(pattern: Path, *, width: int, height: int, fps: int,
                              offset: int, count: int, total_frames: int,
                              ffmpeg: str, cancel=None):
    frame_bytes = width * height * 4
    blank = bytes(frame_bytes)
    start_idx = max(0, offset)
    available = max(0, min(count, total_frames - start_idx))
    if available > 0:
        cmd = [
            str(ffmpeg), '-nostdin', '-v', 'error',
            '-framerate', str(int(fps)), '-start_number', str(start_idx),
            '-i', str(pattern), '-frames:v', str(available),
            '-pix_fmt', 'rgba', '-f', 'rawvideo', 'pipe:1',
        ]
        with tempfile.TemporaryFile() as errors, subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as proc:
            assert proc.stdout is not None
            try:
                for _ in range(available):
                    if cancel and cancel():
                        raise InterruptedError('MIDIVisualizer compositing cancelled')
                    chunk = bytearray()
                    while len(chunk) < frame_bytes:
                        part = proc.stdout.read(frame_bytes - len(chunk))
                        if not part:
                            break
                        chunk.extend(part)
                    if len(chunk) < frame_bytes:
                        raise RuntimeError('MIDIVisualizer PNG decode ended early')
                    yield memoryview(chunk)
                proc.wait(timeout=30)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            if proc.returncode:
                errors.seek(max(0, errors.tell() - 500))
                raise RuntimeError(f'MIDIVisualizer PNG decode failed: {errors.read().decode("utf8", "replace")}')
    for _ in range(count - available):
        if cancel and cancel():
            raise InterruptedError('MIDIVisualizer compositing cancelled')
        yield blank


def render_midivisualizer_pv(image_path, audio_path, output_path, *, exe_path, config_path=None,
                             ir=None, job_dir=None, lyrics_source=None, score_path=None, **options):
    """Render a still PV composited with a transparent MIDIVisualizer 3D overlay."""
    from vwa.app.common import atomic_json
    from vwa.app.vwa_io import resilient_tempdir
    from vwa.delivery.choreography_sources import build_song_choreography
    from vwa.delivery.pv_sections import slice_choreography_range
    from vwa.delivery.pv_still import ASPECT_DIMENSIONS, render_still_pv
    from vwa.delivery.pv_templates import resolve_template_config

    if not exe_path or not Path(exe_path).is_file():
        raise FileNotFoundError('Select a local MIDIVisualizer executable.')
    root = job_dir or Path(audio_path or score_path or output_path).parent
    ir = ir or build_song_choreography(root, mix_audio_path=audio_path, lyrics_source=lyrics_source,
                                       score_path=score_path)
    end = options.get('end_frame')
    clip = slice_choreography_range(ir, options.get('start_frame') or 0,
                                    ir.clock.duration_frames if end is None else end)
    if not clip.notes:
        raise ValueError('MIDIVisualizer requires MIDI notes in the selected range.')

    template = options.get('template', 'classic')
    aspect = resolve_template_config(template, aspect=options.get('aspect', '16:9'))['aspect']
    width, height = ASPECT_DIMENSIONS[aspect]
    target_fps = int(options.get('fps', 30))

    with resilient_tempdir(prefix='vwa-midivis-pv-') as stage:
        midi_path = write_notes_midi(clip.notes, clip.clock.sample_rate, stage / 'notes.mid')
        overlay = render_midivisualizer_overlay(
            stage, midi_path, exe_path=exe_path, width=width, height=height, fps=target_fps,
            transparent=True, config_path=config_path, preset='png_sequence',
            ffmpeg_path=options.get('ffmpeg_path'), cancel=options.get('cancel'),
        )
        pattern = stage / 'overlays/png/MidiVis_%06d.png'
        total_frames = int(overlay['frame_count'])

        def frames(w, h, fps, offset, count, ffmpeg):
            return _png_sequence_rgba_frames(
                pattern, width=w, height=h, fps=fps, offset=offset, count=count,
                total_frames=total_frames, ffmpeg=ffmpeg, cancel=options.get('cancel'),
            )

        receipt = render_still_pv(
            image_path, audio_path, output_path, piano_frames=frames,
            silent_clock=ir.clock if audio_path is None else None, **options,
        )
    receipt['pianoroll_engine'] = 'midivisualizer'
    if not options.get('preview_kind'):
        atomic_json(Path(receipt['output']).with_suffix('.mixdown.json'), receipt)
    return receipt


def render_midivisualizer_preview_frame(image_path, audio_path, output_png, **options):
    return Path(render_midivisualizer_pv(image_path, audio_path, output_png, preview_kind='frame', **options)['output'])


def render_midivisualizer_preview_clip(image_path, audio_path, output_mp4, **options):
    return Path(render_midivisualizer_pv(image_path, audio_path, output_mp4, preview_kind='clip', **options)['output'])
