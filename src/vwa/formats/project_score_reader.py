"""Read-only MIDI and SVP score parsing shared by conversion and editing."""
from __future__ import annotations

import bisect
from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import io
import json
import math
from pathlib import Path
from typing import Any

from vwa.tuning.tuning_clock import SV_QUARTER as _SV_QUARTER
from vwa.app.vwa_paths import native_path


_SCORE_SCHEMA_VERSION = 1
_DEFAULT_TEMPO = 500_000
_MAX_TICK = 0x0FFFFFFF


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


def _as_number(value: Any, field_name: str, *, minimum: float | None = None) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{field_name} 必须是有限数值。")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field_name} 必须是有限数值。")
    if minimum is not None and number < minimum:
        raise ValueError(f"{field_name} 不能小于 {minimum}。")
    return number


def _file_kind(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".mid", ".midi"):
        return "midi"
    if suffix == ".svp":
        return "svp"
    raise ValueError("不支持的乐谱格式；请使用 .mid、.midi 或 .svp 文件。")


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


def _load_midi(raw: bytes) -> Any:
    import mido

    try:
        midi = mido.MidiFile(file=io.BytesIO(raw), charset="utf8", clip=False)
    except (OSError, EOFError, ValueError, UnicodeError, IndexError) as exc:
        raise ValueError(f"无法解析 MIDI 文件：{exc}") from exc
    if midi.type not in (0, 1):
        if midi.type == 2:
            raise ValueError("不支持 MIDI format 2：各轨道使用独立时间线，无法安全计算跨轨秒数。")
        raise ValueError(f"不支持的 MIDI format：{midi.type}。")
    if type(midi.ticks_per_beat) is not int or not 0 < midi.ticks_per_beat < 32768:
        raise ValueError("MIDI ticks-per-quarter-note 超出支持范围。")
    if not midi.tracks or (midi.type == 0 and len(midi.tracks) != 1):
        raise ValueError("MIDI 轨道布局无效。")
    for track_index, track in enumerate(midi.tracks):
        if not track:
            raise ValueError(f"MIDI 轨道 {track_index} 为空。")
        eot_positions = [i for i, message in enumerate(track) if message.type == "end_of_track"]
        if eot_positions != [len(track) - 1]:
            raise ValueError(f"MIDI 轨道 {track_index} 必须以唯一 end_of_track 事件结束。")
        for message in track:
            if type(message.time) is not int or not 0 <= message.time <= _MAX_TICK:
                raise ValueError(f"MIDI 轨道 {track_index} 含无效 delta tick。")
    return midi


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
                name = message.name
            elif message.type == "instrument_name":
                instrument_name = message.name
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
        for event in track.events:
            message = event.message
            if message.type == "lyrics":
                track.lyrics.append({
                    "event_index": event.event_index,
                    "tick": event.tick,
                    "seconds": _round_seconds(_seconds_at(event.tick, lines, points, midi.ticks_per_beat)),
                    "text": message.text,
                })
        _assign_unique_lyrics(track)

    return _ParsedMidi(
        path_text=path_text,
        raw=raw,
        source_sha256=source_sha,
        midi=midi,
        tracks=tracks,
        tempo_events=tempo_events,
        integrity_issues=issues,
    )


def _assign_unique_lyrics(track: _TrackRecord) -> None:
    """Attach a lyric only when one text event uniquely follows one note onset."""
    by_onset: dict[int, list[_NoteRecord]] = defaultdict(list)
    for note in track.notes:
        by_onset[note.onset_tick].append(note)
    onsets = sorted(by_onset)
    for index, onset in enumerate(onsets):
        following = onsets[index + 1] if index + 1 < len(onsets) else track.end_tick + 1
        events = [row for row in track.lyrics if onset <= row["tick"] < following]
        notes = by_onset[onset]
        if len(notes) == 1 and len(events) == 1:
            notes[0].lyric = events[0]["text"]
            notes[0].lyric_event_index = events[0]["event_index"]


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
        "ticks_per_beat": midi.ticks_per_beat,
        "timing": {
            "tick_unit": "MIDI ticks (PPQ)",
            "ticks_per_beat": midi.ticks_per_beat,
            "seconds_basis": "all set_tempo meta events in MIDI playback order",
            "tempo_events": [dict(row) for row in parsed.tempo_events],
        },
        "tracks": tracks,
        "notes": notes,
        "integrity_issues": [dict(issue) for issue in parsed.integrity_issues],
        "write_supported": True,
        "write_unsupported_reason": None,
        "warnings": warnings,
    }


def _strip_svp_nuls(raw: bytes) -> bytes:
    end = len(raw)
    while end and raw[end - 1] == 0:
        end -= 1
    return raw[:end]


def _svp_position(value: Any, field_name: str) -> int | float:
    if type(value) not in (int, float):
        raise ValueError(f"SVP {field_name} 必须是有限非负数。")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"SVP {field_name} 必须是有限非负数。")
    return int(number) if number.is_integer() else number


def _svp_timeline(entries: list[dict[str, Any]]) -> tuple[list[int | float], list[tuple[float, float]]]:
    ordered: list[tuple[float, float]] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise ValueError(f"SVP tempo[{index}] 必须是对象。")
        position = _svp_position(entry.get("position"), f"tempo[{index}].position")
        bpm = _as_number(entry.get("bpm"), f"SVP tempo[{index}].bpm", minimum=0.000001)
        ordered.append((float(position), bpm))
    ordered.sort(key=lambda row: row[0])
    positions: list[int | float] = [0]
    points: list[tuple[float, float]] = [(0.0, 120.0)]
    current_position = 0.0
    current_seconds = 0.0
    current_bpm = 120.0
    for position, bpm in ordered:
        current_seconds += (position - current_position) * 60.0 / (current_bpm * _SV_QUARTER)
        current_position = position
        current_bpm = bpm
        normalized_position = int(position) if position.is_integer() else position
        if positions[-1] == normalized_position:
            points[-1] = (current_seconds, bpm)
        else:
            positions.append(normalized_position)
            points.append((current_seconds, bpm))
    return positions, points


def _svp_seconds_at(position: int | float, positions: list[int | float], points: list[tuple[float, float]]) -> float:
    point_index = max(0, bisect.bisect_right(positions, position) - 1)
    start_seconds, bpm = points[point_index]
    return start_seconds + (position - positions[point_index]) * 60.0 / (bpm * _SV_QUARTER)


def _svp_score(raw: bytes, path_text: str) -> dict[str, Any]:
    source_sha = _sha256(raw)
    payload = _strip_svp_nuls(raw)
    try:
        data = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法解析 SVP JSON：{exc}") from exc
    if not isinstance(data, Mapping):
        raise ValueError("SVP 顶层必须是对象。")
    raw_tracks = data.get("tracks")
    if not isinstance(raw_tracks, list):
        raise ValueError("SVP 缺少 tracks 数组。")
    time_section = data.get("time") or {}
    if not isinstance(time_section, Mapping):
        raise ValueError("SVP time 字段必须是对象。")
    tempo_entries = time_section.get("tempo") or []
    if not isinstance(tempo_entries, list):
        raise ValueError("SVP time.tempo 必须是数组。")
    positions, points = _svp_timeline(tempo_entries)
    tempo_events = []
    for index, entry in enumerate(tempo_entries):
        position = _svp_position(entry["position"], f"tempo[{index}].position")
        tempo_events.append({
            "position": position,
            "bpm": float(entry["bpm"]),
            "seconds": _round_seconds(_svp_seconds_at(position, positions, points)),
        })
    tempo_events.sort(key=lambda row: row["position"])

    output_tracks = []
    output_notes = []
    for track_index, track in enumerate(raw_tracks):
        if not isinstance(track, Mapping):
            raise ValueError(f"SVP tracks[{track_index}] 必须是对象。")
        main_ref = track.get("mainRef") or {}
        main_group = track.get("mainGroup") or {}
        if not isinstance(main_ref, Mapping) or not isinstance(main_group, Mapping):
            raise ValueError(f"SVP tracks[{track_index}] 的 mainRef/mainGroup 无效。")
        raw_notes = main_group.get("notes") or []
        if not isinstance(raw_notes, list):
            raise ValueError(f"SVP tracks[{track_index}].mainGroup.notes 必须是数组。")
        track_note_ids = []
        for note_index, note in enumerate(raw_notes):
            if not isinstance(note, Mapping):
                raise ValueError(f"SVP tracks[{track_index}] 音符 {note_index} 必须是对象。")
            onset = _svp_position(note.get("onset"), f"track[{track_index}].note[{note_index}].onset")
            duration = _svp_position(note.get("duration"), f"track[{track_index}].note[{note_index}].duration")
            if duration <= 0:
                raise ValueError(f"SVP tracks[{track_index}] 音符 {note_index} 时长必须为正。")
            pitch = _as_number(note.get("pitch"), f"SVP track[{track_index}].note[{note_index}].pitch")
            if not 0 <= pitch <= 127:
                raise ValueError(f"SVP tracks[{track_index}] 音符 {note_index} 的 pitch 超出 0..127。")
            normalized_pitch: int | float = int(pitch) if pitch.is_integer() else pitch
            end = onset + duration
            onset_seconds = _svp_seconds_at(onset, positions, points)
            end_seconds = _svp_seconds_at(end, positions, points)
            note_id = f"note-{source_sha[:16]}-t{track_index}-n{note_index}"
            lyric = note.get("lyrics")
            if lyric is not None and not isinstance(lyric, str):
                raise ValueError(f"SVP tracks[{track_index}] 音符 {note_index} 的歌词必须是字符串或 null。")
            row = {
                "note_id": note_id,
                "track_index": track_index,
                "channel": None,
                "pitch": normalized_pitch,
                "velocity": None,
                "onset_tick": onset,
                "duration_tick": duration,
                "end_tick": end,
                "onset_seconds": _round_seconds(onset_seconds),
                "duration_seconds": _round_seconds(end_seconds - onset_seconds),
                "end_seconds": _round_seconds(end_seconds),
                "lyric": lyric,
                "lyric_event_index": None,
                "pairing_ambiguous": False,
            }
            output_notes.append(row)
            track_note_ids.append(note_id)
        output_tracks.append({
            "track_index": track_index,
            "name": track.get("name") if isinstance(track.get("name"), str) else None,
            "instrument_name": None,
            "instrumental": main_ref.get("isInstrumental") is True,
            "channels": [],
            "note_count": len(raw_notes),
            "note_ids": track_note_ids,
            "lyric_count": sum(1 for note in raw_notes if isinstance(note.get("lyrics"), str) and note.get("lyrics")),
            "lyric_events": [
                {"note_index": index, "text": note.get("lyrics")}
                for index, note in enumerate(raw_notes)
                if isinstance(note.get("lyrics"), str) and note.get("lyrics")
            ],
            "end_tick": max((row["end_tick"] for row in output_notes if row["track_index"] == track_index), default=0),
        })

    return {
        "schema_version": _SCORE_SCHEMA_VERSION,
        "format": "svp",
        "source_sha256": source_sha,
        "path": path_text,
        "midi_type": None,
        "ticks_per_beat": _SV_QUARTER,
        "timing": {
            "tick_unit": "SVP positions (705600000 per quarter note)",
            "ticks_per_beat": _SV_QUARTER,
            "seconds_basis": "SVP time.tempo positions",
            "tempo_events": tempo_events,
        },
        "tracks": output_tracks,
        "notes": output_notes,
        "integrity_issues": [],
        "write_supported": False,
        "write_unsupported_reason": "Score worker 不写 SVP：SVP 项目还包含声库、参数曲线和编辑器专用字段，通用 MIDI 补丁无法保持这些不变量。",
        "warnings": ["SVP 读取仅展开各轨 mainGroup.notes；其他分组和编辑器专用字段作为原项目内容保留，但不在本视图展开。"],
    }


def read_score(path) -> dict:
    """Read a MIDI or SVP score into JSON-serializable track and note evidence."""
    source, raw, source_sha = _read_input(path)
    kind = _file_kind(source)
    if kind == "midi":
        parsed = _parse_midi(raw, str(source))
        if parsed.source_sha256 != source_sha:
            raise ValueError("乐谱文件在读取期间发生变化，请重试。")
        return _midi_score(parsed)
    return _svp_score(raw, str(source))
