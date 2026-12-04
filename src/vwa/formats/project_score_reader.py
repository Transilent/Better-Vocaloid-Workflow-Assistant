"""Read-only MIDI and SVP score parsing shared by conversion and editing."""
from __future__ import annotations

import bisect
from collections import defaultdict, deque
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re
from typing import Any

from vwa.tuning.tuning_clock import SV_QUARTER as _SV_QUARTER
from vwa.app.vwa_paths import native_path
from vwa.formats import svp_adapter, ustx_adapter
from vwa.formats.midi_io import read_midi
from vwa.formats.score_ir import ScoreProject


_SCORE_SCHEMA_VERSION = 1
_DEFAULT_TEMPO = 500_000
_LYRIC_LEAD_TICKS = 4
_MIDI_TEXT_METADATA = re.compile(r'^(?:@|(?:title|track(?: name)?|instrument|copyright|composer|artist)\s*[:=：])', re.I)


@dataclass
class _EventRecord:
    event_index: int
    tick: int
    message: Any


@dataclass
class _NoteRecord:
    note_id: str
    ordinal: int
    track_index: int
    channel: int
    pitch: int
    velocity: int
    onset_tick: int
    on_event_index: int
    off_event_index: int | None = None
    end_tick: int | None = None
    pairing_ambiguous: bool = False
    lyric: str | None = None
    lyric_event_index: int | None = None

    @property
    def duration_tick(self) -> int | None:
        if self.end_tick is None:
            return None
        return self.end_tick - self.onset_tick


@dataclass
class _TrackRecord:
    index: int
    name: str | None
    instrument_name: str | None
    messages: list[Any]
    events: list[_EventRecord]
    channels: set[int] = field(default_factory=set)
    notes: list[_NoteRecord] = field(default_factory=list)
    lyrics: list[dict[str, Any]] = field(default_factory=list)
    end_tick: int = 0


@dataclass
class _ParsedMidi:
    path_text: str
    raw: bytes
    source_sha256: str
    midi: Any
    tracks: list[_TrackRecord]
    tempo_events: list[dict[str, Any]]
    integrity_issues: list[dict[str, Any]]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _round_seconds(value: float | None) -> float | None:
    return None if value is None else round(float(value), 9)


def _file_kind(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".mid", ".midi"):
        return "midi"
    if suffix == ".svp":
        return "svp"
    if suffix == ".ustx":
        return "ustx"
    raise ValueError("请选择 MIDI、SVP 或 USTX 乐谱。")


def _read_input(path: Any) -> tuple[Path, bytes, str]:
    try:
        source = Path(path)
    except (TypeError, ValueError) as exc:
        raise ValueError("乐谱路径无效。") from exc
    try:
        if not Path(native_path(source)).is_file():
            raise ValueError("乐谱文件不存在或不是普通文件。")
        raw = Path(native_path(source)).read_bytes()
        resolved = source.resolve()
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError(f"无法读取乐谱文件：{exc}") from exc
    return resolved, raw, _sha256(raw)


def _load_midi(raw: bytes):
    try:
        # MIDI does not tag encodings and a single track can mix encodings.
        # Latin-1 keeps the bytes intact until each display field is decoded.
        return read_midi(raw, strict=True, charset='latin1')
    except (OSError, EOFError, ValueError, UnicodeError, IndexError) as error:
        raise ValueError(f'无法读取 MIDI 乐谱：{error}') from error


def _decode_midi_text(text: str) -> str:
    raw = text.encode('latin1')
    decoded = {}
    for encoding in ('utf-8-sig', 'shift_jis', 'gbk'):
        try:
            decoded[encoding] = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if encoding == 'utf-8-sig':
            return decoded[encoding]
    japanese = decoded.get('shift_jis')
    chinese = decoded.get('gbk')
    # GBK double bytes may look like a row of unrelated half-width kana.
    if chinese and (japanese is None or re.search(r'[\uff61-\uff9f]', japanese)):
        return chinese
    return japanese if japanese is not None else text


def _tempo_timeline(tempo_events: list[dict[str, Any]], ticks_per_beat: int) -> tuple[list[int], list[tuple[float, int]]]:
    positions: list[int] = [0]
    points: list[tuple[float, int]] = [(0.0, _DEFAULT_TEMPO)]
    current_tick = 0
    current_seconds = 0.0
    current_tempo = _DEFAULT_TEMPO
    for row in tempo_events:
        tick = int(row["tick"])
        next_tempo = int(row["tempo_microseconds_per_quarter"])
        if tick < current_tick:
            raise ValueError("MIDI tempo 事件时间顺序无效。")
        current_seconds += (tick - current_tick) * current_tempo / (ticks_per_beat * 1_000_000.0)
        current_tick = tick
        current_tempo = next_tempo
        if positions[-1] == tick:
            points[-1] = (current_seconds, current_tempo)
        else:
            positions.append(tick)
            points.append((current_seconds, current_tempo))
        row["seconds"] = _round_seconds(current_seconds)
    return positions, points


def _seconds_at(tick: int, positions: list[int], points: list[tuple[float, int]], ticks_per_beat: int) -> float:
    point_index = max(0, bisect.bisect_right(positions, tick) - 1)
    start_seconds, tempo = points[point_index]
    start_tick = positions[point_index]
    return start_seconds + (tick - start_tick) * tempo / (ticks_per_beat * 1_000_000.0)


def _parse_midi(raw: bytes, path_text: str) -> _ParsedMidi:
    midi = _load_midi(raw)
    source_sha = _sha256(raw)
    tracks: list[_TrackRecord] = []
    all_events: list[tuple[int, _EventRecord]] = []
    for track_index, messages in enumerate(midi.tracks):
        absolute_tick = 0
        events: list[_EventRecord] = []
        name = None
        instrument_name = None
        for event_index, message in enumerate(messages):
            absolute_tick += message.time
            event = _EventRecord(event_index=event_index, tick=absolute_tick, message=message)
            events.append(event)
            all_events.append((track_index, event))
            if message.type == "track_name":
                name = _decode_midi_text(message.name)
            elif message.type == "instrument_name":
                instrument_name = _decode_midi_text(message.name)
        tracks.append(_TrackRecord(
            index=track_index,
            name=name,
            instrument_name=instrument_name,
            messages=list(messages),
            events=events,
            end_tick=absolute_tick,
        ))

    tempo_events: list[dict[str, Any]] = []
    for track_index, event in all_events:
        message = event.message
        if message.type != "set_tempo":
            continue
        tempo = message.tempo
        if type(tempo) is not int or tempo <= 0:
            raise ValueError(f"MIDI 轨道 {track_index} 含无效 tempo 事件。")
        tempo_events.append({
            "track_index": track_index,
            "event_index": event.event_index,
            "tick": event.tick,
            "tempo_microseconds_per_quarter": tempo,
            "bpm": round(60_000_000.0 / tempo, 9),
        })
    tempo_events.sort(key=lambda row: (row["tick"], row["track_index"], row["event_index"]))

    issues: list[dict[str, Any]] = []
    seen_tempos: dict[int, set[int]] = defaultdict(set)
    for row in tempo_events:
        seen_tempos[row["tick"]].add(row["tempo_microseconds_per_quarter"])
    for tick, values in sorted(seen_tempos.items()):
        if len(values) > 1:
            issues.append({
                "code": "conflicting_tempo_at_tick",
                "tick": tick,
                "tempos": sorted(values),
                "message": "同一 tick 上存在互相冲突的 tempo 事件，秒数映射具有歧义。",
            })
    lines, points = _tempo_timeline(tempo_events, midi.ticks_per_beat)

    for track in tracks:
        active: dict[tuple[int, int], deque[_NoteRecord]] = defaultdict(deque)
        ordinal = 0
        for event in track.events:
            message = event.message
            if message.type == "note_on" and message.velocity > 0:
                track.channels.add(message.channel)
                note = _NoteRecord(
                    note_id=f"note-{source_sha[:16]}-t{track.index}-n{ordinal}",
                    ordinal=ordinal,
                    track_index=track.index,
                    channel=message.channel,
                    pitch=message.note,
                    velocity=message.velocity,
                    onset_tick=event.tick,
                    on_event_index=event.event_index,
                )
                key = (message.channel, message.note)
                if active[key]:
                    note.pairing_ambiguous = True
                    for prior in active[key]:
                        prior.pairing_ambiguous = True
                active[key].append(note)
                ordinal += 1
            elif message.type == "note_off" or (message.type == "note_on" and message.velocity == 0):
                track.channels.add(message.channel)
                key = (message.channel, message.note)
                queue = active[key]
                if not queue:
                    issues.append({
                        "code": "orphan_note_off",
                        "track_index": track.index,
                        "event_index": event.event_index,
                        "tick": event.tick,
                        "channel": message.channel,
                        "pitch": message.note,
                        "message": "音符关闭事件前没有对应的开启事件。",
                    })
                    continue
                if len(queue) > 1:
                    for pending in queue:
                        pending.pairing_ambiguous = True
                note = queue.popleft()
                note.off_event_index = event.event_index
                note.end_tick = event.tick
                if note.end_tick <= note.onset_tick:
                    issues.append({
                        "code": "nonpositive_note_duration",
                        "note_id": note.note_id,
                        "track_index": track.index,
                        "onset_tick": note.onset_tick,
                        "end_tick": note.end_tick,
                        "message": "音符时长不为正，无法安全编辑。",
                    })
                track.notes.append(note)
        for queue in active.values():
            for note in queue:
                issues.append({
                    "code": "unclosed_note",
                    "note_id": note.note_id,
                    "track_index": track.index,
                    "onset_tick": note.onset_tick,
                    "channel": note.channel,
                    "pitch": note.pitch,
                    "message": "音符没有关闭事件，无法安全编辑。",
                })
                track.notes.append(note)
        track.notes.sort(key=lambda note: (note.onset_tick, note.on_event_index))
        text_events = []
        for event in track.events:
            message = event.message
            if message.type not in ('lyrics', 'text'):
                continue
            text = _decode_midi_text(message.text)
            row = {'event_index': event.event_index, 'tick': event.tick,
                   'seconds': _round_seconds(_seconds_at(event.tick, lines, points, midi.ticks_per_beat)),
                   'text': text}
            if message.type == 'lyrics':
                track.lyrics.append(row)
            elif (text.strip() and text not in (track.name, track.instrument_name)
                  and not _MIDI_TEXT_METADATA.match(text.lstrip())):
                text_events.append(row)
        _assign_unique_lyrics(track, text_events)

    return _ParsedMidi(
        path_text=path_text,
        raw=raw,
        source_sha256=source_sha,
        midi=midi,
        tracks=tracks,
        tempo_events=tempo_events,
        integrity_issues=issues,
    )


def _assign_unique_lyrics(track: _TrackRecord, text_events: list[dict[str, Any]]) -> None:
    """Prefer explicit lyrics and exact onsets. Never assign one event to a chord."""
    by_onset: dict[int, list[_NoteRecord]] = defaultdict(list)
    for note in track.notes:
        by_onset[note.onset_tick].append(note)
    onsets = sorted(by_onset)
    candidates = defaultdict(list)
    for explicit, events in ((True, track.lyrics), (False, text_events)):
        for row in events:
            tick = row['tick']
            index = bisect.bisect_left(onsets, tick)
            if index < len(onsets) and onsets[index] - tick <= _LYRIC_LEAD_TICKS:
                candidates[onsets[index]].append((not explicit, onsets[index] - tick, row))
            elif explicit and index:
                # Preserve the older MIDI convention of lyrics after note-on.
                candidates[onsets[index - 1]].append((False, _LYRIC_LEAD_TICKS + 1, row))
    for onset, events in candidates.items():
        notes = by_onset[onset]
        if len(notes) != 1:
            continue
        events.sort(key=lambda item: item[:2])
        text_event, _, row = events[0]
        if len(events) > 1 and events[1][:2] == events[0][:2]:
            continue
        notes[0].lyric = row['text']
        notes[0].lyric_event_index = row['event_index']
        if text_event:
            track.lyrics.append(row)
    track.lyrics.sort(key=lambda row: row['event_index'])


def _note_view(note: _NoteRecord, positions: list[int], points: list[tuple[float, int]], ticks_per_beat: int) -> dict[str, Any]:
    onset_seconds = _seconds_at(note.onset_tick, positions, points, ticks_per_beat)
    if note.end_tick is None:
        duration_seconds = None
        end_seconds = None
    else:
        end_seconds = _seconds_at(note.end_tick, positions, points, ticks_per_beat)
        duration_seconds = end_seconds - onset_seconds
    return {
        "note_id": note.note_id,
        "track_index": note.track_index,
        "channel": note.channel,
        "pitch": note.pitch,
        "velocity": note.velocity,
        "onset_tick": note.onset_tick,
        "duration_tick": note.duration_tick,
        "end_tick": note.end_tick,
        "onset_seconds": _round_seconds(onset_seconds),
        "duration_seconds": _round_seconds(duration_seconds),
        "end_seconds": _round_seconds(end_seconds),
        "lyric": note.lyric,
        "lyric_event_index": note.lyric_event_index,
        "pairing_ambiguous": note.pairing_ambiguous,
    }


def _midi_score(parsed: _ParsedMidi) -> dict[str, Any]:
    midi = parsed.midi
    positions, points = _tempo_timeline(parsed.tempo_events, midi.ticks_per_beat)
    notes = [
        _note_view(note, positions, points, midi.ticks_per_beat)
        for track in parsed.tracks
        for note in track.notes
    ]
    tracks = []
    for track in parsed.tracks:
        tracks.append({
            "track_index": track.index,
            "name": track.name,
            "instrument_name": track.instrument_name,
            "channels": sorted(track.channels),
            "note_count": len(track.notes),
            "note_ids": [note.note_id for note in track.notes],
            "lyric_count": len(track.lyrics),
            "lyric_events": [dict(row) for row in track.lyrics],
            "end_tick": track.end_tick,
        })
    from vwa.formats.midi_io import midi_event_profile

    warnings = []
    if any(note.pairing_ambiguous for track in parsed.tracks for note in track.notes):
        warnings.append("存在同轨、同通道、同音高的重叠音符；可读取，但补丁规划会拒绝这种无法唯一配对的情形。")
    if any(issue["code"] == "conflicting_tempo_at_tick" for issue in parsed.integrity_issues):
        warnings.append("同一 tick 存在冲突 tempo；秒数按确定性事件顺序展示，补丁规划会拒绝该文件。")
    return {
        "schema_version": _SCORE_SCHEMA_VERSION,
        "format": "midi",
        "source_sha256": parsed.source_sha256,
        "path": parsed.path_text,
        "midi_type": midi.type,
        "event_profile": midi_event_profile(midi),
        "ticks_per_beat": midi.ticks_per_beat,
        "timing": {
            "tick_unit": "MIDI ticks (PPQ)",
            "ticks_per_beat": midi.ticks_per_beat,
            "seconds_basis": "all set_tempo meta events in MIDI playback order",
            "tempo_events": [dict(row) for row in parsed.tempo_events],
            "meter_events": [
                {"tick": e.tick, "numerator": e.message.numerator, "denominator": e.message.denominator}
                for track in parsed.tracks for e in track.events if e.message.type == 'time_signature'
            ],
        },
        "tracks": tracks,
        "notes": notes,
        "integrity_issues": [dict(issue) for issue in parsed.integrity_issues],
        "write_supported": True,
        "write_unsupported_reason": None,
        "warnings": warnings,
    }


def _native_score(raw, source, source_sha, kind):
    adapter = svp_adapter if kind == 'svp' else ustx_adapter
    score = ScoreProject.from_native(adapter.read(raw), kind, adapter, source_path=source)
    clock = score.geometry[1].clock
    tracks, notes = [], []
    for track in score.tracks:
        index = track.metadata['index']
        note_ids, lyrics = [], []
        for ordinal, note in enumerate(track.notes):
            note_id = f'note-{source_sha[:16]}-t{index}-n{ordinal}'
            note_ids.append(note_id)
            if note.lyric:
                lyrics.append({'note_index': ordinal, 'text': note.lyric})
            notes.append({
                'note_id': note_id, 'track_index': index, 'channel': None,
                'pitch': note.pitch, 'velocity': None,
                'onset_tick': note.start_tick, 'end_tick': note.end_tick,
                'duration_tick': note.end_tick - note.start_tick,
                'onset_seconds': _round_seconds(note.start_sec), 'end_seconds': _round_seconds(note.end_sec),
                'duration_seconds': _round_seconds(note.end_sec - note.start_sec),
                'lyric': note.lyric, 'lyric_event_index': None, 'pairing_ambiguous': False,
            })
        tracks.append({
            'track_index': index, 'name': track.name, 'instrument_name': None,
            'instrumental': track.role == 'instrumental', 'channels': [], 'note_count': len(note_ids),
            'note_ids': note_ids, 'lyric_count': len(lyrics), 'lyric_events': lyrics,
            'end_tick': max((note.end_tick for note in track.notes), default=0),
        })
    return {
        'schema_version': _SCORE_SCHEMA_VERSION, 'format': kind, 'source_sha256': source_sha,
        'path': str(source), 'midi_type': None, 'ticks_per_beat': _SV_QUARTER,
        'timing': {
            'tick_unit': 'score positions (705600000 per quarter note)', 'ticks_per_beat': _SV_QUARTER,
            'seconds_basis': 'project tempo',
            'tempo_events': [{'position': tick, 'bpm': bpm, 'seconds': _round_seconds(clock.to_seconds(tick))}
                             for tick, bpm in score.tempo_map],
        },
        'tracks': tracks, 'notes': notes, 'integrity_issues': [],
        'write_supported': False,
        'write_unsupported_reason': '请在虚拟歌手调音页编辑工程。',
        'warnings': [],
    }


def read_score(path) -> dict:
    """Return the existing score inspection format to callers."""
    source, raw, source_sha = _read_input(path)
    kind = _file_kind(source)
    if kind == 'midi':
        parsed = _parse_midi(raw, str(source))
        if parsed.source_sha256 != source_sha:
            raise ValueError('乐谱文件在读取期间发生变化，请重试。')
        return _midi_score(parsed)
    return _native_score(raw, source, source_sha, kind)
