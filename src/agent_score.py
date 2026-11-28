"""Pure MIDI score reading, review and safe patch business functions.

The module deliberately has no MCP or Qt dependency.  MIDI is the only
writeable score format: SVP projects can be read for inspection, but editing
them requires project-specific serialization that this worker does not offer.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
import io
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any

import mido

from agent_monophony import monophonic_conflicts
from project_score_reader import (
    _NoteRecord,
    _ParsedMidi,
    _as_number,
    _file_kind,
    _midi_score,
    _note_view,
    _parse_midi,
    _read_input,
    _round_seconds,
    _seconds_at,
    _sha256,
    _svp_seconds_at,
    _svp_timeline,
    _tempo_timeline,
    read_score,
    _MAX_TICK,
    _SCORE_SCHEMA_VERSION as _SCHEMA_VERSION,
)


from agent_primitives import canonical_json_bytes as _canonical_json_bytes, io_path as _io_path


_PLAN_KIND = "vwa-score-patch-plan"
_RECEIPT_KIND = "vwa-score-patch-receipt"
_DIFF_SCHEMA = "vwa-note-diff-v1"
_EDIT_FIELDS = ("pitch", "onset_tick", "duration_tick")
_EDIT_KEYS = {"note_id", *_EDIT_FIELDS}
_PLAN_REQUIRED_KEYS = {
    "schema_version",
    "kind",
    "source_sha256",
    "format",
    "midi_type",
    "ticks_per_beat",
    "edits",
    "diff",
    "expected_candidate_sha256",
    "structural_changes",
    "warnings",
    "plan_sha256",
}
_PLAN_OPTIONAL_KEYS = {"move_attached_lyrics"}
_PLAN_KEYS = _PLAN_REQUIRED_KEYS | _PLAN_OPTIONAL_KEYS
_RECEIPT_KEYS = {
    "schema_version",
    "kind",
    "plan_sha256",
    "source_sha256",
    "candidate_path",
    "candidate_sha256",
    "receipt_path",
    "diff",
    "structural_changes",
    "warnings",
    "receipt_sha256",
}


def _canonical_digest(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _sha256(payload)


def _integer_position(value: Any, field_name: str, *, minimum: int = 0) -> int:
    number = _as_number(value, field_name, minimum=minimum)
    if not number.is_integer():
        raise ValueError(f"{field_name} 必须是非负整数位置。")
    result = int(number)
    if result > _MAX_TICK:
        raise ValueError(f"{field_name} 超出标准 MIDI 时间事件范围。")
    return result


def review_score(path) -> dict:
    """Return deterministic review suggestions; hints are never proof of errors."""
    score = read_score(path)
    hints: list[dict[str, Any]] = []
    grouped: dict[tuple[int, Any], list[dict[str, Any]]] = defaultdict(list)
    for note in score["notes"]:
        grouped[(note["track_index"], note["channel"])].append(note)
    for (track_index, channel), notes in sorted(grouped.items(), key=lambda item: (item[0][0], str(item[0][1]))):
        ordered = sorted(notes, key=lambda note: (note["onset_tick"], note["pitch"], note["note_id"]))
        previous = None
        for note in ordered:
            note_ids = [note["note_id"]]
            if note.get("pairing_ambiguous"):
                hints.append({
                    "code": "ambiguous_same_key_overlap",
                    "severity": "warning",
                    "note_ids": note_ids,
                    "track_index": track_index,
                    "channel": channel,
                    "reason": "同轨同通道同音高音符发生重叠，事件配对无法唯一确定；请先手动拆分或关闭重复音符。",
                })
            duration_seconds = note.get("duration_seconds")
            if duration_seconds is not None and duration_seconds < 0.05:
                hints.append({
                    "code": "very_short_duration",
                    "severity": "info",
                    "note_ids": note_ids,
                    "track_index": track_index,
                    "channel": channel,
                    "reason": "该音符短于 50 ms，可能是装饰音、连奏残留或误检；请结合试听核对。",
                    "observed_seconds": duration_seconds,
                })
            if previous is not None and abs(int(note["pitch"]) - int(previous["pitch"])) >= 12:
                hints.append({
                    "code": "large_pitch_leap",
                    "severity": "info",
                    "note_ids": [previous["note_id"], note["note_id"]],
                    "track_index": track_index,
                    "channel": channel,
                    "reason": "相邻音符跨度至少一个八度，可能是正常跳进或八度误识别；请试听确认。",
                    "pitch_delta": int(note["pitch"]) - int(previous["pitch"]),
                })
            previous = note

    # Same-track/different-channel and multi-track overlaps are legal
    # separate target voices. Only a positive overlap inside the exact
    # exporter scope (track_index, channel) is actionable here.
    for conflict in monophonic_conflicts(score):
        hint = dict(conflict)
        hint["reason"] = hint.pop("message")
        hints.append(hint)

    unique: dict[tuple, dict[str, Any]] = {}
    for hint in hints:
        key = (hint["code"], tuple(hint["note_ids"]))
        unique.setdefault(key, hint)
    ordered_hints = [unique[key] for key in sorted(unique, key=lambda row: (row[0], row[1]))]
    for index, hint in enumerate(ordered_hints):
        hint["hint_id"] = f"review-{score['source_sha256'][:16]}-{index}"
    return {
        "schema_version": _SCHEMA_VERSION,
        "format": score["format"],
        "source_sha256": score["source_sha256"],
        "track_count": len(score["tracks"]),
        "note_count": len(score["notes"]),
        "hints": ordered_hints,
        "disclaimer": "以下仅为确定性的复核提示，不代表已经证实音符错误；最终判断应结合试听、原谱和业务上下文。",
    }

def _notes_by_id(parsed: _ParsedMidi) -> dict[str, _NoteRecord]:
    return {note.note_id: note for track in parsed.tracks for note in track.notes}


def _strict_edit_int(value: Any, field_name: str, *, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"编辑字段 {field_name} 必须是整数；布尔值不算整数。")
    if value < minimum or (maximum is not None and value > maximum):
        upper = "" if maximum is None else f"..{maximum}"
        raise ValueError(f"编辑字段 {field_name} 必须是 {minimum}{upper} 范围内的整数。")
    return value


def _normalise_edits(edits: Any, notes: dict[str, _NoteRecord]) -> list[dict[str, Any]]:
    if not isinstance(edits, list) or not edits:
        raise ValueError("edits 必须是非空数组。")
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for index, edit in enumerate(edits):
        if not isinstance(edit, Mapping):
            raise ValueError(f"edits[{index}] 必须是对象。")
        keys = set(edit)
        unsupported = keys - _EDIT_KEYS
        if unsupported:
            raise ValueError(f"edits[{index}] 含不支持字段：{', '.join(sorted(map(str, unsupported)))}。")
        if "note_id" not in keys:
            raise ValueError(f"edits[{index}] 缺少 note_id。")
        note_id = edit.get("note_id")
        if not isinstance(note_id, str) or not note_id:
            raise ValueError(f"edits[{index}].note_id 必须是非空字符串。")
        if note_id in seen:
            raise ValueError(f"重复的 note_id：{note_id}。")
        seen.add(note_id)
        note = notes.get(note_id)
        if note is None:
            raise ValueError(f"未知 note_id：{note_id}。")
        if note.end_tick is None or note.off_event_index is None:
            raise ValueError(f"音符 {note_id} 没有可唯一关闭的事件，无法编辑。")
        changes = keys - {"note_id"}
        if not changes:
            raise ValueError(f"音符 {note_id} 没有提供任何编辑字段。")
        row: dict[str, Any] = {"note_id": note_id}
        if "pitch" in changes:
            pitch = _strict_edit_int(edit["pitch"], "pitch", minimum=0, maximum=127)
            row["pitch"] = pitch
        if "onset_tick" in changes:
            onset = _strict_edit_int(edit["onset_tick"], "onset_tick", minimum=0, maximum=_MAX_TICK)
            row["onset_tick"] = onset
        if "duration_tick" in changes:
            duration = _strict_edit_int(edit["duration_tick"], "duration_tick", minimum=1, maximum=_MAX_TICK)
            row["duration_tick"] = duration
        new_onset = row.get("onset_tick", note.onset_tick)
        new_duration = row.get("duration_tick", note.duration_tick)
        if new_onset + new_duration > _MAX_TICK:
            raise ValueError(f"音符 {note_id} 的结束位置超出标准 MIDI 时间事件范围。")
        rows.append(row)
    rows.sort(key=lambda row: row["note_id"])
    return rows


def _event_fingerprint(message: Any) -> str:
    payload = dict(message.dict())
    payload.pop("time", None)
    try:
        return _canonical_digest(payload)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"MIDI 事件无法稳定序列化：{exc}") from exc


def _build_patch(
    parsed: _ParsedMidi,
    edits: Any,
    *,
    move_attached_lyrics: bool = False,
) -> tuple[dict[str, Any], bytes]:
    if type(move_attached_lyrics) is not bool:
        raise ValueError("move_attached_lyrics 必须是布尔值；布尔值不能由字符串或数字代替。")
    if parsed.integrity_issues:
        first = parsed.integrity_issues[0]
        raise ValueError(f"MIDI 结构不安全，不能规划补丁：{first['message']}")
    notes = _notes_by_id(parsed)
    if any(note.pairing_ambiguous for note in notes.values()):
        raise ValueError("MIDI 存在同轨、同通道、同音高的重叠音符，事件配对有歧义；请先手动拆分或关闭重复音符。")
    for note in notes.values():
        if note.end_tick is not None and note.end_tick <= note.onset_tick:
            raise ValueError(f"音符 {note.note_id} 时长不为正，无法规划补丁。")
    normalized = _normalise_edits(edits, notes)
    effective = []
    unchanged_fields = []
    for edit in normalized:
        note = notes[edit["note_id"]]
        row = {"note_id": edit["note_id"]}
        for field in _EDIT_FIELDS:
            if field in edit:
                if edit[field] == getattr(note, field):
                    unchanged_fields.append({"note_id": note.note_id, "field": field})
                else:
                    row[field] = edit[field]
        if len(row) > 1:
            effective.append(row)

    new_values: dict[str, dict[str, Any]] = {}
    for edit in effective:
        note = notes[edit["note_id"]]
        new_values[note.note_id] = {
            "pitch": edit.get("pitch", note.pitch),
            "onset_tick": edit.get("onset_tick", note.onset_tick),
            "duration_tick": edit.get("duration_tick", note.duration_tick),
            "end_tick": edit.get("onset_tick", note.onset_tick) + edit.get("duration_tick", note.duration_tick),
            "channel": note.channel,
        }

    interval_groups: dict[tuple[int, int, int], list[tuple[int, int, str]]] = defaultdict(list)
    for note in notes.values():
        values = new_values.get(note.note_id)
        if values is None:
            pitch = note.pitch
            onset = note.onset_tick
            duration = note.duration_tick
            end = note.end_tick
        else:
            pitch = values["pitch"]
            onset = values["onset_tick"]
            duration = values["duration_tick"]
            end = values["end_tick"]
        if duration is None or end is None:
            raise ValueError(f"音符 {note.note_id} 缺少完整时长，无法规划补丁。")
        interval_groups[(note.track_index, note.channel, pitch)].append((onset, end, note.note_id))
    for key, intervals in interval_groups.items():
        intervals.sort()
        previous_end = -1
        previous_id = None
        for onset, end, note_id in intervals:
            if previous_id is not None and onset < previous_end:
                raise ValueError(
                    f"补丁会造成轨道 {key[0]}、通道 {key[1]}、音高 {key[2]} 的音符重叠，"
                    "事件配对将不再唯一。"
                )
            previous_end = end
            previous_id = note_id

    event_updates: dict[tuple[int, int], tuple[int, Any]] = {}
    moved_lyrics: list[dict[str, Any]] = []
    if move_attached_lyrics:
        for edit in effective:
            if "onset_tick" not in edit:
                continue
            note = notes[edit["note_id"]]
            track = parsed.tracks[note.track_index]
            new_onset = new_values[note.note_id]["onset_tick"]
            if note.lyric_event_index is not None:
                owners = [
                    candidate
                    for candidate in notes.values()
                    if candidate.track_index == note.track_index
                    and candidate.lyric_event_index == note.lyric_event_index
                ]
                if len(owners) != 1 or owners[0].note_id != note.note_id:
                    raise ValueError(
                        f"音符 {note.note_id} 的歌词归属不唯一；拒绝猜测并移动歌词。"
                    )
                lyric_event = track.events[note.lyric_event_index]
                if lyric_event.message.type != "lyrics":
                    raise ValueError(
                        f"音符 {note.note_id} 关联事件不是唯一 lyrics 事件；拒绝移动歌词。"
                    )
                event_updates[(track.index, note.lyric_event_index)] = (
                    new_onset,
                    lyric_event.message,
                )
                moved_lyrics.append({
                    "note_id": note.note_id,
                    "track_index": note.track_index,
                    "channel": note.channel,
                    "lyric_event_index": note.lyric_event_index,
                    "text": lyric_event.message.text,
                    "before_tick": lyric_event.tick,
                    "after_tick": new_onset,
                    "association": "unique",
                })
            else:
                following_onsets = sorted(
                    candidate.onset_tick
                    for candidate in notes.values()
                    if candidate.track_index == note.track_index
                    and candidate.onset_tick > note.onset_tick
                )
                following = following_onsets[0] if following_onsets else track.end_tick + 1
                nearby = [
                    row for row in track.lyrics
                    if note.onset_tick <= int(row["tick"]) < following
                ]
                if nearby:
                    raise ValueError(
                        f"音符 {note.note_id} 的歌词归属不唯一；拒绝猜测并移动歌词。"
                    )

    for edit in effective:
        note = notes[edit["note_id"]]
        track = parsed.tracks[note.track_index]
        values = new_values[note.note_id]
        on_event = track.events[note.on_event_index]
        off_event = track.events[note.off_event_index]
        on_message = on_event.message
        off_message = off_event.message
        if "pitch" in edit:
            on_message = on_message.copy(note=values["pitch"])
            off_message = off_message.copy(note=values["pitch"])
        event_updates[(note.track_index, note.on_event_index)] = (values["onset_tick"], on_message)
        event_updates[(note.track_index, note.off_event_index)] = (values["end_tick"], off_message)

    new_midi = mido.MidiFile(
        type=parsed.midi.type,
        ticks_per_beat=parsed.midi.ticks_per_beat,
        charset="utf8",
    )
    expected_events: list[list[tuple[int, str]]] = []
    reordered_tracks: list[int] = []
    eot_changes: list[dict[str, int]] = []
    for track in parsed.tracks:
        eot_event_index = len(track.messages) - 1
        items = []
        original_order = []
        for event in track.events[:-1]:
            tick, message = event_updates.get((track.index, event.event_index), (event.tick, event.message))
            items.append((tick, event.event_index, message))
            original_order.append(event.event_index)
        items.sort(key=lambda row: (row[0], row[1]))
        if [row[1] for row in items] != original_order:
            reordered_tracks.append(track.index)
        last_tick = 0
        new_track = mido.MidiTrack()
        expected = []
        for tick, event_index, message in items:
            delta = tick - last_tick
            if delta < 0 or delta > _MAX_TICK:
                raise ValueError(f"轨道 {track.index} 的补丁产生无效 delta tick。")
            saved_message = message.copy(time=delta)
            new_track.append(saved_message)
            expected.append((tick, _event_fingerprint(saved_message)))
            last_tick = tick
        eot_tick = max(track.end_tick, last_tick)
        eot_delta = eot_tick - last_tick
        if eot_delta < 0 or eot_delta > _MAX_TICK:
            raise ValueError(f"轨道 {track.index} 的结束事件时间无效。")
        eot_message = track.messages[eot_event_index].copy(time=eot_delta)
        new_track.append(eot_message)
        expected.append((eot_tick, _event_fingerprint(eot_message)))
        expected_events.append(expected)
        if eot_tick != track.end_tick:
            eot_changes.append({
                "track_index": track.index,
                "before_tick": track.end_tick,
                "after_tick": eot_tick,
            })
        new_midi.tracks.append(new_track)

    buffer = io.BytesIO()
    try:
        new_midi.save(file=buffer)
    except (OSError, ValueError, UnicodeError) as exc:
        raise ValueError(f"生成候选 MIDI 失败：{exc}") from exc
    candidate_bytes = buffer.getvalue()
    if not effective:
        _, original_bytes, current_sha = _read_input(Path(parsed.path_text))
        if current_sha != parsed.source_sha256:
            raise ValueError("源文件 SHA-256 已变化；请重新 read_score 后再规划补丁。")
        candidate_bytes = original_bytes
    candidate_parsed = _parse_midi(candidate_bytes, "<candidate>")
    if candidate_parsed.integrity_issues:
        raise ValueError("候选 MIDI 未通过结构验证，已拒绝生成计划。")
    if any(note.pairing_ambiguous for note in _notes_by_id(candidate_parsed).values()):
        raise ValueError("候选 MIDI 产生音符配对歧义，已拒绝生成计划。")
    if len(candidate_parsed.tracks) != len(parsed.tracks):
        raise ValueError("候选 MIDI 丢失轨道，已拒绝生成计划。")
    for track_index, candidate_track in enumerate(candidate_parsed.tracks):
        actual = [(event.tick, _event_fingerprint(event.message)) for event in candidate_track.events]
        if actual != expected_events[track_index]:
            raise ValueError(f"候选 MIDI 轨道 {track_index} 未无损保留全部事件，已拒绝生成计划。")

    expected_notes = []
    actual_notes = []
    for note in notes.values():
        values = new_values.get(note.note_id)
        if values is None:
            expected_notes.append((note.track_index, note.channel, note.pitch, note.onset_tick, note.end_tick))
        else:
            expected_notes.append((
                note.track_index,
                note.channel,
                values["pitch"],
                values["onset_tick"],
                values["end_tick"],
            ))
    candidate_notes_by_id = _notes_by_id(candidate_parsed)
    for note in candidate_notes_by_id.values():
        actual_notes.append((note.track_index, note.channel, note.pitch, note.onset_tick, note.end_tick))
    if sorted(expected_notes) != sorted(actual_notes):
        raise ValueError("候选 MIDI 的音符语义与计划不一致，已拒绝生成计划。")

    if move_attached_lyrics:
        candidate_by_identity = {
            (note.track_index, note.ordinal): note
            for note in candidate_notes_by_id.values()
        }
        for note in notes.values():
            candidate_note = candidate_by_identity.get((note.track_index, note.ordinal))
            if candidate_note is None:
                raise ValueError(
                    f"候选 MIDI 无法定位音符 {note.note_id}，拒绝验证歌词移动。"
                )
            if note.lyric_event_index is None:
                if candidate_note.lyric_event_index is not None:
                    raise ValueError(
                        "候选 MIDI 把原本非唯一的歌词重新关联到音符；拒绝不安全归属。"
                    )
                continue
            source_event = parsed.tracks[note.track_index].events[note.lyric_event_index]
            expected_onset = new_values.get(
                note.note_id,
                {"onset_tick": note.onset_tick},
            )["onset_tick"]
            if (
                candidate_note.onset_tick != expected_onset
                or candidate_note.lyric_event_index is None
                or candidate_note.lyric != source_event.message.text
            ):
                raise ValueError(
                    f"音符 {note.note_id} 的歌词在候选中未保持唯一归属；拒绝生成计划。"
                )
            candidate_event = candidate_parsed.tracks[
                candidate_note.track_index
            ].events[candidate_note.lyric_event_index]
            if (
                candidate_event.tick != expected_onset
                or candidate_event.message.type != "lyrics"
                or candidate_event.message.text != source_event.message.text
            ):
                raise ValueError(
                    f"音符 {note.note_id} 的歌词事件未移动到目标 onset；拒绝生成计划。"
                )

    operations = []
    computed_changes = []
    for edit in effective:
        note = notes[edit["note_id"]]
        before = {
            "pitch": note.pitch,
            "onset_tick": note.onset_tick,
            "duration_tick": note.duration_tick,
            "end_tick": note.end_tick,
        }
        after = dict(before, **{key: value for key, value in edit.items() if key != "note_id"})
        for field_name in _EDIT_FIELDS:
            if field_name in edit:
                operations.append({
                    "op": "replace",
                    "path": f"/notes/{note.note_id}/{field_name}",
                    "note_id": note.note_id,
                    "field": field_name,
                    "before": before[field_name],
                    "after": edit[field_name],
                })
        if "onset_tick" in edit or "duration_tick" in edit:
            computed_changes.append({
                "note_id": note.note_id,
                "before_end_tick": note.end_tick,
                "after_end_tick": new_values[note.note_id]["end_tick"],
            })

    if move_attached_lyrics:
        warnings = [
            "本计划修改列出的音符事件；仅在显式启用时移动已证明唯一归属的歌词事件，其余音频与 meta/事件保持原值。",
        ]
    else:
        warnings = [
            "本计划只修改列出的音符事件；tempo、轨道、通道、力度、歌词和其余 meta/事件保持原值。",
        ]
    if any("onset_tick" in edit or "duration_tick" in edit for edit in effective):
        if move_attached_lyrics:
            warnings.append("歌词移动仅限原本唯一关联到时间被编辑音符的 lyrics 事件；歧义会拒绝计划。")
        else:
            warnings.append("时间编辑不会移动歌词或其他 meta 事件；读取结果中的歌词关联提示可能随音符重排而变化。")
    if eot_changes:
        warnings.append("为容纳延长的音符，end_of_track 的绝对位置随之顺延；其 meta 内容不变。")
    structural_changes = {
        "end_of_track": eot_changes,
        "reordered_tracks": reordered_tracks,
        "computed_note_changes": computed_changes,
    }
    if move_attached_lyrics:
        structural_changes["moved_attached_lyrics"] = moved_lyrics
    plan_payload = {
        "schema_version": _SCHEMA_VERSION,
        "kind": _PLAN_KIND,
        "source_sha256": parsed.source_sha256,
        "format": "midi",
        "midi_type": parsed.midi.type,
        "ticks_per_beat": parsed.midi.ticks_per_beat,
        "edits": normalized,
        "diff": {
            "schema": _DIFF_SCHEMA,
            "operations": operations,
            "computed_changes": computed_changes,
            "changed_count": len(operations),
            "unchanged_count": len(unchanged_fields),
            "unchanged_fields": unchanged_fields,
        },
        "expected_candidate_sha256": _sha256(candidate_bytes),
        "structural_changes": structural_changes,
        "warnings": warnings,
    }
    if move_attached_lyrics:
        plan_payload["move_attached_lyrics"] = True
    plan = dict(plan_payload)
    plan["plan_sha256"] = _canonical_digest(plan_payload)
    return plan, candidate_bytes


def _normalise_sha(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in value):
        raise ValueError(f"{field_name} 必须是 64 位十六进制 SHA-256。")
    return value.lower()


def plan_patch(
    path,
    expected_sha256,
    edits,
    move_attached_lyrics=False,
) -> dict:
    """Plan strict note edits; attached lyrics move only when explicitly requested."""
    if type(move_attached_lyrics) is not bool:
        raise ValueError("move_attached_lyrics 必须是布尔值。")
    source, raw, source_sha = _read_input(path)
    if _file_kind(source) != "midi":
        raise ValueError("Score worker 只支持写入标准 MIDI；SVP 写入不受支持。")
    expected = _normalise_sha(expected_sha256, "expected_sha256")
    if source_sha != expected:
        raise ValueError("源文件 SHA-256 已变化；请重新 read_score 后再规划补丁。")
    parsed = _parse_midi(raw, str(source))
    if parsed.source_sha256 != source_sha:
        raise ValueError("源文件在规划期间发生变化，请重试。")
    plan, _candidate_bytes = _build_patch(
        parsed,
        edits,
        move_attached_lyrics=move_attached_lyrics,
    )
    return plan


def _publish_exclusive(path: Path, data: bytes) -> None:
    """Publish complete bytes without replacing an existing target.

    Hard links provide atomic no-overwrite creation on both supported
    platforms.  Some Windows managed sandboxes reject hard links, so Windows
    falls back to os.rename, whose Win32 destination-exists behavior rejects
    replacement.  POSIX never uses rename here because it can replace a file.
    """
    path = _io_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(str(temporary), str(path))
            return
        except FileExistsError:
            return
        except OSError as link_error:
            if os.name != "nt":
                raise ValueError(f"无法原子发布候选文件：{link_error}") from link_error
            # Check immediately before rename.  The caller still performs the
            # full-byte verification after publication.
            try:
                if os.path.lexists(path):
                    return
            except (AttributeError, OSError) as lexists_error:
                raise ValueError(f"无法安全检查发布目标：{lexists_error}") from lexists_error
        try:
            os.rename(str(temporary), str(path))
        except FileExistsError:
            return
        except OSError as rename_error:
            raise ValueError(f"无法通过 Windows 原子重命名发布候选文件：{rename_error}") from rename_error
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _existing_file(path: Path, label: str) -> bytes | None:
    path = _io_path(path)
    if path.is_symlink():
        raise ValueError(f"{label} 是符号链接，拒绝信任可能指向别处的文件。")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f"{label} 已存在但不是普通文件。")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ValueError(f"无法校验已有 {label}：{exc}") from exc


def apply_patch(path, plan, output_directory) -> dict:
    """Apply a verified plan to an independently named candidate and receipt."""
    if not isinstance(plan, Mapping):
        raise ValueError("plan 必须是对象。")
    supplied_plan = dict(plan)
    supplied_keys = set(supplied_plan)
    missing = sorted(_PLAN_REQUIRED_KEYS - supplied_keys)
    extra = sorted(supplied_keys - _PLAN_KEYS)
    if missing or extra:
        raise ValueError(f"plan 字段不完整或不支持；缺少={missing}，额外={extra}。")
    move_attached_lyrics = supplied_plan.get("move_attached_lyrics", False)
    if type(move_attached_lyrics) is not bool:
        raise ValueError("plan.move_attached_lyrics 必须是布尔值。")
    if "move_attached_lyrics" in supplied_plan and move_attached_lyrics is not True:
        raise ValueError("显式提供的 plan.move_attached_lyrics 只能为 true。")
    if (type(supplied_plan.get("schema_version")) is not int
            or supplied_plan.get("schema_version") != _SCHEMA_VERSION
            or supplied_plan.get("kind") != _PLAN_KIND):
        raise ValueError("plan schema 或 kind 无效。")
    plan_sha = _normalise_sha(supplied_plan.get("plan_sha256"), "plan_sha256")
    plan_payload = {key: value for key, value in supplied_plan.items() if key != "plan_sha256"}
    try:
        actual_plan_sha = _canonical_digest(plan_payload)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"plan 不是完整、有限的 JSON 对象：{exc}") from exc
    if plan_sha != actual_plan_sha:
        raise ValueError("plan_sha256 与完整计划内容不匹配；计划已损坏或被篡改。")
    source_sha = _normalise_sha(supplied_plan.get("source_sha256"), "source_sha256")
    _normalise_sha(supplied_plan.get("expected_candidate_sha256"), "expected_candidate_sha256")

    source, raw, current_sha = _read_input(path)
    if _file_kind(source) != "midi":
        raise ValueError("Score worker 只支持写入标准 MIDI；SVP 写入不受支持。")
    if current_sha != source_sha:
        raise ValueError("当前源文件 SHA-256 与计划不一致；请重新 read_score 和 plan_patch。")
    parsed = _parse_midi(raw, str(source))
    regenerated, candidate_bytes = _build_patch(
        parsed,
        supplied_plan["edits"],
        move_attached_lyrics=move_attached_lyrics,
    )
    if regenerated != supplied_plan:
        raise ValueError("计划与当前源文件重新计算的结果不一致；请拒绝该计划。")

    if output_directory is None or isinstance(output_directory, bool):
        raise ValueError("output_directory 必须是目录路径。")
    try:
        if isinstance(output_directory, str) and not output_directory:
            raise ValueError("output_directory 不能为空。")
        output_root = Path(output_directory)
        if _io_path(output_root).exists() and not _io_path(output_root).is_dir():
            raise ValueError("output_directory 已存在但不是目录。")
        _io_path(output_root).mkdir(parents=True, exist_ok=True)
        output_root = output_root.resolve()
    except ValueError:
        raise
    except (TypeError, OSError) as exc:
        raise ValueError(f"output_directory 无效：{exc}") from exc

    candidate_path = (output_root / f"vwa-score-{plan_sha}.mid").resolve()
    receipt_path = (output_root / f"vwa-score-{plan_sha}.mid.receipt.json").resolve()
    if candidate_path == source or receipt_path == source:
        raise ValueError("候选路径与源文件冲突；拒绝覆盖源文件。")
    candidate_sha = _sha256(candidate_bytes)
    if candidate_sha != supplied_plan["expected_candidate_sha256"]:
        raise ValueError("重新生成的候选 SHA-256 与计划不一致。")

    receipt_payload = {
        "schema_version": _SCHEMA_VERSION,
        "kind": _RECEIPT_KIND,
        "plan_sha256": plan_sha,
        "source_sha256": source_sha,
        "candidate_path": str(candidate_path),
        "candidate_sha256": candidate_sha,
        "receipt_path": str(receipt_path),
        "diff": supplied_plan["diff"],
        "structural_changes": supplied_plan["structural_changes"],
        "warnings": supplied_plan["warnings"],
    }
    receipt = dict(receipt_payload)
    receipt["receipt_sha256"] = _canonical_digest(receipt_payload)
    receipt_bytes = _canonical_json_bytes(receipt, pretty=True)

    existing_candidate = _existing_file(candidate_path, "候选文件")
    if existing_candidate is not None and existing_candidate != candidate_bytes:
        raise ValueError("候选路径已有不同内容，拒绝覆盖或信任该碰撞。")
    existing_receipt = _existing_file(receipt_path, "receipt")
    if existing_receipt is not None:
        try:
            existing_receipt_value = json.loads(existing_receipt.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"已有 receipt 不是有效 UTF-8 JSON：{exc}") from exc
        if existing_receipt_value != receipt:
            raise ValueError("已有 receipt 与当前计划不一致；拒绝覆盖或信任该碰撞。")

    _, _, before_publish_sha = _read_input(source)
    if before_publish_sha != source_sha:
        raise ValueError("源文件在应用前发生变化；未发布候选。")
    if existing_candidate is None:
        _publish_exclusive(candidate_path, candidate_bytes)
    if existing_receipt is None:
        _publish_exclusive(receipt_path, receipt_bytes)
    published_candidate = _existing_file(candidate_path, "候选文件")
    published_receipt = _existing_file(receipt_path, "receipt")
    if published_candidate != candidate_bytes:
        raise ValueError("候选发布后校验失败；文件中内容不匹配。")
    if published_receipt != receipt_bytes:
        raise ValueError("receipt 发布后校验失败；文件中内容不匹配。")
    _, _, after_publish_sha = _read_input(source)
    if after_publish_sha != source_sha:
        raise ValueError("源文件在应用期间发生变化；拒绝返回不可再验证的 receipt。")
    return receipt
