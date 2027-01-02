"""Convert existing lyric timestamps and MIDI events to editable subtitles."""
from dataclasses import dataclass
import csv
import io
import math
import re
from pathlib import Path


@dataclass(frozen=True)
class TimedWord:
    start: float
    end: float
    text: str


@dataclass
class Cue:
    start: float
    end: float
    text: str
    words: tuple[TimedWord, ...] = ()


def validate(cues):
    if not cues:
        raise ValueError('没有找到可导出的歌词。')
    cleaned = []
    for cue in cues:
        if not math.isfinite(cue.start) or not math.isfinite(cue.end):
            raise ValueError('每行字幕的时间必须是有限数字。')
        text = str(cue.text or '').strip()
        if not text:
            continue
        start = max(0.0, float(cue.start))
        end = float(cue.end)
        if end <= start:
            end = start + 0.05
        cleaned.append(Cue(start, end, text, cue.words))
    if not cleaned:
        raise ValueError('没有找到可导出的歌词。')
    cleaned.sort(key=lambda item: (item.start, item.end))
    return cleaned


def lrc(text, duration=None):
    """Consume the file offset here once, returning absolute line and word times."""
    offset = re.search(r'\[offset:\s*([+-]?\d+)\]', text, re.I)
    offset = int(offset[1]) / 1000 if offset else 0
    def absolute(tag):
        extra_min, sec = divmod(float(tag[2]), 60.0)
        return max(0.0, (int(tag[1]) + extra_min) * 60.0 + sec + offset)

    inline = re.compile(r'<(\d+):(\d+(?:\.\d+)?)>')
    timed = {}
    items = []
    for line in text.splitlines():
        tags = list(re.finditer(r'\[(\d+):(\d{1,3}(?:\.\d+)?)\]', line))
        if not tags:
            continue
        body = line[tags[-1].end():].strip()
        words = inline.sub('', body).strip()
        markers = list(inline.finditer(body))
        for tag in tags:
            start = absolute(tag)
            items.append((start, words))
            if markers and len(tags) == 1:
                timed[start] = [(absolute(mark), body[mark.end():markers[i + 1].start()
                                 if i + 1 < len(markers) else None].strip())
                                for i, mark in enumerate(markers)]
    merged = {}
    for start, words in sorted(items):
        merged.setdefault(start, [])
        if words and words not in merged[start]:
            merged[start].append(words)
    items = [(start, '\n'.join(words)) for start, words in merged.items()]
    cues = []
    for i, (start, text) in enumerate(items):
        if not text:
            continue
        end = items[i+1][0] if i+1 < len(items) else duration if duration and duration > start else start+3
        markers = timed.get(start, [])
        words = tuple(TimedWord(left, right, word)
                      for (left, word), (right, _) in zip(markers, markers[1:] + [(end, '')])
                      if word and start <= left < right <= end)
        cues.append(Cue(start, end, text, words))
    return validate(cues)


def timed_csv(text):
    rows = csv.DictReader(io.StringIO(text))
    if {'onset', 'offset', 'pitch', 'lyric'} <= set(rows.fieldnames or []):
        return validate(score_cues(((float(row['onset']), float(row['offset']), row['lyric'])
                                    for row in rows), float))
    if not {'start', 'end', 'text'} <= set(rows.fieldnames or []):
        raise ValueError('CSV 需要 start、end、text 三列，时间单位为秒。')
    return validate([Cue(float(r['start']), float(r['end']), r['text']) for r in rows])


def is_display_lyric(text):
    return bool(text.strip()) and text.strip() not in ('+', '-', '+~', '+*')


def midi_cues(path, track=None, *, reference_lines=None, language=None):
    import mido
    from vwa.formats.midi_io import is_note_off, is_note_on, pair_track_notes, read_midi

    midi = read_midi(path, strict=True)
    if midi.type == 2:
        raise ValueError('字幕导出暂不支持 MIDI Type 2。')
    # Preserve the global tempo map while selecting one voice's lyric events.
    selected = next((i for i, t in enumerate(midi.tracks)
                     if any(m.type == 'lyrics' and is_display_lyric(m.text) for m in t)), None) if track is None else track
    if selected is None or not 0 <= selected < len(midi.tracks):
        raise ValueError('MIDI 没有歌词事件；请选择带歌词的声部文件。')
    tracks = []
    for index, source in enumerate(midi.tracks):
        out, pending = mido.MidiTrack(), 0
        for msg in source:
            pending += msg.time
            if msg.type == 'set_tempo' or index == selected:
                out.append(msg.copy(time=pending))
                pending = 0
        tracks.append(out)
    seconds, tempo, beat, syllables, note_events = 0.0, 500000, 0.0, [], []
    for event_index, msg in enumerate(mido.merge_tracks(tracks)):
        seconds += mido.tick2second(msg.time, midi.ticks_per_beat, tempo)
        beat += msg.time / midi.ticks_per_beat
        if msg.type == 'set_tempo':
            tempo = msg.tempo
        if msg.type == 'lyrics' and is_display_lyric(msg.text):
            syllables.append((seconds, msg.text.strip(), beat))
        elif is_note_on(msg) or is_note_off(msg):
            note_events.append((seconds, event_index, msg))
    paired, _, _, _ = pair_track_notes(note_events, strict=False, fifo=True)
    notes = [(item.start, item.end) for item in paired if item.end > item.start]
    # Associate note releases with timed lyrics, including unlabelled melisma
    # notes. Do not extend the final cue to an unrelated end-of-track marker.
    from bisect import bisect_right
    starts = [item[0] for item in syllables]
    releases = {}
    for onset, end in sorted(notes):
        index = bisect_right(starts, onset + 1e-8) - 1
        if index >= 0:
            start = starts[index]
            if onset <= releases.get(start, start) + .25:
                releases[start] = max(releases.get(start, start), end)
        # A late lyric within a held note can still use its measured release.
        index = bisect_right(starts, onset + 1e-8)
        while index < len(starts) and starts[index] < end - 1e-8:
            start = starts[index]
            releases[start] = max(releases.get(start, start), end)
            index += 1
    # Reference lines are usable only when all lyric units and boundaries
    # agree. Never invent timestamps or split a multi-character lyric event.
    from vwa.app.common import clean_lyrics
    from vwa.preparation.preparation_languages import english_words

    def tokens(text):
        return ([word.lower() for word in english_words(text)] if language == 'en'
                else list(clean_lyrics(text)))

    lines = [units for line in (reference_lines or []) if (units := tokens(line))]
    event_tokens = [tokens(text) for _, text, _ in syllables]
    boundaries, consumed = set(), 0
    if lines and [unit for line in lines for unit in line] == [unit for event in event_tokens for unit in event]:
        cursor = 0
        for line in lines[:-1]:
            cursor += len(line)
            boundaries.add(cursor)
        event_boundaries = set()
        for units in event_tokens:
            consumed += len(units)
            event_boundaries.add(consumed)
        if not boundaries <= event_boundaries:
            boundaries.clear()
    consumed = 0
    groups = []
    for (start, text, beat), units in zip(syllables, event_tokens):
        join = (groups and consumed not in boundaries
                and ((bool(boundaries)) or
                     (start - groups[-1][-1][0] <= 2 and beat - groups[-1][-1][2] <= 1.6
                      and start - groups[-1][0][0] < 10 and beat - groups[-1][0][2] < 8)))
        if join:
            groups[-1].append((start, text, beat))
        else:
            groups.append([(start, text, beat)])
        consumed += len(units)
    cues = []
    for i, group in enumerate(groups):
        roman = all(re.fullmatch(r'[\x20-\x7e]+', s) for _, s, _ in group)
        fallback = 1.5 if i+1 < len(groups) else .5
        end = max(releases.get(start, start + fallback) for start, _, _ in group)
        if i+1 < len(groups):
            end = min(end, groups[i+1][0][0])
        words = tuple(TimedWord(start, min(end, releases.get(start, following)), text)
                      for (start, text, _), (following, _, _) in zip(group, group[1:] + [(end, '', 0)])
                      if start < min(end, releases.get(start, following)))
        cues.append(Cue(group[0][0], end, (' ' if roman else '').join(s for _, s, _ in group), words))
    return validate(cues)


def load(path):
    path = Path(path)
    if path.suffix.lower() in ('.mid', '.midi'):
        return midi_cues(path), '来自 MIDI 歌词时间；分句由停顿推断，请预览核对。'
    if path.suffix.lower() not in ('.lrc','.csv'):
        raise ValueError('字幕需要已有时间轴。请选择带歌词事件的 MIDI 或带时间的 LRC／CSV；纯文本不能直接生成字幕。')
    text = path.read_text(encoding='utf-8-sig')
    if path.suffix.lower() == '.lrc':
        return lrc(text), '保留 LRC 时间戳。末行无结束标记时默认显示 3 秒，可修改。'
    if path.suffix.lower() == '.csv':
        return timed_csv(text), '保留 CSV 时间戳。'


def lrc_stamp(seconds):
    minutes, centis = divmod(max(0, round(seconds * 100)), 6000)
    seconds, fraction = divmod(centis, 100)
    return f'{minutes:02}:{seconds:02}.{fraction:02}'


def render(cues, format='srt', offset=0):
    validate(cues)
    if format not in ('srt', 'vtt', 'lrc') or not math.isfinite(offset):
        raise ValueError('字幕格式或偏移量无效。')
    def stamp(seconds):
        milliseconds = max(0, round(seconds * 1000))
        hours, remainder = divmod(milliseconds, 3600000)
        minutes, remainder = divmod(remainder, 60000)
        seconds, ms = divmod(remainder, 1000)
        return f'{hours:02}:{minutes:02}:{seconds:02}' + (',' if format == 'srt' else '.') + f'{ms:03}'
    blocks = []
    for cue in cues:
        start, end = max(0, cue.start+offset), cue.end+offset
        if end <= start:
            continue
        if format == 'lrc':
            blocks.append(f'[{lrc_stamp(start)}]{cue.text.strip()}')
        else:
            blocks.append(f'{len(blocks)+1}\n{stamp(start)} --> {stamp(end)}\n{cue.text.strip()}')
    if not blocks:
        raise ValueError('整体偏移后所有字幕都早于 0 秒，请修改偏移量。')
    if format == 'lrc':
        return '\n'.join(blocks) + '\n'
    return ('WEBVTT\n\n' if format == 'vtt' else '') + '\n\n'.join(blocks) + '\n'


def export_job(job, request):
    job = Path(job)
    voices = ['vocals'] if request.get('voice_mode', 'single') == 'single' else ['lead', 'backing']
    from vwa.app.common import atomic_json
    outputs, warnings = [], []
    for voice in voices:
        source = job / 'midi' / (voice+'.mid') if voice == 'vocals' else job / 'midi' / voice / (voice+'.mid')
        try:
            cues = midi_cues(source, language=request.get('language'), reference_lines=request.get(
                'backing_lyric_lines' if voice == 'backing' else 'lyric_lines'))
        except ValueError as exc:
            warnings.append(f'{voice}：{exc}')
            continue
        folder = job / 'subtitles'
        folder.mkdir(exist_ok=True)
        for format in ('srt', 'vtt', 'lrc'):
            path = folder / (voice+'.'+format)
            path.write_text(render(cues, format), encoding='utf-8')
            outputs.append(path.relative_to(job).as_posix())
    from vwa.app.common import file_hash
    report = {
        'status': 'ready' if outputs else 'skipped',
        'outputs': outputs, 'warnings': warnings,
        'sha256': {name: file_hash(job / name) for name in outputs},
        'note': ('分句由 MIDI 歌词停顿推断，使用前请检查时间与文字。' if outputs
                 else '没有可用的 MIDI 歌词事件，已跳过自动字幕导出；MIDI 音符已保留，可在字幕工具中导入歌词。'),
    }
    atomic_json(job / 'subtitles/report.json', report)
    for warning in warnings:
        print('字幕：'+warning, flush=True)
    if not outputs:
        print('提示：没有可用的 MIDI 歌词事件，已跳过自动字幕导出，继续完成任务。', flush=True)
    return report


def score_cues(notes, to_seconds, *, ignore_slurs=True):
    """Preserve the selected melody's timestamps and coalesce overlapping text."""
    rows = []
    for start, end, text in sorted(notes, key=lambda note: (note[0], note[1])):
        text = str(text or '').replace('\n', ' ').strip()
        if not text or (ignore_slurs and not is_display_lyric(text)):
            continue
        left, right = to_seconds(start), to_seconds(end)
        if right <= left:
            continue
        word = TimedWord(left, right, text)
        if rows and left < rows[-1].end:
            previous = rows[-1]
            rows[-1] = Cue(previous.start, max(previous.end, right), f'{previous.text} {text}',
                           previous.words + (word,))
        else:
            rows.append(Cue(left, right, text, (word,)))
    return rows
