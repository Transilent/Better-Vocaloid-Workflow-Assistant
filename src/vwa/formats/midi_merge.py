"""Merge independently transcribed voices onto a common, untrimmed timeline."""
from pathlib import Path
import mido


def merge_voices(sources, destination, job=None, expected_sha256=None, *, bpm=None):
    from vwa.formats.music_timing import effective_bpm
    value = effective_bpm({'bpm': bpm})
    tempo = mido.bpm2tempo(value)
    result = mido.MidiFile(type=1, ticks_per_beat=480, charset="utf8")
    result.tracks.append(mido.MidiTrack([
        mido.MetaMessage("track_name", name="Tempo", time=0),
        mido.MetaMessage("set_tempo", tempo=tempo, time=0),
        mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0),
        mido.MetaMessage("end_of_track", time=0),
    ]))
    reports = []
    last_tick = 0
    for channel, (name, path) in enumerate(sources):
        source = mido.MidiFile(str(path), charset="utf8")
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
        result.save(str(temporary))
        from vwa.formats.midi_checks import inspect_midi
        inspect_midi(temporary)
        from vwa.app.common import preserve_changed_file, file_hash
        preserved = preserve_changed_file(job or destination.parent,destination,expected_sha256,file_hash(temporary))
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return {"format": 1, "voice_tracks": reports, "tempo": value,
            "ticks_per_beat": 480, "timeline_offset_seconds": 0, 'preserved_copy':preserved}
