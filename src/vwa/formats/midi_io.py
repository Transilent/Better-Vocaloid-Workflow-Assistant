"""Read and write UTF-8 MIDI with the bundled mido implementation."""
import bisect
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
import io
from pathlib import Path


MAX_DELTA_TICKS = 0x0FFFFFFF
DEFAULT_TEMPO_US = 500_000


def is_note_on(message) -> bool:
    """Return True when a MIDI message starts a note (note_on with positive velocity)."""
    return message.type == 'note_on' and message.velocity > 0


def is_note_off(message) -> bool:
    """Return True when a MIDI message releases a note (note_off or zero-velocity note_on)."""
    return message.type == 'note_off' or (message.type == 'note_on' and message.velocity == 0)


def build_tempo_timeline(
    tempo_events,
    ticks_per_beat: int,
    *,
    default_tempo: int = DEFAULT_TEMPO_US,
    record_seconds: bool = False,
):
    """Build monotonic ``(positions, points)`` arrays mapping MIDI ticks to seconds."""
    positions = [0]
    points = [(0.0, int(default_tempo))]
    current_tick = 0
    current_seconds = 0.0
    current_tempo = int(default_tempo)
    for row in tempo_events:
        tick = int(row['tick'])
        next_tempo = int(row['tempo_microseconds_per_quarter'])
        if tick < current_tick:
            raise ValueError('MIDI tempo 事件时间顺序无效。')
        current_seconds += (tick - current_tick) * current_tempo / (ticks_per_beat * 1_000_000.0)
        current_tick = tick
        current_tempo = next_tempo
        if positions[-1] == tick:
            points[-1] = (current_seconds, current_tempo)
        else:
            positions.append(tick)
            points.append((current_seconds, current_tempo))
        if record_seconds:
            row['seconds'] = round(float(current_seconds), 9)
    return positions, points


def tick_to_seconds(tick: int, positions, points, ticks_per_beat: int) -> float:
    """Evaluate seconds at ``tick`` on a timeline returned by ``build_tempo_timeline``."""
    point_index = max(0, bisect.bisect_right(positions, tick) - 1)
    start_seconds, tempo = points[point_index]
    start_tick = positions[point_index]
    return start_seconds + (tick - start_tick) * tempo / (ticks_per_beat * 1_000_000.0)


@dataclass
class PairedMidiNote:
    channel: int
    pitch: int
    velocity: int
    start: float | int
    end: float | int | None
    on_event_index: int
    off_event_index: int | None = None
    ordinal: int = 0
    pairing_ambiguous: bool = False


def pair_track_notes(events, *, strict: bool = False, fifo: bool = True, close_unclosed: bool = False):
    """Pair note_on/note_off events from ``(position, event_index, message)`` triples.

    Returns ``(paired_notes, unclosed_notes, orphan_offs, channels)`` where each
    orphan off is ``(position, event_index, channel, pitch)``.
    """
    active = defaultdict(deque)
    paired = []
    orphan_offs = []
    channels = set()
    ordinal = 0
    max_position = 0
    for position, event_index, message in events:
        if position > max_position:
            max_position = position
        if is_note_on(message):
            channels.add(message.channel)
            key = (message.channel, message.note)
            if strict and active[key]:
                raise ValueError(f'MIDI 同音符重复开启而未关闭：{message.note} @ {float(position):.3f}s')
            note = PairedMidiNote(
                channel=message.channel,
                pitch=message.note,
                velocity=message.velocity,
                start=position,
                end=None,
                on_event_index=event_index,
                ordinal=ordinal,
            )
            if fifo:
                if active[key]:
                    note.pairing_ambiguous = True
                    for prior in active[key]:
                        prior.pairing_ambiguous = True
                active[key].append(note)
            else:
                active[key].clear()
                active[key].append(note)
            ordinal += 1
        elif is_note_off(message):
            channels.add(message.channel)
            key = (message.channel, message.note)
            queue = active[key]
            if not queue:
                if strict:
                    raise ValueError(f'MIDI 音符关闭前没有开启：{message.note}')
                orphan_offs.append((position, event_index, message.channel, message.note))
                continue
            if len(queue) > 1:
                for pending in queue:
                    pending.pairing_ambiguous = True
            note = queue.popleft()
            if position <= note.start:
                if strict:
                    raise ValueError('MIDI 存在长度为零或倒序音符。')
                if close_unclosed:
                    continue
            note.end = position
            note.off_event_index = event_index
            paired.append(note)
    unclosed = [note for queue in active.values() for note in queue]
    if strict and unclosed:
        raise ValueError('MIDI 存在未关闭的音符。')
    if not strict and close_unclosed and unclosed:
        fallback_delta = 1 if isinstance(max_position, int) else 0.05
        for note in unclosed:
            note.end = max_position if max_position > note.start else note.start + fallback_delta
            paired.append(note)
        unclosed = []
    return paired, unclosed, orphan_offs, channels


def read_midi(source, *, strict=False, charset='utf8'):
    import mido

    if isinstance(source, bytes):
        midi = mido.MidiFile(file=io.BytesIO(source), charset=charset, clip=False)
    else:
        midi = mido.MidiFile(str(source), charset=charset, clip=False)
    if strict:
        validate_midi(midi)
    else:
        for track in midi.tracks:
            if not track or track[-1].type != 'end_of_track':
                track.append(mido.MetaMessage('end_of_track', time=0))
    return midi


def new_midi(**options):
    import mido

    return mido.MidiFile(charset='utf8', **options)


def write_midi(midi, destination):
    midi.save(filename=str(destination))


def validate_midi(midi):
    if midi.type not in (0, 1):
        raise ValueError('仅支持使用同一时间轴的 MIDI 0 和 1 格式。')
    if type(midi.ticks_per_beat) is not int or not 0 < midi.ticks_per_beat < 32768:
        raise ValueError('MIDI 时间分辨率超出支持范围。')
    if not midi.tracks or (midi.type == 0 and len(midi.tracks) != 1):
        raise ValueError('MIDI 轨道布局无效。')
    for track in midi.tracks:
        end = [i for i, message in enumerate(track) if message.type == 'end_of_track']
        if not track or end != [len(track) - 1]:
            raise ValueError('每条 MIDI 轨必须以唯一的轨道结束事件收尾。')
        if any(type(message.time) is not int or not 0 <= message.time <= MAX_DELTA_TICKS for message in track):
            raise ValueError('MIDI 时间事件超出标准文件范围。')


def midi_event_profile(midi):
    """Summary from the actual SMF events, with no text decoding or channel guessing."""
    profiles = []
    for track in midi.tracks:
        counts = Counter(message.type for message in track)
        attacks = [message for message in track if message.type == 'note_on' and message.velocity > 0]
        profiles.append({
            'events': dict(counts), 'attacks': len(attacks),
            'velocities': sorted({m.velocity for m in attacks}),
            'channels': sorted({m.channel for m in track if hasattr(m, 'channel')}),
        })
    return {'type': midi.type, 'ppq': midi.ticks_per_beat, 'tracks': profiles}


def select_midi_events(midi, selected, *, strip_pitch=False):
    """Return expected MIDI tracks; never split a physical track into channels.

    In SMF Type 1 files, separate vocal/instrument tracks routinely all use
    Channel 0, so shared channels across distinct physical tracks are allowed.
    """
    keep = set(selected)
    profiles = midi_event_profile(midi)['tracks']
    valid = {i for i, p in enumerate(profiles) if p['attacks']}
    if not keep or not keep <= valid:
        raise ValueError('选中的 MIDI 音符轨不存在，请重新载入。')
    keep.update(set(range(len(profiles))) - valid)  # conductor and setup lanes
    expected = []
    dropped_bends = 0
    for i, track in enumerate(midi.tracks):
        if i not in keep:
            continue
        out = []
        delta = 0
        for message in track:
            if strip_pitch and message.type == 'pitchwheel':
                delta += message.time
                dropped_bends += 1
                continue
            if delta:
                if message.time + delta > MAX_DELTA_TICKS:
                    raise ValueError('删除弯音后 MIDI 事件间距超限，未另存。')
                message = message.copy(time=message.time + delta)
                delta = 0
            out.append(message)
        expected.append(out)
    return expected, tuple(sorted(keep)), dropped_bends


def review_midi_notes(path):
    """Read note times and nearby lyric events on the existing seconds timeline."""
    midi = read_midi(path, strict=False)
    seconds = 0.0
    events, lyrics = [], []
    for event_index, message in enumerate(midi):
        seconds += message.time
        if message.type == 'lyrics' and message.text:
            lyrics.append((seconds, message.text))
        elif is_note_on(message) or is_note_off(message):
            events.append((seconds, event_index, message))
    paired, _, _, _ = pair_track_notes(events, strict=False, fifo=False, close_unclosed=True)
    notes = [{'start': item.start, 'end': item.end, 'pitch': item.pitch, 'lyric': ''} for item in paired]
    notes.sort(key=lambda note: (note['start'], note['pitch']))
    for time, lyric in lyrics:
        candidates = [note for note in notes if note['start'] - .03 <= time < note['end']]
        if candidates:
            candidates[0]['lyric'] = lyric
    return notes


def write_review_csv(path, items):
    import csv
    with Path(path).open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['声部', '开始秒数', '结束秒数', 'MIDI音高', '原因'])
        for item in items:
            writer.writerow([item.get('voice', ''), round(item['start'], 4),
                             round(item['end'], 4), item['pitch'], item['reason']])


def inspect_midi(path, allow_empty=False, *, language=None, strict=False):
    midi = read_midi(path, strict=strict)
    seconds = 0.0
    lyric_count = 0
    word_count = 0
    events = []
    if language == 'en':
        from vwa.preparation.preparation_languages import english_words
    for event_index, message in enumerate(midi):
        seconds += message.time
        if message.type == "lyrics" and message.text:
            lyric_count += 1
            if language == 'en' and english_words(message.text):
                word_count += 1
        if is_note_on(message) or is_note_off(message):
            events.append((seconds, event_index, message))
    paired, _, _, _ = pair_track_notes(events, strict=strict, fifo=True, close_unclosed=not strict)
    notes = [{
        "pitch": item.pitch,
        "start": item.start,
        "end": item.end,
        "duration": item.end - item.start,
        "channel": item.channel,
    } for item in paired]
    if not notes and not allow_empty:
        raise ValueError("MIDI 没有音符，请检查音频或模型参数。")
    notes.sort(key=lambda n: (n["start"], n["pitch"]))
    hints = []
    for index, note in enumerate(notes):
        reasons = []
        if note["duration"] < 0.06:
            reasons.append("极短音符，请核对装饰音或误检")
        if index and abs(note["pitch"] - notes[index-1]["pitch"]) >= 12:
            reasons.append("较前音跳进至少八度，请核对音高")
        if reasons:
            hints.append({**note, "reason": "；".join(reasons)})
    return {"notes": len(notes), "lyrics_events": lyric_count,
            **({'word_events': word_count} if language == 'en' else {}),
            "format": midi.type, "tracks": len(midi.tracks), "lyric_encoding": "utf-8",
            "first_note_seconds": notes[0]["start"] if notes else None,
            "last_note_seconds": max((n["end"] for n in notes), default=0),
            "last_event_seconds": seconds,
            "pitch_range": [min(n["pitch"] for n in notes), max(n["pitch"] for n in notes)] if notes else None,
            "pitch_counts": dict(sorted(Counter(n["pitch"] for n in notes).items())),
            "review_hints": hints}


def merge_voice_review_items(voices_reports, *, limit=60):
    """Merge multi-voice review items with balanced per-voice quotas so noisy backing never starves lead."""
    severity_rank = {'high': 0, 'medium': 1, 'low': 2}

    def sort_key(item):
        return (
            item.get('tier') == 'secondary',
            severity_rank.get(item.get('severity'), 1),
            item['start'],
        )

    buckets = {}
    for voice, details in (voices_reports or {}).items():
        raw_items = details.get('review_items', details.get('review_hints', [])) if isinstance(details, dict) else []
        buckets[voice] = sorted(({**note, 'voice': voice} for note in raw_items), key=sort_key)

    total = sum(len(rows) for rows in buckets.values())
    upstream_truncated = any(
        isinstance(details, dict) and details.get('review_summary', {}).get('truncated', False)
        for details in (voices_reports or {}).values()
    )
    if len(buckets) <= 1 or total <= limit:
        merged = [item for rows in buckets.values() for item in rows]
        merged.sort(key=sort_key)
        return merged[:limit], total > limit or upstream_truncated

    priority_order = [v for v in ('lead', 'vocals') if v in buckets] + [
        v for v in buckets if v not in ('lead', 'vocals')
    ]
    cursors = {v: 0 for v in priority_order}
    selected = []
    while len(selected) < limit:
        progressed = False
        for voice in priority_order:
            idx = cursors[voice]
            rows = buckets[voice]
            if idx < len(rows):
                selected.append(rows[idx])
                cursors[voice] = idx + 1
                progressed = True
                if len(selected) >= limit:
                    break
        if not progressed:
            break
    selected.sort(key=sort_key)
    return selected, True


def merge_voices(sources, destination, job=None, expected_sha256=None, *, bpm=None):
    import mido

    from vwa.formats.music_timing import effective_bpm
    value = effective_bpm({'bpm': bpm})
    tempo = mido.bpm2tempo(value)
    result = new_midi(type=1, ticks_per_beat=480)
    result.tracks.append(mido.MidiTrack([
        mido.MetaMessage("track_name", name="Tempo", time=0),
        mido.MetaMessage("set_tempo", tempo=tempo, time=0),
        mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0),
        mido.MetaMessage("end_of_track", time=0),
    ]))
    reports = []
    last_tick = 0
    for channel, (name, path) in enumerate(sources):
        source = read_midi(path, strict=False)
        track = mido.MidiTrack([mido.MetaMessage("track_name", name=name, time=0)])
        seconds = 0.0
        previous_tick = 0
        count = 0
        # MidiFile iteration converts all input tempo changes/PPQ to seconds.
        for message in source:
            seconds += message.time
            if message.type in ("set_tempo", "time_signature", "track_name", "end_of_track"):
                continue
            tick = round(mido.second2tick(seconds, result.ticks_per_beat, tempo))
            changes = {"time": tick - previous_tick}
            if not message.is_meta and hasattr(message, "channel"):
                changes["channel"] = channel
            track.append(message.copy(**changes))
            previous_tick = tick
            if message.type == "note_on" and message.velocity > 0:
                count += 1
        track.append(mido.MetaMessage("end_of_track", time=0))
        result.tracks.append(track)
        last_tick = max(last_tick, previous_tick)
        reports.append({"name": name, "notes": count, "source": str(path), "channel": channel})
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    result.tracks[0][-1] = mido.MetaMessage("end_of_track", time=last_tick)
    temporary = destination.with_name(destination.name + ".vwa-partial")
    warnings = []
    try:
        write_midi(result, temporary)
        inspected = inspect_midi(temporary, allow_empty=True)
        if inspected['notes'] == 0:
            warnings.append('合并后的 MIDI 暂无检测到的人声音符，已保留空轨道。')
        from vwa.app.common import preserve_changed_file, file_hash
        preserved = preserve_changed_file(job or destination.parent,destination,expected_sha256,file_hash(temporary))
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return {"format": 1, "voice_tracks": reports, "tempo": value,
            "ticks_per_beat": 480, "timeline_offset_seconds": 0, 'preserved_copy': preserved,
            **({'warnings': warnings} if warnings else {})}
