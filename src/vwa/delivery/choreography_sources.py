"""Read song artifacts without treating an external mix as a verified render."""
from __future__ import annotations

import json
import math
from pathlib import Path
from zipfile import BadZipFile

from vwa.app.vwa_io import cached_file_hash
from vwa.delivery.choreography import LyricLine, LyricToken, MixClock, SongChoreographyIR, TimeMapEntry
from vwa.delivery.pv_lyrics import choose_lyric_source
from vwa.delivery.pv_still import probe_audio_duration, probe_sample_clock
from vwa.delivery.timebase import map_frame, scale_frames, seconds_to_frames
from vwa.formats.lyrics_io import Cue, TimedWord

_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, RuntimeError, OverflowError, BadZipFile, EOFError)


def _asset(root, path):
    # External files are referenced by portable basename and content identity.
    local = path.relative_to(root) if path.is_relative_to(root) else Path(path.name)
    return {'path': local.as_posix(), 'sha256': cached_file_hash(path)}


def _origin(root, receipt, digest, rate, frames, warnings):
    if receipt is None:
        from vwa.state.project_state import read_project
        try:
            receipt = read_project(root).get('mixdown', {})
        except _READ_ERRORS as exc:
            warnings.append(f'Unreadable mix receipt: {exc}')
            return None
    if not isinstance(receipt, dict):
        warnings.append('Invalid mix receipt.')
        return None
    output = receipt.get('output') or {}
    expected = receipt.get('output_sha256') or (output.get('sha256') if isinstance(output, dict) else None)
    if expected != digest:
        warnings.append('Mix hash mismatch.' if expected else 'No mix hash. Confirm external mix alignment.')
        return None
    timeline = receipt.get('timeline')
    if not isinstance(timeline, dict):
        warnings.append('Mix receipt has no timeline.')
        return None
    begin = timeline.get('render_start_frame')
    if (type(begin) is not int or any(type(timeline[key]) is not int for key in
            ('sample_rate', 'rendered_frames', 'render_end_frame') if key in timeline)
            or timeline.get('sample_rate', rate) != rate
            or timeline.get('rendered_frames', frames) != frames
            or timeline.get('render_end_frame', begin + frames) != begin + frames
            or timeline.get('schema', 'vwa.mix_timeline/v1') != 'vwa.mix_timeline/v1'
            or timeline.get('source_domain', 'mix_graph') != 'mix_graph'):
        warnings.append('Inconsistent mix timeline.')
        return None
    return begin


def _metadata(lead, warnings):
    features = {}
    report = {}
    path = lead / 'report.json'
    if path.is_file():
        try:
            report = json.loads(path.read_bytes())
            if not isinstance(report, dict):
                raise ValueError('expected object')
            tempo = report.get('tempo')
            phrases = report.get('phrases', [])
            analysis = report.get('tempo_analysis', {})
            source = report.get('tempo_source', 'unknown')
            if (type(tempo) not in (float, int) or not math.isfinite(tempo) or tempo <= 0
                    or not isinstance(source, str) or not isinstance(analysis, dict)
                    or not isinstance(phrases, list) or not all(
                        isinstance(p, dict) and 0 <= p['start'] < p['end'] and math.isfinite(p['end'])
                        for p in phrases)):
                raise ValueError('invalid tempo or phrase metadata')
            json.dumps(analysis, allow_nan=False)
            features.update(tempo=tempo, tempo_source=source, tempo_analysis=analysis, phrase_count=len(phrases))
        except _READ_ERRORS as exc:
            warnings.append(f'Invalid report.json: {exc}')
            if not isinstance(report, dict):
                report = {}
    pitch = lead / 'lead.pitch.npz'
    if pitch.is_file():
        try:
            import numpy as np
            from vwa.analysis.pitch_accuracy import load_pitch
            data = load_pitch(pitch)
            size = len(data.midi_pitch)
            if (data.schema not in (1, 2) or not size or data.rms_db is None
                    or not np.isfinite(data.rms_db).all()):
                raise ValueError('unsupported pitch schema or RMS data')
            features['pitch'] = dict(schema=data.schema, time_step=data.time_step_seconds, frames=size,
                                     sha256=data.source_sha256)
        except (*_READ_ERRORS, ImportError, AttributeError) as exc:
            warnings.append(f'Invalid lead.pitch.npz: {exc}')
    return report, features


def _lines(cues, timing, source, language, clock, mapping):
    def frame(seconds):
        return map_frame(seconds_to_frames(seconds, mapping.source_rate), mapping.source_rate,
                         clock.sample_rate, mapping.offset_frames, mapping.scale_num, mapping.scale_den)

    for cue in cues:
        start, end = max(0, frame(cue.start)), min(clock.duration_frames, frame(cue.end))
        if end <= start:
            continue
        tokens = []
        for word in cue.words:
            left, right = max(start, frame(word.start)), min(end, frame(word.end))
            if left < right and word.text.strip():
                tokens.append(LyricToken(left, right, word.text))
        yield LyricLine(start, end, cue.text, timing if tokens else 'line', mapping.id,
                        source, language, tokens=tokens)


def cues_for_rendered_mix(job_dir, mix_audio_path, cues):
    """Apply a hash-verified selection origin to PV subtitles exactly once."""
    if not job_dir or not mix_audio_path or not cues:
        return cues
    from vwa.state.project_state import read_project
    receipt = read_project(job_dir).get('mixdown', {})
    if not isinstance(receipt, dict) or not receipt.get('timeline'):
        return cues
    mix = Path(mix_audio_path)
    native = probe_sample_clock(mix)
    if not native:
        return cues
    rate, frames = native
    begin = _origin(Path(job_dir), receipt, cached_file_hash(mix), rate, frames, [])
    if begin is None:
        return cues
    mapping = TimeMapEntry('score_to_mix', 'score', 'mix_pcm', rate, offset_frames=-begin)
    clock = MixClock(rate, frames, begin)
    return [Cue(line.start / rate, line.end / rate, line.text,
                tuple(TimedWord(w.start / rate, w.end / rate, w.text) for w in line.tokens))
            for line in _lines(cues, 'syllable', 'score', 'und', clock, mapping)]


def build_song_choreography(job_dir, *, mix_audio_path, lyrics_source=None, cover_path=None,
                            video_offset_ms=None, mix_receipt=None) -> SongChoreographyIR:
    root = Path(job_dir).resolve()
    mix = Path(mix_audio_path).resolve()
    warnings = []
    native = probe_sample_clock(mix)
    if native:
        rate, frames = native
    else:
        from vwa.app.common import load_config
        rate = 48000
        frames = seconds_to_frames(probe_audio_duration(str(load_config()['ffmpeg']), mix), rate)
        warnings.append('Estimated duration on a 48 kHz decoded clock.')
    assets = {'mix': _asset(root, mix)}
    if cover_path:
        assets['cover'] = _asset(root, Path(cover_path).resolve())
    begin = _origin(root, mix_receipt, assets['mix']['sha256'], rate, frames, warnings)
    verified = native is not None and begin is not None
    clock = MixClock(rate, frames, begin or 0)
    mapping = TimeMapEntry('score_to_mix', 'score', 'mix_pcm', rate, offset_frames=-clock.render_start_frame,
                           confidence=1.0 if verified else 0.0, status='verified' if verified else 'unresolved',
                           method='mix_receipt' if verified else 'external_mix')
    maps = [mapping]
    if video_offset_ms is not None:
        maps.append(TimeMapEntry('mix_to_video', 'mix_pcm', 'video', rate,
                                 offset_frames=scale_frames(video_offset_ms, rate, 1000),
                                 confidence=1.0, status='confirmed', method='delivery.offset_ms'))
    report, features = _metadata(root / 'midi/lead', warnings)
    pitch = features.get('pitch')
    if pitch and verified:
        coverage = pitch['frames'] * pitch['time_step']
        if coverage + .1 < (clock.render_start_frame + frames) / rate:
            warnings.append('Pitch data does not cover the entire mix selection.')
    path, cues, timing = choose_lyric_source(root, lyrics_source, report, warnings)
    lyrics = []
    if path:
        assets['lyrics'] = _asset(root, path)
        language = report.get('language')
        if not isinstance(language, str) or not language.strip():
            language = 'und'
        lyrics = list(_lines(cues, timing, assets['lyrics']['path'], language, clock, mapping))
        if len(lyrics) < len(cues):
            warnings.append('Lyrics outside the rendered selection were omitted.')
    ir = SongChoreographyIR(clock, assets, maps, lyrics, features=features, warnings=warnings)
    ir.validate()
    return ir
