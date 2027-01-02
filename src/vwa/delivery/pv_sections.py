"""Clip the mix and its derived tracks on the same half-open timeline."""
from dataclasses import replace
from pathlib import Path

from vwa.delivery.choreography import NoteSpan
from vwa.delivery.timebase import scale_frames
from vwa.formats.lyrics_io import Cue, TimedWord


def _clip(rows, left, right):
    for row in rows:
        start, end = max(left, row.start), min(right, row.end)
        if start < end:
            if isinstance(row, NoteSpan) and row.start < left:
                row = replace(row, carried_over=True)
            yield replace(row, start=start - left, end=end - left)


def _text(line, tokens):
    old = line.words if isinstance(line, Cue) else line.tokens
    if not tokens or len(tokens) == len(old):
        return line.text
    return (' ' if all(t.text.isascii() for t in tokens) else '').join(t.text for t in tokens)


def slice_cues_range(cues, start_sec, end_sec):
    if not 0 <= start_sec < end_sec:
        raise ValueError('Invalid lyric range')
    result = []
    for cue in _clip(cues, start_sec, end_sec):
        words = tuple(_clip(cue.words, start_sec, end_sec))
        result.append(replace(cue, text=_text(cue, words), words=words))
    return result


def slice_choreography_range(ir, start_frame, end_frame):
    clock = ir.clock
    if not 0 <= start_frame < end_frame <= clock.duration_frames:
        raise ValueError('Invalid mix range')
    lyrics = []
    for line in _clip(ir.lyrics, start_frame, end_frame):
        tokens = list(_clip(line.tokens, start_frame, end_frame))
        lyrics.append(replace(line, text=_text(line, tokens), tokens=tokens,
                              timing=line.timing if tokens else 'line'))
    maps = []
    for entry in ir.maps:
        shift = 0
        if entry.to_domain == clock.domain:
            shift -= start_frame
        if entry.from_domain == clock.domain:
            shift += scale_frames(start_frame, entry.scale_num, entry.scale_den)
        maps.append(replace(entry, offset_frames=entry.offset_frames + shift))
    result = replace(ir, clock=replace(clock, duration_frames=end_frame - start_frame,
                                      render_start_frame=clock.render_start_frame + start_frame),
                     maps=maps, lyrics=lyrics,
                     notes=list(_clip(ir.notes, start_frame, end_frame)),
                     vocal_activity=list(_clip(ir.vocal_activity, start_frame, end_frame)),
                     beats=[replace(b, frame=b.frame - start_frame) for b in ir.beats
                            if start_frame <= b.frame < end_frame],
                     sections=list(_clip(ir.sections, start_frame, end_frame)))
    result.validate()
    return result


def choreography_cues(ir):
    rate = ir.clock.sample_rate
    return [Cue(line.start / rate, line.end / rate, line.text,
                tuple(TimedWord(t.start / rate, t.end / rate, t.text) for t in line.tokens))
            for line in ir.lyrics]


def _ffmpeg_mono_blocks(path, rate):
    import subprocess
    import numpy as np
    from vwa.app.common import load_config

    ffmpeg = str(load_config()['ffmpeg'])
    cmd = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
           '-i', str(path), '-vn', '-ac', '1', '-ar', str(int(rate)),
           '-f', 'f32le', 'pipe:1']
    chunk_bytes = int(rate) * 4
    with subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    ) as proc:
        assert proc.stdout is not None
        try:
            while True:
                buf = bytearray()
                while len(buf) < chunk_bytes:
                    part = proc.stdout.read(chunk_bytes - len(buf))
                    if not part:
                        break
                    buf.extend(part)
                if not buf:
                    break
                usable = len(buf) - (len(buf) % 4)
                if usable:
                    yield np.frombuffer(buf[:usable], dtype='<f4')
                if len(buf) < chunk_bytes:
                    break
            proc.wait(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if proc.returncode:
            err = (proc.stderr.read() if proc.stderr else b'').decode('utf-8', 'replace')
            raise RuntimeError(f'无法解码混音音频：{err.strip()[-300:]}')


def _blocks(path, rate):
    import numpy as np
    try:
        import soundfile as sf
    except ImportError:
        import wave
        try:
            with wave.open(str(path), 'rb') as stream:
                if stream.getframerate() == rate:
                    width = stream.getsampwidth()
                    while data := stream.readframes(rate):
                        raw = np.frombuffer(data, dtype='uint8').reshape(-1, width)
                        samples = raw[:, -1].astype(float) - 128 if width == 1 else raw[:, -1].view('int8').astype(float)
                        yield samples.reshape(-1, stream.getnchannels()).mean(axis=1) / 128
                    return
        except (wave.Error, OSError, EOFError):
            pass
        yield from _ffmpeg_mono_blocks(path, rate)
    else:
        try:
            with sf.SoundFile(str(path)) as stream:
                if stream.samplerate == rate:
                    for block in stream.blocks(blocksize=rate, dtype='float32', always_2d=True):
                        yield block.mean(axis=1)
                    return
        except (OSError, RuntimeError, ValueError):
            pass
        yield from _ffmpeg_mono_blocks(path, rate)


def _features(path, rate):
    """One RMS value and a normalized chroma vector per second, with bounded FFT size."""
    import numpy as np

    size = min(rate, 8192)
    hz = np.fft.rfftfreq(size, 1 / rate)
    band = (hz >= 55) & (hz <= 3520)
    pitch = np.rint(12 * np.log2(hz[band] / 440)).astype(int) % 12
    window = np.hanning(size)
    energy, chroma = [], []
    for block in _blocks(path, rate):
        energy.append(np.sqrt(np.mean(block ** 2)))
        spectrum = np.abs(np.fft.rfft(window * np.resize(block, size)))
        bins = np.bincount(pitch, weights=spectrum[band], minlength=12)
        chroma.append(bins / max(1e-8, np.linalg.norm(bins)))
    return np.array(energy) / max(1e-6, max(energy, default=0)), np.array(chroma)


def recommend_clip_ranges(ir, mix_audio_path, *, durations=(15, 30, 60), max_candidates=3):
    import numpy as np

    rate, length = ir.clock.sample_rate, ir.clock.duration_frames
    if not length or max_candidates <= 0:
        return []
    energy, chroma = _features(Path(mix_audio_path), rate)
    if not len(energy):
        return []
    phrases = [(line.start, line.end) for line in ir.lyrics]
    boundaries = {0, length, *(x for pair in phrases for x in pair)}
    ranked = []
    for span in sorted({min(length, round(d * rate)) for d in durations if d > 0}):
        if not span:
            continue
        starts = {x for point in boundaries for x in (point, point - span) if 0 <= x <= length - span}
        starts.update(range(0, length - span + 1, rate * 2))
        for start in starts:
            end = start + span
            a, b = start // rate, (end + rate - 1) // rate
            if a >= len(energy):
                continue
            # Compare the sequence with non-overlapping passages, without an NxN recurrence matrix.
            pattern = chroma[a:b]
            n = len(pattern)
            repeat = 0.
            if len(chroma) >= 2 * n and np.any(pattern):
                scores = sum(np.correlate(x, y, 'valid') for x, y in zip(chroma.T, pattern.T)) / n
                scores[max(0, a - n + 1):b] = 0
                repeat = float(scores.max())
            coverage = min(1., sum(max(0, min(e, end) - max(s, start)) for s, e in phrases) / span)
            cuts = sum(any(s < p < e for s, e in phrases) for p in (start, end))
            score = .39 * float(energy[a:b].mean()) + .22 * repeat + .29 * coverage + .1 - .18 * cuts
            ranked.append(dict(start_frame=start, end_frame=end, start_seconds=start / rate,
                               end_seconds=end / rate, duration_seconds=span / rate,
                               confidence=round(max(0., min(1., score)), 4), label='推荐片段'))
    result = []
    for row in sorted(ranked, key=lambda r: -r['confidence']):
        if any(abs(row['start_seconds'] - r['start_seconds']) < row['duration_seconds'] / 2
               and row['duration_seconds'] == r['duration_seconds'] for r in result):
            continue
        result.append(row)
        if len(result) == max_candidates:
            break
    return result
