"""Opt-in markup for JIZURA's timed lyric input."""
import re

from vwa.formats.lyrics_io import lrc_stamp, validate


def _direct(cue, note, flash):
    if any(c in cue.text for c in '/*|!'):
        return cue.text
    text = cue.text
    pauses = set()
    keywords = []
    cursor, last = 0, cue.start
    for word in cue.words:
        i = text.find(word.text, cursor)
        if i < 0:
            continue
        if cursor and word.start - last >= .6:
            pauses.add(i)
        cursor, last = i + len(word.text), word.end
        if word.end - word.start >= .45 and re.fullmatch(r'[^\W\d_]{2,12}', word.text):
            keywords.append((word.end - word.start, i, cursor))
    pauses.update(m.end() for m in re.finditer(r'[，、。！？；,;?](?=\s*\S)', text))
    marks = {i: '/' for i in pauses}
    if keywords:
        _, left, right = max(keywords)
        marks[left] = marks.get(left, '') + '*'
        marks[right] = '*' + marks.get(right, '')
    for i in sorted(marks, reverse=True):
        text = text[:i] + marks[i] + text[i:]
    if note and not any(c in note for c in '/*|!'):
        text += '|' + ' '.join(note.split())
    return text + ('!' if flash else '')


def render_directed_jizura_lrc(cues, *, enable_director=False, enable_flash=False, translation_map=None,
                               interlude_threshold_s=4.0, offset_seconds=0.0):
    lines = []
    previous = 0.
    count = 0
    previous_marker = False
    notes = translation_map or {}
    for i, cue in enumerate(validate(list(cues))):
        start, end = max(0., cue.start + offset_seconds), cue.end + offset_seconds
        if end <= 0:
            continue
        marker = bool(re.fullmatch(r'\[interlude(?:\s+\d+)?\]', cue.text.strip(), re.I))
        gap = start - previous
        if not marker and not previous_marker and gap >= interlude_threshold_s and gap > .5:
            lines.append(f'[{lrc_stamp(previous)}][interlude {max(2, round(gap))}]')
            count += 1
        text = cue.text
        if enable_director and not marker:
            text = _direct(cue, notes.get(i, notes.get(cue.text)), enable_flash)
        if not marker or not previous_marker:
            lines.append(f'[{lrc_stamp(start)}]' + text.replace('\r', '').replace('\n', ' '))
            count += int(marker)
        previous_marker = marker
        previous = max(previous, end)
    return '\n'.join(lines) + '\n', count
