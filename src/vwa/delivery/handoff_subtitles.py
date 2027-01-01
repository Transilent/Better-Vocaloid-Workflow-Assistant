"""Portable subtitle and marker writers on the mix clock."""
import csv
import io
import re
from typing import Iterable

from vwa.delivery.pv_templates import LYRIC_STYLES
from vwa.delivery.timebase import karaoke_centiseconds, seconds_to_frames
from vwa.formats.lyrics_io import Cue, lrc_stamp, render, validate


def _ass_time(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    hours, rem = divmod(total_cs, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f'{hours}:{minutes:02d}:{secs:02d}.{cs:02d}'


def _escape_ass(text: str) -> str:
    cleaned = text.replace('\\', r'\\').replace('{', r'\{').replace('}', r'\}')
    return cleaned.replace('\r\n', r'\N').replace('\n', r'\N').strip()


def render_karaoke_ass(
    cues: Iterable[Cue],
    *,
    width: int = 1920,
    height: int = 1080,
    font_name: str = 'Microsoft YaHei',
    style_mode='karaoke',
    translation_cues=None,
    offset_seconds: float = 0.0,
    sample_rate=48000,
) -> str:
    """Render clean, readable ASS subtitles scaled for 16:9 or 9:16 video canvases."""
    if style_mode not in LYRIC_STYLES:
        raise ValueError('Invalid ASS style')
    ordered = validate(list(cues))
    translations = list(translation_cues or ())
    if translations:
        validate(translations)
    portrait = height > width
    scale = min(width, height) / 1080
    font_size = max(12, round((66 if portrait else 58) * scale))
    bold = style_mode == 'kichiku_bold'
    if bold:
        font_size = max(12, round((88 if portrait else 104) * scale))
    colors = '&H0000EAFF,&H00FFFFFF' if bold else '&H00FFFFFF,&H0000FFFF'
    border = '6.0,3.0' if bold else '3.2,1.6'
    margin_v = round((420 if portrait else 74) * scale)
    margin_lr = round((172 if portrait else 110) * scale)
    base = margin_v + (round(font_size * 1.5) if translations else 0)
    font_name = re.sub(r'[,\r\n]', '', font_name)
    header = (
        '[Script Info]\n'
        'ScriptType: v4.00+\n'
        f'PlayResX: {int(width)}\n'
        f'PlayResY: {int(height)}\n'
        'ScaledBorderAndShadow: yes\n'
        'WrapStyle: 0\n\n'
        '[V4+ Styles]\n'
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, '
        'Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, '
        'Alignment, MarginL, MarginR, MarginV, Encoding\n'
        f'Style: Default,{font_name},{font_size},{colors},&H00181822,&H88000000,'
        f'-1,0,0,0,100,100,1.5,0,1,{border},2,{margin_lr},{margin_lr},{base},1\n'
        f'Style: Translation,{font_name},{round(font_size*.67)},&H00FFFFFF,&H00FFFFFF,&H00181822,&H88000000,'
        f'0,0,0,0,100,100,0,0,1,2,1,2,{margin_lr},{margin_lr},{margin_v},1\n\n'
        '[Events]\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
    )
    rows = []

    def event(start, end, body, layer=0, style='Default'):
        if end > max(start, 0) and _ass_time(start) != _ass_time(end):
            rows.append(f'Dialogue: {layer},{_ass_time(start)},{_ass_time(end)},{style},,0,0,0,,{body}')

    for cue in ordered:
        start, end = max(0., cue.start + offset_seconds), cue.end + offset_seconds
        if end <= start:
            continue
        if style_mode == 'vertical_jp':
            _vertical(event, cue, width, height, font_size, offset_seconds, base)
        elif bold:
            body = _karaoke(cue, offset_seconds, sample_rate, bold=True) if cue.words else ''
            pop = r'{\fscx124\fscy124\t(0,110,\fscx100\fscy100)}'
            event(start, end, pop + (body or _escape_ass(cue.text)))
        else:
            body = r'{\fad(120,120)}' + _escape_ass(cue.text)
            if style_mode == 'karaoke' and cue.words:
                body = _karaoke(cue, offset_seconds, sample_rate) or body
            event(start, end, body)
    for cue in translations:
        event(cue.start + offset_seconds, cue.end + offset_seconds, _escape_ass(cue.text), 2, 'Translation')
    if not rows:
        raise ValueError('字幕在当前时间范围内没有可显示的歌词行。')
    return header + '\n'.join(rows) + '\n'


def _parts(cue):
    """Keep spaces and punctuation that do not have their own word time."""
    cursor = 0
    for word in cue.words:
        index = cue.text.find(word.text, cursor)
        if index < 0:
            yield word, '', word.text
            continue
        yield word, cue.text[cursor:index], word.text
        cursor = index + len(word.text)


def _karaoke(cue, offset, rate, *, bold=False):
    left = max(0., cue.start + offset)
    end = cue.end + offset
    bounds = [left]
    chunks = []
    for word, prefix, text in _parts(cue):
        right = min(end, word.end + offset)
        start = max(bounds[-1], word.start + offset)
        if start >= right:
            continue
        if start > bounds[-1]:
            bounds.append(start)
            chunks.append('\u200b')
        bounds.append(right)
        chunks.append(_escape_ass(prefix + text) if not prefix.isspace() else ' ' + _escape_ass(text))
    if not chunks:
        return ''
    tail = cue.text.rpartition(cue.words[-1].text)[2]
    if tail != cue.text:
        chunks[-1] += _escape_ass(tail)
    if bounds[-1] < end:
        bounds.append(end)
        chunks.append('\u200b')
    lengths = karaoke_centiseconds([seconds_to_frames(t, rate) for t in bounds], rate)
    # Absorb sub-centisecond tokens into the next visible syllable without extending the line.
    result = []
    pending = ''
    for duration, text in zip(lengths, chunks):
        pending += text
        if duration:
            result.append(r'{\kf' + str(duration) + '}' + pending)
            pending = ''
    colors = '' if bold else r'{\1c&H70EFFF&\2c&HFFFFFF&}'
    return colors + ''.join(result) + pending if result else ''


def _vertical(event, cue, width, height, size, offset, margin):
    chars = list(re.finditer(r'[a-zA-Z0-9]{1,3}|[^\s]', cue.text))
    if not chars:
        return
    punctuation = str.maketrans('「」—…！', '﹁﹂︱︙︕')
    top = int(height * .11)
    while size > 8:
        step = round(size * 1.25)
        rows = max(1, (height - margin - top) // step)
        if ((len(chars) - 1) // rows) * step * 1.5 <= width * .68:
            break
        size -= 1
    times = {}
    cursor = 0
    for word in cue.words:
        pos = cue.text.find(word.text, cursor)
        if pos >= 0:
            cursor = pos + len(word.text)
            for i in range(pos, cursor):
                times[i] = word.start + (i - pos) * (word.end - word.start) / len(word.text)
    for i, match in enumerate(chars):
        col, row = divmod(i, rows)
        x = round(width * .79 - col * step * 1.5)
        y = round(top + (row + .5) * step)
        token = match.group().translate(punctuation)
        font = round(size * min(1., 1.65 / len(token)))
        body = rf'{{\an5\pos({x},{y})\fs{font}}}' + _escape_ass(token)
        start = times.get(match.start(), cue.start + (cue.end - cue.start) * i / len(chars))
        event(cue.start + offset, cue.end + offset, body)
        event(start + offset, cue.end + offset, r'{\1c&H70EFFF&}' + body, 1)


def render_srt(cues, *, offset_seconds=0.0):
    return render(list(cues), 'srt', offset_seconds)


def render_vtt(cues, *, offset_seconds=0.0):
    return render(list(cues), 'vtt', offset_seconds)


def render_lrc(cues, *, offset_seconds=0.0):
    return render(list(cues), 'lrc', offset_seconds)


def render_enhanced_lrc(cues, *, offset_seconds=0.0):
    from dataclasses import replace
    lines = []
    for cue in cues:
        parts = []
        for word, prefix, text in _parts(cue):
            if word.end + offset_seconds > 0:
                parts.append(f'<{lrc_stamp(word.start + offset_seconds)}>{prefix}{text}')
        if parts:
            parts.append(f'<{lrc_stamp(cue.words[-1].end + offset_seconds)}>')
        lines.append(replace(cue, text=''.join(parts) or cue.text))
    return render_lrc(lines, offset_seconds=offset_seconds)


def render_markers_csv(rows, *, columns):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()
