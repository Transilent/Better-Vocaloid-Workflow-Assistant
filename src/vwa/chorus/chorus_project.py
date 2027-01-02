"""The editable state of a song, independent of views and analysis caches."""
from dataclasses import asdict, dataclass, replace
from bisect import bisect_right
from hashlib import file_digest
import math
from pathlib import Path
from uuid import uuid4

from vwa.app.vwa_io import atomic_json, read_json_with_recovery
from vwa.app.vwa_paths import DEFAULT_JOBS_ROOT, app_path
from vwa.formats.score_contract import SCORE_SUFFIXES as SCORE_SUFFIXES


ROLES = ('vocal', 'guide', 'backing', 'take')
VARIANTS = ('original', 'timing', 'pitch', 'processed')
SYLLABLE_GAIN = 'syllable_gain'
LYRIC_LANGUAGES = ('ja', 'zh', 'en', 'yue')
ALIGNMENT_ENGINES = ('auto', 'tifa')
PITCH_ENGINES = ('auto', 'signalsmith', 'vwa', 'cycle')
NOTE_EDIT_KINDS = ('split', 'merge')
SCORE_SOURCE_KINDS = ('external', 'preparation_draft')


def fingerprint(path):
    stat = Path(path).stat()
    return stat.st_size, stat.st_mtime_ns


def sha256(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def number(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError('时间或参数必须是有限数值。')
    return result


def _normalize_score_bpm(value, default=120.):
    if isinstance(value, bool) or value is None:
        return float(default)
    try:
        bpm = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(bpm) or bpm <= 0.:
        return float(default)
    return max(20., min(400., bpm))


@dataclass(frozen=True)
class Recording:
    id: str
    path: str
    sha: str
    stamp: tuple
    rate: int
    frames: int
    channels: int
    name: str
    role: str = 'vocal'
    part: str = ''
    offset: float = 0.
    score_lane: str = ''
    score_octave: int = 0
    timing_ref: str = ''
    muted: bool = False
    phrase_reference_only: bool = False

    @property
    def duration(self):
        return self.frames / self.rate

    @classmethod
    def read(cls, path, role='vocal', *, identity=None):
        import soundfile

        if role not in ROLES:
            raise ValueError('未知音轨角色。')
        path = Path(path).expanduser().resolve(strict=True)
        stamp = fingerprint(path)
        info = soundfile.info(str(path))
        if not info.frames or info.samplerate < 8000:
            raise ValueError(f'音频为空或采样率无效：{path.name}')
        digest = sha256(path)
        if fingerprint(path) != stamp:
            # Wave U2 (CM-1): retry once cleanly if disk mtime/size settled mid-read.
            stamp = fingerprint(path)
            info = soundfile.info(str(path))
            if not info.frames or info.samplerate < 8000:
                raise ValueError(f'音频为空或采样率无效：{path.name}')
            digest = sha256(path)
        return cls(identity or uuid4().hex, str(path), digest, stamp, info.samplerate,
                   info.frames, info.channels, path.stem, role)

    def check_source(self):
        path = Path(self.path)
        if not path.is_file():
            raise FileNotFoundError(f'找不到素材文件：{self.name}')
        # Wave U2 (CM-1): never hard-lock on external edits; return False so callers can refresh.
        return fingerprint(path) == self.stamp

    def refresh_if_changed(self):
        """Re-read metadata if the underlying file changed on disk; returns (recording, changed)."""
        path = Path(self.path)
        if not path.is_file():
            raise FileNotFoundError(f'找不到素材文件：{self.name}')
        if fingerprint(path) == self.stamp:
            return self, False
        fresh = Recording.read(path, self.role, identity=self.id)
        updated = replace(
            self,
            path=fresh.path,
            sha=fresh.sha,
            stamp=fresh.stamp,
            rate=fresh.rate,
            frames=fresh.frames,
            channels=fresh.channels,
        )
        return updated, True


@dataclass(frozen=True)
class ScoreNote:
    start: float
    end: float
    pitch: int
    lyric: str = ''


@dataclass(frozen=True)
class ScoreLane:
    id: str
    name: str
    notes: tuple


@dataclass(frozen=True)
class Score:
    path: str
    sha: str
    lanes: tuple
    offset: float = 0.
    source_kind: str = 'external'
    source_job: str = ''
    source_label: str = ''
    confirmed: bool = True
    bpm: float = 120.

    @staticmethod
    def read(path, *, source_kind='external', source_job='', source_label='', confirmed=None):
        if source_kind not in SCORE_SOURCE_KINDS:
            raise ValueError('未知的乐谱来源类型。')
        path = Path(path).expanduser().resolve(strict=True)
        suffix = path.suffix.casefold()
        if suffix not in SCORE_SUFFIXES:
            raise ValueError('请选择 MIDI、SVP、USTX、VPR、VPRX、VSQX、ACEP 或 UFData。')
        raw_bpm = None
        if suffix in ('.mid', '.midi'):
            from vwa.formats.project_io import read_score

            score = read_score(path)
            rows = {}
            for note in score['notes']:
                start, end, pitch = note['onset_seconds'], note['end_seconds'], note['pitch']
                if end is not None and start < end and 0 <= pitch <= 127:
                    rows.setdefault(note['track_index'], []).append(ScoreNote(start, end, pitch, note['lyric'] or ''))
            tracks = ((track['track_index'], track['name'], rows.get(track['track_index'], ()))
                      for track in score['tracks'])
            digest = score['source_sha256']
            for event in (score.get('timing') or {}).get('tempo_events') or ():
                if not isinstance(event, dict):
                    continue
                cand = event.get('bpm')
                if cand is None and event.get('tempo_microseconds_per_quarter') is not None:
                    try:
                        tempo_us = float(event['tempo_microseconds_per_quarter'])
                        if math.isfinite(tempo_us) and tempo_us > 0.:
                            cand = 60_000_000.0 / tempo_us
                    except (TypeError, ValueError):
                        cand = None
                if cand is not None:
                    raw_bpm = cand
                    break
        else:
            from vwa.formats.project_io import read_source

            source = read_source(path)
            tracks = ((track.metadata['index'], track.name, [
                ScoreNote(note.start_sec, note.end_sec, int(note.pitch), note.lyric or '')
                for note in track.notes if note.pitch is not None and 0 <= int(note.pitch) <= 127
            ]) for track in source.score.tracks)
            digest = source.sha256
            raw_bpm = next(
                (tempo for _, tempo in (getattr(source.score, 'tempo_map', ()) or ()) if tempo is not None),
                None,
            )
        bpm = _normalize_score_bpm(raw_bpm)
        lanes = tuple(
            ScoreLane(str(index), name or f'谱轨 {index + 1}',
                      tuple(sorted(notes, key=lambda note: (note.start, note.end, note.pitch))))
            for index, name, notes in tracks if notes
        )
        if not lanes:
            raise ValueError('乐谱中没有可用音符。')
        is_confirmed = (source_kind != 'preparation_draft') if confirmed is None else bool(confirmed)
        return Score(str(path), digest, lanes, 0., source_kind, str(source_job or ''),
                     str(source_label or ''), is_confirmed, bpm=bpm)


@dataclass(frozen=True)
class Lyric:
    track: str
    text: str
    language: str = 'ja'
    confirmed: bool = False


@dataclass(frozen=True)
class Phrase:
    start: float
    end: float
    label: str = ''
    id: str = ''
    lyrics: tuple = ()
    reference: str = ''

    def lyric(self, track=''):
        return next((line for line in self.lyrics if line.track == track), None)

    def resolved_lyric(self, track):
        local, shared = self.lyric(track), self.lyric()
        return local if local and (local.confirmed or not (shared and shared.confirmed)) else shared


def interpolate(points, time):
    if time <= points[0][0]:
        return points[0][1]
    if time >= points[-1][0]:
        return points[-1][1]
    index = bisect_right(points, (time, math.inf))
    (a, left), (b, right) = points[index - 1:index + 1]
    return left + (right - left) * (time - a) / (b - a)


@dataclass(frozen=True)
class Edit:
    track: str
    kind: str
    start: float
    end: float
    value: float
    points: tuple = ()
    source: str = ''
    manual: bool = False
    basis: str = ''

    # None keeps the original track-relative legacy take behaviour.
    source_start: float | None = None
    fade_in: float = .016
    fade_out: float = .016

    # Timing maps output project seconds to source project seconds. Pitch and
    # syllable gain follow take seconds. Phrase trim uses the output timeline.
    def __post_init__(self):
        if self.kind not in ('timing', 'pitch', 'gain', 'take', 'repair', SYLLABLE_GAIN) or number(self.start) >= number(self.end):
            raise ValueError('处理区间无效。')
        number(self.value)
        if self.kind == 'take' and (not self.source or self.source == self.track):
            raise ValueError('请选择不同的备选录音。')
        if self.kind == 'repair' and (self.basis not in ('declip', 'depop', 'declick')
                                      or not 0. <= self.value <= 1.):
            raise ValueError('录音修复类型或强度无效。')
        if self.source_start is not None and (
                self.kind != 'take' or number(self.source_start) < 0 or not -36 <= self.value <= 24
                or not all(0 <= number(v) <= 2 for v in (self.fade_in, self.fade_out))):
            raise ValueError('备选录音的起点、增益或淡化无效。')
        if self.points:
            if self.kind not in ('timing', 'pitch', 'gain', SYLLABLE_GAIN):
                raise ValueError('此编辑类型不支持曲线。')
            if len(self.points) < 2 or not all(math.isfinite(x) and math.isfinite(y) for x, y in self.points):
                raise ValueError('曲线至少需要两个有效点。')
            if self.points[0][0] != self.start or self.points[-1][0] != self.end:
                raise ValueError('曲线需覆盖完整编辑区间。')
            if any(a[0] >= b[0] or self.kind == 'timing' and a[1] >= b[1]
                   for a, b in zip(self.points, self.points[1:])):
                raise ValueError('时间锚点须保持先后顺序。')
            if self.kind == 'gain' and any(not -30. <= value <= 18. for _, value in self.points):
                raise ValueError('力度调整超出可用范围。')
        if self.kind == SYLLABLE_GAIN:
            lo = min(0., self.value)
            hi = max(0., self.value)
            if (not self.points or self.value == 0. or not -12. <= self.value <= 6.
                    or any(not lo - 1e-9 <= db <= hi + 1e-9 for _, db in self.points)
                    or self.points[0][1] != 0. or self.points[-1][1] != 0.):
                raise ValueError('音节增益曲线无效。')

    def clip(self, start, end):
        points = ()
        if self.points:
            left, right = start, end
            if self.kind == SYLLABLE_GAIN:
                fade = min(.018, (end - start) * .4)
                left = start + fade if start > self.start else start
                right = end - fade if end < self.end else end
            points = ((left, interpolate(self.points, left)),
                      *(p for p in self.points if left < p[0] < right),
                      (right, interpolate(self.points, right)))
            if left > start:
                points = ((start, 0.), *points)
            if right < end:
                points = (*points, (end, 0.))
        if self.source_start is not None:
            return replace(self, start=start, end=end, source_start=self.source_start + (start - self.start))
        return replace(self, start=start, end=end, points=points)

    def source_time(self, time):
        return interpolate(self.points, time) if self.points else time - self.value

    def output_time(self, time):
        if self.points:
            return interpolate(tuple((source, output) for output, source in self.points), time)
        return time + self.value


@dataclass(frozen=True)
class LaneBinding:
    """Per-track time-interval override for multi-part score lane and octave."""
    track: str
    start: float
    end: float
    lane: str
    octave: int = 0

    def __post_init__(self):
        if number(self.start) >= number(self.end):
            raise ValueError('谱轨绑定区间无效。')
        if not self.track or not str(self.lane):
            raise ValueError('谱轨绑定缺少音轨或谱轨标识。')


@dataclass(frozen=True)
class NoteEdit:
    """Explicit user split or merge on source-recording vocal note boundaries."""
    track: str
    kind: str
    start: float
    end: float

    def __post_init__(self):
        if self.kind not in NOTE_EDIT_KINDS:
            raise ValueError('音符结构编辑类型无效。')
        a, b = number(self.start), number(self.end)
        if self.kind == 'split':
            if a < 0. or a != b:
                raise ValueError('音符拆分位置无效。')
        elif a < 0. or a >= b:
            raise ValueError('音符合并范围无效。')


def _portable_chorus_path(value: str, base_dir: Path | None) -> str:
    text = str(value or '').strip()
    if not text:
        return text
    if text == '@jobs' or text.startswith(('@/', '@jobs/')):
        return text
    try:
        resolved = Path(text).expanduser().resolve()
    except OSError:
        return text
    if base_dir is not None:
        base_resolved = Path(base_dir).expanduser().resolve()
        if resolved.is_relative_to(base_resolved):
            return resolved.relative_to(base_resolved).as_posix()
    jobs_root = DEFAULT_JOBS_ROOT.resolve()
    if resolved.is_relative_to(jobs_root):
        rel = resolved.relative_to(jobs_root).as_posix()
        return '@jobs' if rel == '.' else f'@jobs/{rel}'
    return text


def _resolve_chorus_path(value: str, base_dir: Path | None) -> str:
    text = str(value or '').strip()
    if not text:
        return text
    if text == '@jobs' or text.startswith(('@/', '@jobs/')):
        return str(app_path(text))
    candidate = Path(text)
    if not candidate.is_absolute() and base_dir is not None:
        return str((Path(base_dir).expanduser().resolve() / candidate).resolve())
    return text


@dataclass(frozen=True)
class ChorusProject:
    title: str = '未命名修音'
    id: str = ''
    rate: int = 44100
    tracks: tuple = ()
    score: Score | None = None
    guide: str = ''
    phrases: tuple = ()
    edits: tuple = ()
    alignment_engine: str = 'tifa'
    ensemble_language: str = 'ja'
    pitch_engine: str = 'auto'
    note_edits: tuple = ()
    lane_bindings: tuple = ()

    @classmethod
    def fresh(cls, title='未命名修音'):
        return cls(title=title, id=uuid4().hex)

    @property
    def timeline_tracks(self):
        return tuple(track for track in self.tracks if track.role != 'take' and
                     not (track.role == 'guide' and track.phrase_reference_only)) or self.tracks

    @property
    def start(self):
        return min((0., *(track.offset for track in self.timeline_tracks)))

    @property
    def end(self):
        return max((track.offset + track.duration for track in self.timeline_tracks), default=0.)

    @property
    def first_frame(self):
        return round(self.start * self.rate)

    @property
    def frames(self):
        return max(0, round(self.end * self.rate) - self.first_frame)

    def track(self, identity):
        return next((track for track in self.tracks if track.id == identity), None)

    def reference(self, track=None, phrase=None):
        for identity in (phrase.reference if phrase else '', track.timing_ref if track else '', self.guide):
            source = self.track(identity) if identity else None
            if source and source.role != 'backing' and (track is None or source.id != track.id):
                return source
        return None

    def add(self, tracks):
        tracks = self.tracks + tuple(tracks)
        guide = self.guide
        if not guide:
            reference = next((item for item in tracks if item.role == 'guide' and not item.phrase_reference_only), None)
            reference = reference or next((item for item in tracks if item.role == 'vocal'), None)
            guide = reference.id if reference else ''
        if not self.tracks and tracks:
            return replace(self, tracks=tracks, rate=tracks[0].rate, guide=guide)
        return replace(self, tracks=tracks, guide=guide)

    def update_track(self, identity, **updates):
        if self.track(identity) is None:
            raise ValueError('请选择一条音轨。')
        return replace(self, tracks=tuple(replace(track, **updates) if track.id == identity else track
                                          for track in self.tracks))

    def remove(self, identity):
        tracks = tuple(replace(track, timing_ref='') if track.timing_ref == identity else track
                       for track in self.tracks if track.id != identity)
        phrases = tuple(replace(phrase, reference='' if phrase.reference == identity else phrase.reference,
                                lyrics=tuple(line for line in phrase.lyrics if line.track != identity))
                        for phrase in self.phrases)
        updated = replace(self, tracks=(), guide='' if self.guide == identity else self.guide,
                          edits=tuple(edit for edit in self.edits if identity not in (edit.track, edit.source)),
                          phrases=phrases,
                          note_edits=tuple(item for item in self.note_edits if item.track != identity),
                          lane_bindings=tuple(item for item in self.lane_bindings if item.track != identity))
        return replace(updated.add(tracks), rate=self.rate)

    def replace_region(self, track, kind, start, end, edits):
        """Replace only the chosen interval, retaining both outside fragments."""
        retained = []
        for edit in self.edits:
            if edit.track != track or edit.kind != kind or edit.end <= start or edit.start >= end:
                retained.append(edit)
                continue
            if edit.start < start:
                retained.append(edit.clip(edit.start, start))
            if edit.end > end:
                retained.append(edit.clip(end, edit.end))
        entries = tuple(sorted((*retained, *edits), key=lambda edit: (edit.track, edit.kind, edit.start)))
        return replace(self, edits=entries)

    def edits_for(self, track, kind):
        return tuple(edit for edit in self.edits if edit.track == track and edit.kind == kind)

    def note_edits_for(self, track):
        return tuple(edit for edit in self.note_edits if edit.track == track)

    def lane_bindings_for(self, track):
        return tuple(item for item in self.lane_bindings if item.track == track)

    def score_binding_for(self, track_id, time):
        track = self.track(track_id)
        if track is None:
            return '', 0
        for item in self.lane_bindings:
            if item.track == track_id and item.start <= time < item.end:
                return item.lane, item.octave
        return track.score_lane, track.score_octave

    def set_lane_binding(self, track_id, start, end, lane, octave=None):
        track = self.track(track_id)
        if track is None:
            raise ValueError('请选择一条音轨。')
        a, b = number(start), number(end)
        if a >= b:
            raise ValueError('谱轨绑定区间无效。')
        oct_val = track.score_octave if octave is None else int(octave)
        retained = []
        for item in self.lane_bindings:
            if item.track != track_id or item.end <= a or item.start >= b:
                retained.append(item)
                continue
            if item.start < a:
                retained.append(replace(item, end=a))
            if item.end > b:
                retained.append(replace(item, start=b))
        if lane:
            retained.append(LaneBinding(track_id, a, b, str(lane), oct_val))
        ordered = tuple(sorted(retained, key=lambda x: (x.track, x.start, x.end)))
        return replace(self, lane_bindings=ordered)

    def to_document(self, *, base_dir=None):
        document = asdict(self)
        for track in document.get('tracks', ()):
            if track.get('path'):
                track['path'] = _portable_chorus_path(track['path'], base_dir)
        if self.score:
            document['score'].pop('lanes')
            if document['score'].get('path'):
                document['score']['path'] = _portable_chorus_path(document['score']['path'], base_dir)
        document['schema'] = 'vwa-chorus/1'
        return document

    def save(self, path):
        path = Path(path).expanduser().resolve()
        document = self.to_document(base_dir=path.parent)
        atomic_json(path, document, backups=2)
        return path

    @staticmethod
    def _clamp_edits_to_tracks(records, edits, note_edits):
        """Clamp take-clock edits and note edits when an externally edited WAV shrank."""
        by_id = {track.id: track for track in records}
        clamped_edits = []
        for edit in edits:
            track = by_id.get(edit.track)
            if track is None:
                continue
            if edit.kind in ('pitch', SYLLABLE_GAIN):
                a = max(0., edit.start)
                b = min(track.duration, edit.end)
                if b - a <= 1e-6:
                    continue
                if a != edit.start or b != edit.end:
                    try:
                        clamped_edits.append(edit.clip(a, b))
                    except ValueError:
                        continue
                else:
                    clamped_edits.append(edit)
            elif edit.kind == 'take':
                src = by_id.get(edit.source)
                if src is None or src.role != 'take':
                    continue
                a = max(track.offset, edit.start)
                b = min(track.offset + track.duration, edit.end)
                if edit.source_start is not None:
                    avail = src.duration - edit.source_start
                    if avail <= 1e-6:
                        continue
                    b = min(b, edit.start + avail)
                if b - a <= 1e-6:
                    continue
                if a != edit.start or b != edit.end:
                    try:
                        clamped_edits.append(edit.clip(a, b))
                    except ValueError:
                        continue
                else:
                    clamped_edits.append(edit)
            else:
                clamped_edits.append(edit)
        clamped_notes = []
        for item in note_edits:
            track = by_id.get(item.track)
            if track is None:
                continue
            if item.kind == 'split':
                if 0. <= item.start <= track.duration:
                    clamped_notes.append(item)
            else:
                a = max(0., item.start)
                b = min(track.duration, item.end)
                if b - a > 1e-6:
                    clamped_notes.append(NoteEdit(item.track, item.kind, a, b))
        return tuple(clamped_edits), tuple(clamped_notes)

    def refresh_external_sources(self):
        """Refresh any externally modified track/score files in place.

        Returns ``(updated_project, changed_track_ids, changed_labels)``.
        """
        new_tracks = []
        changed_ids = []
        changed_labels = []
        for track in self.tracks:
            updated, changed = track.refresh_if_changed()
            new_tracks.append(updated)
            if changed:
                changed_ids.append(track.id)
                changed_labels.append(track.name)
        new_score = self.score
        score_changed = False
        if self.score is not None and Path(self.score.path).is_file():
            try:
                if sha256(self.score.path) != self.score.sha:
                    reloaded = Score.read(
                        self.score.path,
                        source_kind=self.score.source_kind,
                        source_job=self.score.source_job,
                        source_label=self.score.source_label,
                        confirmed=self.score.confirmed,
                    )
                    new_score = replace(
                        reloaded,
                        offset=self.score.offset,
                        bpm=_normalize_score_bpm(reloaded.bpm, default=self.score.bpm),
                    )
                    score_changed = True
                    changed_labels.append('乐谱')
            except (OSError, ValueError):
                pass
        if not changed_ids and not score_changed:
            return self, (), ()
        edits, note_edits = self._clamp_edits_to_tracks(new_tracks, self.edits, self.note_edits)
        updated_project = replace(
            self,
            tracks=tuple(new_tracks),
            score=new_score,
            edits=edits,
            note_edits=note_edits,
        )
        return updated_project, tuple(changed_ids), tuple(changed_labels)

    @classmethod
    def open(cls, path, check=lambda: None, progress=lambda _: None, *, notices=None):
        target = Path(path).expanduser().resolve()
        data, source = read_json_with_recovery(
            target, backups=2, validator=lambda doc: isinstance(doc, dict) and doc.get('schema') == 'vwa-chorus/1',
        )
        if data is None:
            if source == 'missing':
                raise FileNotFoundError(str(target))
            raise ValueError('请选择新版 VWA 修音工程。')
        return cls.from_document(data, check, progress, base_dir=target.parent, notices=notices)

    @classmethod
    def from_document(cls, data, check=lambda: None, progress=lambda _: None, *, base_dir=None, notices=None):
        if data.get('schema') != 'vwa-chorus/1':
            raise ValueError('请选择新版 VWA 修音工程。')
        records = []
        for raw in data['tracks']:
            check()
            progress(str(raw['name']))
            track_path = _resolve_chorus_path(raw['path'], base_dir)
            source = Recording.read(track_path, raw['role'], identity=str(raw['id']))
            if source.sha != raw.get('sha') and isinstance(notices, list):
                notices.append(f'音频「{raw["name"]}」')
            records.append(replace(source, name=str(raw['name']), offset=number(raw['offset']),
                                   part=str(raw['part']), score_lane=str(raw['score_lane']),
                                   score_octave=int(raw.get('score_octave', 0) or 0),
                                   timing_ref=str(raw['timing_ref']), muted=bool(raw['muted']),
                                   phrase_reference_only=bool(raw.get('phrase_reference_only', False))))
        ids = {track.id for track in records}
        if len(ids) != len(records) or not data['id']:
            raise ValueError('工程标识重复或无效。')
        score = None
        if data['score']:
            raw_score = data['score']
            source_kind = str(raw_score.get('source_kind', 'external'))
            score_path = _resolve_chorus_path(raw_score['path'], base_dir)
            score = Score.read(
                score_path,
                source_kind=source_kind,
                source_job=str(raw_score.get('source_job', '')),
                source_label=str(raw_score.get('source_label', '')),
                confirmed=raw_score.get('confirmed', source_kind != 'preparation_draft'),
            )
            if score.sha != raw_score.get('sha') and isinstance(notices, list):
                notices.append('乐谱')
            score = replace(
                score,
                offset=number(raw_score['offset']),
                bpm=_normalize_score_bpm(raw_score.get('bpm'), default=score.bpm),
            )
        phrases = tuple(Phrase(number(row['start']), number(row['end']), str(row['label']),
                               str(row.get('id', '')),
                               tuple(Lyric(str(line['track']), str(line['text']), str(line['language']),
                                           bool(line['confirmed']))
                                     for line in row.get('lyrics', ())
                                     if not line['track'] or line['track'] in ids),
                               str(row.get('reference', '')) if row.get('reference') in ids else '')
                        for row in data['phrases'] if number(row['start']) < number(row['end']))
        raw_edits = []
        for row in data['edits']:
            if row['track'] not in ids:
                continue
            if row['kind'] == 'take' and not any(
                    item.id == row.get('source') and item.role == 'take' for item in records):
                continue
            try:
                raw_edits.append(Edit(
                    str(row['track']), str(row['kind']), number(row['start']),
                    number(row['end']), number(row['value']),
                    tuple((number(x), number(y)) for x, y in row.get('points', ())),
                    str(row.get('source', '')), bool(row.get('manual', False)), str(row.get('basis', '')),
                    None if row.get('source_start') is None else number(row['source_start']),
                    number(row.get('fade_in', .016)), number(row.get('fade_out', .016)),
                ))
            except ValueError:
                continue
        raw_note_edits = []
        for row in data.get('note_edits', ()):
            if row.get('track') not in ids:
                continue
            try:
                raw_note_edits.append(NoteEdit(
                    str(row['track']), str(row['kind']), number(row['start']), number(row['end']),
                ))
            except ValueError:
                continue
        edits, note_edits = cls._clamp_edits_to_tracks(records, raw_edits, raw_note_edits)
        lane_bindings = tuple(
            LaneBinding(str(row['track']), number(row['start']), number(row['end']),
                        str(row['lane']), int(row.get('octave', 0) or 0))
            for row in data.get('lane_bindings', ()) if row.get('track') in ids and row.get('lane')
        )
        rate = int(data['rate'])
        if not 8000 <= rate <= 384000:
            raise ValueError('工程采样率无效。')
        engine = data.get('alignment_engine', 'auto')
        if engine in ('auto', 'hubertfa', 'hfa'):
            engine = 'tifa'
        if engine not in ALIGNMENT_ENGINES:
            raise ValueError('唱段对齐引擎无效。')
        language = data.get('ensemble_language', 'ja')
        if language not in ('', *LYRIC_LANGUAGES):
            raise ValueError('请选择受支持的歌词语言。')
        pitch_engine = data.get('pitch_engine', 'auto')
        if pitch_engine == 'r3':
            pitch_engine = 'auto'
        if pitch_engine not in PITCH_ENGINES:
            raise ValueError('修音引擎无效。')
        return cls(str(data['title']), str(data['id']), rate, tuple(records), score,
                   str(data['guide']) if data['guide'] in ids else '', phrases, edits, engine, language,
                   pitch_engine, note_edits, lane_bindings)
