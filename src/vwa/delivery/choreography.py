"""Validated, portable song timing in the rendered mix's PCM clock."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path, PureWindowsPath
import re

from vwa.app.vwa_io import atomic_json, canonical_json
from vwa.delivery.timebase import output_frame, scale_frames

SCHEMA_VERSION = 'vwa.song_choreography/v1'


@dataclass
class MixClock:
    sample_rate: int
    duration_frames: int
    render_start_frame: int = 0
    domain: str = 'mix_pcm'


@dataclass
class TimeMapEntry:
    id: str
    from_domain: str
    to_domain: str
    source_rate: int
    kind: str = 'affine'
    scale_num: int = 1
    scale_den: int = 1
    offset_frames: int = 0
    confidence: float = 0.0
    status: str = 'unresolved'
    method: str = 'unknown'


@dataclass
class LyricToken:
    start: int
    end: int
    text: str
    reading: str | None = None


@dataclass
class LyricLine:
    start: int
    end: int
    text: str
    timing: str
    map_id: str
    source: str
    language: str = 'und'
    translation: str | None = None
    reading: str | None = None
    tokens: list[LyricToken] = field(default_factory=list)


@dataclass
class NoteSpan:
    start: int
    end: int
    note_id: str
    track_index: int
    pitch: int
    map_id: str
    channel: int | None = None
    velocity: int | None = None
    lyric: str | None = None
    carried_over: bool = False


@dataclass
class VocalActivitySpan:
    start: int
    end: int
    peak_db: float | None = None
    source: str = 'rms'


@dataclass
class BeatPoint:
    frame: int
    strength: float = 1.0


@dataclass
class SectionSpan:
    start: int
    end: int
    label: str


def _require(condition, name):
    if not condition:
        raise ValueError(f'Invalid choreography {name}')


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _unit(value):
    return type(value) in (int, float) and 0 <= value <= 1


def _normalize_spans(rows, cls, start, end, warnings, label):
    _require(isinstance(rows, list), cls.__name__)
    clamped = []
    modified = False
    previous = start
    for row in rows:
        _require(isinstance(row, cls) and type(row.start) is int and type(row.end) is int, cls.__name__)
        s, e = max(start, row.start), min(end, row.end)
        if s != row.start or e != row.end:
            modified = True
        if s >= e:
            modified = True
            continue
        if s < previous:
            modified = True
        previous = s
        if s != row.start or e != row.end:
            row.start, row.end = s, e
        clamped.append(row)
    if modified:
        clamped.sort(key=lambda r: (r.start, r.end))
        rows[:] = clamped
        msg = f'Normalized out-of-bounds or unsorted {label} spans.'
        if msg not in warnings:
            warnings.append(msg)
    return rows


@dataclass
class SongChoreographyIR:
    clock: MixClock
    assets: dict[str, dict[str, str]]
    maps: list[TimeMapEntry] = field(default_factory=list)
    lyrics: list[LyricLine] = field(default_factory=list)
    beats: list[BeatPoint] = field(default_factory=list)
    sections: list[SectionSpan] = field(default_factory=list)
    features: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    schema: str = SCHEMA_VERSION
    notes: list[NoteSpan] = field(default_factory=list)
    vocal_activity: list[VocalActivitySpan] = field(default_factory=list)

    def validate(self):
        _require(self.schema == SCHEMA_VERSION, 'schema')
        c = self.clock
        _require(isinstance(c, MixClock) and c.domain == 'mix_pcm'
                 and type(c.sample_rate) is int and c.sample_rate > 0
                 and type(c.duration_frames) is int and c.duration_frames >= 0
                 and type(c.render_start_frame) is int, 'clock')
        _require(isinstance(self.assets, dict) and ('mix' in self.assets or 'score' in self.assets)
                 and self.assets.keys() <= {'mix', 'cover', 'lyrics', 'score'}, 'assets')
        for asset in self.assets.values():
            _require(isinstance(asset, dict) and set(asset) == {'path', 'sha256'}
                     and _text(asset['path']) and _text(asset['sha256'])
                     and re.fullmatch('[a-fA-F0-9]{64}', asset['sha256']), 'asset')
            path = PureWindowsPath(asset['path'])
            _require(path.parts and not path.anchor and '..' not in path.parts
                     and ':' not in asset['path'] and '\x00' not in asset['path'], 'asset path')

        maps = {}
        _require(isinstance(self.maps, list), 'maps')
        for entry in self.maps:
            _require(isinstance(entry, TimeMapEntry) and _text(entry.id) and entry.id not in maps
                     and _text(entry.from_domain) and _text(entry.to_domain) and _text(entry.method)
                     and entry.kind == 'affine' and type(entry.offset_frames) is int
                     and all(type(n) is int and n > 0 for n in (entry.source_rate, entry.scale_num, entry.scale_den))
                     and _unit(entry.confidence)
                     and entry.status in ('verified', 'confirmed', 'estimated', 'unresolved'), 'time map')
            maps[entry.id] = entry
        if 'mix' not in self.assets:
            score = maps.get('score_to_mix')
            _require(score and score.method == 'score_clock' and score.status == 'verified'
                     and score.from_domain == 'score' and score.to_domain == c.domain
                     and score.source_rate == c.sample_rate == 48000, 'score clock')
        _require(isinstance(self.warnings, list) and all(_text(w) for w in self.warnings), 'metadata')
        for line in _normalize_spans(self.lyrics, LyricLine, 0, c.duration_frames, self.warnings, 'lyric'):
            _require(all(_text(v) for v in (line.text, line.map_id, line.source, line.language))
                     and line.map_id in maps and maps[line.map_id].to_domain == c.domain
                     and line.timing in ('line', 'word', 'syllable', 'estimated')
                     and all(v is None or isinstance(v, str) for v in (line.translation, line.reading)), 'lyric line')
            tokens = _normalize_spans(line.tokens, LyricToken, line.start, line.end, self.warnings, 'lyric token')
            for token in tokens:
                _require(_text(token.text) and (token.reading is None or isinstance(token.reading, str)), 'token')
            if line.timing in ('syllable', 'word') and not tokens:
                line.timing = 'line'
                msg = 'Downgraded lyric timing to line after clamping tokens.'
                if msg not in self.warnings:
                    self.warnings.append(msg)
        ids = set()
        for note in _normalize_spans(self.notes, NoteSpan, 0, c.duration_frames, self.warnings, 'note'):
            _require(_text(note.note_id) and note.note_id not in ids
                     and _text(note.map_id) and note.map_id in maps and maps[note.map_id].to_domain == c.domain
                     and type(note.track_index) is int and note.track_index >= 0
                     and type(note.pitch) is int and 0 <= note.pitch <= 127
                     and (note.channel is None or type(note.channel) is int and 0 <= note.channel <= 15)
                     and (note.velocity is None or type(note.velocity) is int and 0 <= note.velocity <= 127)
                     and (note.lyric is None or isinstance(note.lyric, str))
                     and type(note.carried_over) is bool, 'note')
            ids.add(note.note_id)
        for span in _normalize_spans(self.vocal_activity, VocalActivitySpan, 0, c.duration_frames, self.warnings, 'vocal activity'):
            _require(_text(span.source) and (span.peak_db is None or
                     type(span.peak_db) in (float, int) and math.isfinite(span.peak_db)), 'vocal activity')
        _require(isinstance(self.beats, list), 'beats')
        beat_by_frame = {}
        beat_modified = False
        previous = -1
        for beat in self.beats:
            _require(isinstance(beat, BeatPoint) and type(beat.frame) is int and _unit(beat.strength), 'beat')
            if not 0 <= beat.frame < c.duration_frames:
                beat_modified = True
                continue
            if beat.frame <= previous or beat.frame in beat_by_frame:
                beat_modified = True
            previous = beat.frame
            if beat.frame not in beat_by_frame or beat.strength > beat_by_frame[beat.frame].strength:
                beat_by_frame[beat.frame] = beat
        if beat_modified:
            self.beats[:] = [beat_by_frame[frame] for frame in sorted(beat_by_frame)]
            msg = 'Normalized or deduplicated out-of-bounds beat points.'
            if msg not in self.warnings:
                self.warnings.append(msg)
        for section in _normalize_spans(self.sections, SectionSpan, 0, c.duration_frames, self.warnings, 'section'):
            _require(_text(section.label), 'section')
        _require(isinstance(self.features, dict) and isinstance(self.warnings, list)
                 and all(_text(w) for w in self.warnings), 'metadata')
        canonical_json(self.features)

    def to_dict(self):
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        try:
            doc = dict(data)
            _require(doc.get('schema') == SCHEMA_VERSION, 'schema')
            doc['clock'] = MixClock(**doc['clock'])
            doc.setdefault('notes', [])
            doc.setdefault('vocal_activity', [])
            for key, model in (('maps', TimeMapEntry), ('beats', BeatPoint), ('sections', SectionSpan),
                               ('lyrics', LyricLine), ('notes', NoteSpan), ('vocal_activity', VocalActivitySpan)):
                _require(isinstance(doc.get(key), list), key)
                doc[key] = [model(**item) for item in doc[key]]
            for line in doc['lyrics']:
                _require(isinstance(line.tokens, list), 'tokens')
                line.tokens = [LyricToken(**item) for item in line.tokens]
            ir = cls(**doc)
            ir.validate()
            return ir
        except (KeyError, TypeError) as exc:
            raise ValueError('Malformed choreography document') from exc


def note_onsets(clip, fps):
    """One trigger per track and video frame, with the highest note first."""
    groups = {}
    for note in clip.notes:
        if not note.carried_over:
            frame = output_frame(note.start, clip.clock.sample_rate, fps)
            groups.setdefault((note.track_index, frame), []).append(note)
    for (track, frame), chord in sorted(groups.items()):
        chord.sort(key=lambda n: (-n.pitch, n.start, n.note_id))
        label = ' + '.join(f'N{n.pitch} {n.lyric or ""}'.strip() for n in chord)
        if len(chord) > 1:
            label += f' ({len(chord)} notes)'
        yield track, frame, chord[0], label, len(chord)


def save_choreography(path, ir):
    atomic_json(Path(path), ir.to_dict())


def load_choreography(path):
    return SongChoreographyIR.from_dict(json.loads(Path(path).read_bytes()))


def load_overrides(path):
    try:
        data = json.loads(Path(path).read_bytes())
    except FileNotFoundError:
        return {}
    _require(isinstance(data, dict), 'overrides')
    canonical_json(data)
    return data


def save_overrides(path, data):
    _require(isinstance(data, dict), 'overrides')
    canonical_json(data)
    atomic_json(Path(path), data)


def apply_video_offset_to_mix_frame(mix_frame: int, sample_rate: int, offset_ms: int, *, mode='video') -> int:
    """Only source-video muxing uses delivery.offset_ms. Still and score timing stay in mix PCM."""
    _require(type(mix_frame) is int and type(sample_rate) is int and sample_rate > 0
             and type(offset_ms) is int and mode in ('video', 'remux', 'still', 'score', 'jizura'), 'video offset')
    return mix_frame + scale_frames(offset_ms, sample_rate, 1000) if mode in ('video', 'remux') else mix_frame
