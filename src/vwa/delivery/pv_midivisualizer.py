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
                                  transparent=True, config_path=None, ffmpeg_path=None, cancel=None) -> dict:
    from vwa.app.common import load_config
    from vwa.delivery.handoff_alpha import _verify

    if not exe_path or not Path(exe_path).is_file():
        raise FileNotFoundError('Select a local MIDIVisualizer executable.')
    stage = Path(stage_dir).resolve()
    stage.mkdir(parents=True, exist_ok=True)
    target = stage / 'overlays/png'
    if any(target.glob('MidiVis_*.png')):
        raise FileExistsError('Use an empty MIDIVisualizer staging directory')

    def check():
        if cancel and cancel():
            raise InterruptedError('MIDIVisualizer cancelled')

    check()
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
        result = _verify(str(ffmpeg_path or load_config()['ffmpeg']), temp / name, name, 'png_sequence',
                         fps, count / fps, count, cancel)
        check()
        target.mkdir(parents=True, exist_ok=True)
        for i in range(count):
            (temp / (name % i)).rename(stage / (name % i))
        return dict(result, role='midivisualizer_overlay')
