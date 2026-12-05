"""Read and write UTF-8 MIDI with the bundled mido implementation."""
from collections import Counter
import io
from pathlib import Path


MAX_DELTA_TICKS = 0x0FFFFFFF


def read_midi(source, *, strict=False, charset='utf8'):
    import mido

    if isinstance(source, bytes):
        midi = mido.MidiFile(file=io.BytesIO(source), charset=charset, clip=False)
    else:
        midi = mido.MidiFile(str(source), charset=charset, clip=False)
    if strict:
        validate_midi(midi)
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
    """Return expected MIDI tracks; never split a physical track into channels."""
    keep = set(selected)
    profiles = midi_event_profile(midi)['tracks']
    valid = {i for i, p in enumerate(profiles) if p['attacks']}
    if not keep or not keep <= valid:
        raise ValueError('选中的 MIDI 音符轨不存在，请重新载入。')
    keep.update(set(range(len(profiles))) - valid)  # conductor and setup lanes
    kept_channels = {ch for i in keep for ch in profiles[i]['channels']}
    track_local_meta = {'track_name', 'instrument_name', 'lyrics', 'end_of_track'}
    for i, track in enumerate(midi.tracks):
        if i in keep:
            continue
        if any((m.is_meta and m.type not in track_local_meta)
               or (not m.is_meta and getattr(m, 'channel', None) in kept_channels | {None})
               for m in track):
            raise ValueError('不能安全拆分 MIDI：未选轨包含全局事件或与保留轨共用通道。请保留这些轨道。')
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
    midi = read_midi(path, strict=True)
    seconds = 0.
    active, notes, lyrics = {}, [], []
    for message in midi:
        seconds += message.time
        if message.type == 'lyrics' and message.text:
            lyrics.append((seconds, message.text))
        elif message.type == 'note_on' and message.velocity > 0:
            active[(message.channel, message.note)] = seconds
        elif message.type == 'note_off' or (message.type == 'note_on' and message.velocity == 0):
            start = active.pop((message.channel, message.note), None)
            if start is not None:
                notes.append({'start': start, 'end': seconds, 'pitch': message.note, 'lyric': ''})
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


def inspect_midi(path, allow_empty=False, *, language=None):
    midi = read_midi(path, strict=True)
    notes = []
    active = {}
    seconds = 0.0
    lyric_count = 0
    word_count = 0
    if language == 'en':
        from vwa.preparation.preparation_languages import english_words
    for message in midi:
        seconds += message.time
        if message.type == "lyrics" and message.text:
            lyric_count += 1
            if language == 'en' and english_words(message.text):
                word_count += 1
        if message.type == "note_on" and message.velocity > 0:
            key = (message.channel, message.note)
            if key in active:
                raise ValueError(f"MIDI 同音符重复开启而未关闭：{message.note} @ {seconds:.3f}s")
            active[key] = seconds
        elif message.type == "note_off" or (message.type == "note_on" and message.velocity == 0):
            key = (message.channel, message.note)
            if key not in active:
                raise ValueError(f"MIDI 音符关闭前没有开启：{message.note}")
            start = active.pop(key)
            if seconds <= start:
                raise ValueError("MIDI 存在长度为零或倒序音符。")
            notes.append({"pitch": message.note, "start": start, "end": seconds,
                          "duration": seconds - start, "channel": message.channel})
    if active:
        raise ValueError("MIDI 存在未关闭的音符。")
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
        source = read_midi(path, strict=True)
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
    try:
        write_midi(result, temporary)
        inspect_midi(temporary)
        from vwa.app.common import preserve_changed_file, file_hash
        preserved = preserve_changed_file(job or destination.parent,destination,expected_sha256,file_hash(temporary))
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return {"format": 1, "voice_tracks": reports, "tempo": value,
            "ticks_per_beat": 480, "timeline_offset_seconds": 0, 'preserved_copy':preserved}
