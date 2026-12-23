"""Lyric-first phrase boundaries in seconds on the score or recording timeline."""
from dataclasses import dataclass, replace
from itertools import chain
import re
import unicodedata

import numpy as np

from vwa.analysis.vocal_structure import split_long_activity_spans
from vwa.preparation.preparation_languages import english_words


@dataclass(frozen=True)
class VocalPhrase:
    phrase_id: str
    start: float
    end: float
    track_id: str = ''
    note_ids: tuple = ()
    lyric_display: str = ''
    source_tier: str = 'acoustic_fallback'
    parent_line_index: int | None = None
    is_sub_phrase: bool = False
    confidence: float = 1.


_CONTINUATION_LYRICS = frozenset(('-', '+', '+~', '+*', '—', 'ー'))
_LATIN_EDGE_RE = re.compile(r"[A-Za-z0-9'À-ÖØ-öø-ɏ]")
_PAUSES = frozenset(('br', 'breath', 'rest'))


def format_note_lyrics(lyrics):
    """Join note lyrics readably: insert spaces between pinyin/Latin syllables, fold continuations."""
    out = []
    for raw in lyrics:
        token = str(raw or '').strip()
        if not token or token in _CONTINUATION_LYRICS or token.lower() in _PAUSES:
            continue
        if out and _LATIN_EDGE_RE.match(out[-1][-1]) and _LATIN_EDGE_RE.match(token[0]):
            out.append(' ')
        out.append(token)
    return ''.join(out)


def _field(row, key, default=None):
    return row.get(key, default) if isinstance(row, dict) else getattr(row, key, default)


def _phrase(row):
    if isinstance(row, VocalPhrase):
        return row
    return VocalPhrase(**{**row, 'note_ids': tuple(row.get('note_ids', ()))})


def merge_confirmed_phrases(confirmed, inferred):
    kept = sorted(map(_phrase, confirmed or ()), key=lambda p: p.start)
    result = list(kept)
    for item in map(_phrase, inferred):
        start = item.start
        for fixed in kept:
            if fixed.track_id and item.track_id and fixed.track_id != item.track_id:
                continue
            if fixed.end <= start or fixed.start >= item.end:
                continue
            if fixed.start > start:
                result.append(replace(item, start=start, end=fixed.start, phrase_id=f'{item.phrase_id}@{start}'))
            start = max(start, fixed.end)
        if start < item.end:
            result.append(replace(item, start=start))
    return tuple(sorted(result, key=lambda p: p.start))


def tokenize_with_punctuation_map(raw_text, language='zh'):
    """Return parallel lists of singable units and their trailing boundary metadata."""
    tokens, marks = [], []
    for i, line in enumerate(unicodedata.normalize('NFC', raw_text).splitlines()):
        if marks:
            marks[-1]['boundary'] = 'newline'
        for piece in re.split(r'([。！？!?，,、；;])', line):
            if not piece:
                continue
            if piece in '。！？!?，,、；;':
                if marks and marks[-1]['line_index'] == i:
                    marks[-1]['boundary'] = 'strong_punct' if piece in '。！？!?' else 'soft_punct'
                continue
            units = english_words(piece) if language == 'en' else [
                c for c in piece if unicodedata.category(c)[0] in 'LNM']
            tokens.extend(units)
            marks.extend(dict(line_index=i, boundary='') for _ in units)
    return tokens, marks


@dataclass(frozen=True)
class _Note:
    start: float
    end: float
    lyric: str
    id: object


def _offset(cues, notes, active, step):
    """Correlate onset-weighted activity. Long LRC interludes carry little evidence."""
    hop = max(.02, max(c.end for c in cues) / 250000, max((n.end for n in notes), default=0.) / 250000)
    def envelope(rows):
        out = np.zeros(max(1, round(max(b for a, b in rows) / hop) + 2))
        for a, b in rows:
            left = max(0, round(a / hop))
            out[left:max(left+1, round(b / hop))] = 1
        return out + 3 * np.maximum(0., np.diff(out, prepend=0.))

    guide = envelope([(c.start, min(c.end, c.start + 3.)) for c in cues])
    if active is not None and np.any(active):
        edges = np.flatnonzero(np.diff(np.r_[False, np.asarray(active, bool), False])).reshape(-1, 2)
        target = envelope(edges * step)
    elif notes:
        target = envelope([(n.start, n.end) for n in notes])
    else:
        return 0.
    size = 1 << (len(guide) + len(target) - 2).bit_length()
    corr = np.fft.irfft(np.fft.rfft(target, size) * np.fft.rfft(guide[::-1], size), size)
    lags = np.arange(size) - len(guide) + 1
    return int(lags[np.argmax(corr - 1e-8 * abs(lags))]) * hop


def _text_groups(lines, notes, language, *, timed):
    def units(text):
        return [t.casefold() for t in tokenize_with_punctuation_map(text, language)[0]]

    expected = [units(line) for _, line in lines]
    actual = [units(n.lyric) for n in notes]
    flat = list(chain.from_iterable(expected))
    if not flat:
        return []
    aligned = flat == list(chain.from_iterable(actual))
    if timed and not aligned:
        return []
    # Continuations remain on the preceding lyric even at a line break.
    weights = [len(row) for row in actual] if aligned else [
        int(n.lyric.strip() not in _CONTINUATION_LYRICS) for n in notes]
    positions = np.cumsum(weights)
    total = sum(weights)
    groups = []
    left = count = 0
    for (index, line), tokens in zip(lines, expected):
        count += len(tokens)
        target = round(count * total / len(flat))
        right = int(np.searchsorted(positions, target, side='right'))
        # A single extra or missing syllable should not pull a line across a rest.
        if not aligned and abs(total - len(flat)) == 1 and count < len(flat):
            for near in (target, target - 1, target + 1):
                j = int(np.searchsorted(positions, near, side='right'))
                if left < j < len(notes) and notes[j].start - notes[j-1].end >= .45:
                    right = j
                    break
        if right > left:
            groups.append((index, line, notes[left:right]))
            left = right
    return groups


def _display_chunks(text, chunks, language):
    """Keep trailing punctuation with its syllable when subdividing a lyric line."""
    if not text or len(chunks) == 1:
        return [text] * len(chunks)
    starts = [i for i, c in enumerate(text) if unicodedata.category(c)[0] in 'LNM']
    if language == 'en':
        starts = [m.start() for m in re.finditer(r"\b\w+(?:['’]\w+)*", text)]
    weights = [sum(n.lyric.strip() not in _CONTINUATION_LYRICS for n in group)
               for _, _, group in chunks]
    total = sum(weights)
    cuts = [0]
    for count in np.cumsum(weights[:-1]):
        index = round(len(starts) * count / max(1, total))
        cuts.append(starts[index] if index < len(starts) else len(text))
    cuts.append(len(text))
    return [text[a:b].strip() for a, b in zip(cuts, cuts[1:])]


def _fallback(notes, breaths, beat, bar):
    groups = []
    for note in notes:
        if groups:
            prev = groups[-1][-1]
            gap = note.start - prev.end
            near_bar = abs(note.start - round(note.start / bar) * bar) <= .12
            breath = any(a < note.start and b > prev.end for a, b in breaths)
            cut = (breath or gap >= min(.45, 1.5 * beat) or
                   (gap >= .14 and gap + .10 * near_bar + .10 * (prev.end - prev.start >= beat) >= .32))
            if not cut:
                groups[-1].append(note)
                continue
        groups.append([note])
    i = 0
    while len(groups) > 1 and i < len(groups):
        g = groups[i]
        if len(g) >= 2 and g[-1].end - g[0].start >= .8:
            i += 1
            continue
        before = g[0].start - groups[i-1][-1].end if i else np.inf
        after = groups[i+1][0].start - g[-1].end if i+1 < len(groups) else np.inf
        if min(before, after) >= .45:
            i += 1
            continue
        j = i-1 if before <= after else i
        groups[j].extend(groups.pop(j+1))
        i = j
    return [(None, '', g) for g in groups]


def _chunks(group, text, energy, step, bar, language):
    start, end = group[0].start, max(n.end for n in group)
    if end - start <= 12 and len(group) <= 26:
        return [(start, end, group)]
    bounds = split_long_activity_spans([(start, end)], energy, step)
    preferred = [b for _, b in bounds[:-1]]
    marks = tokenize_with_punctuation_map(text, language)[1]
    soft = {round(len(group) * (i+1) / len(marks)) for i, m in enumerate(marks) if m['boundary'] == 'soft_punct'}
    chunks = []
    left = 0
    while end - start > 12 or len(group) - left > 26:
        goal = next((b for b in preferred if b > start + .5), (start + end) / 2)
        if len(group) - left > 26:
            goal = min(goal, group[left+min(24, (len(group)-left)//2)].start)
        options = [j for j in range(left+1, min(len(group), left+27))
                   if start < group[j].start <= start + 12]
        if options:
            def cost(j):
                t = group[j].start
                return abs(t-goal) + .5 * abs(t-round(t/bar)*bar) - 2 * (j in soft)
            right = min(options, key=cost)
            cut = group[right].start
            chunks.append((start, min(cut, group[right-1].end), group[left:right]))
            left = right
        elif end - start > 12:
            cut = min(start + 10.5, max(start + 6., goal))
            chunks.append((start, cut, [n for n in group[left:] if n.start < cut and n.end > start]))
        else:
            # A simultaneous chord has no internal timing boundary.
            break
        start = cut
    chunks.append((start, end, [n for n in group[left:] if n.end > start]))
    return chunks


def segment_vocal_phrases(notes, *, cues=None, raw_text='', language='zh', breaths=None, energy=None,
                          energy_frame_sec=.01, active=None, bpm=120., beats_per_bar=4, track_id='',
                          confirmed_phrases=None):
    rows = []
    pauses = [(_field(b, 'start'), _field(b, 'end')) if not isinstance(b, (list, tuple)) else b for b in breaths or ()]
    for i, n in enumerate(notes):
        start = float(_field(n, 'start', _field(n, 'start_sec', _field(n, 'onset', 0))))
        end = float(_field(n, 'end', _field(n, 'end_sec', _field(n, 'offset', start))))
        lyric = str(_field(n, 'lyric', '') or '')
        if lyric.strip().lower() in _PAUSES:
            pauses.append((start, end))
        elif end > start:
            rows.append(_Note(start, end, lyric, _field(n, 'note_id', _field(n, 'id', i))))
    rows.sort(key=lambda n: n.start)
    if energy_frame_sec <= 0 or float(bpm or 120.) <= 0 or beats_per_bar <= 0:
        raise ValueError('Invalid phrase timebase')
    beat = 60 / float(bpm or 120.)
    bar = beat * beats_per_bar
    timed = sorted((_Note(float(_field(c, 'start')), float(_field(c, 'end')), _field(c, 'text', ''), i)
                    for i, c in enumerate(cues or ()) if _field(c, 'end') > _field(c, 'start')), key=lambda c: c.start)
    groups = []
    if timed:
        tier = 'authoritative_timed'
        groups = _text_groups([(c.id, c.lyric) for c in timed], rows, language, timed=True)
        if not groups:
            shift = _offset(timed, rows, active, energy_frame_sec)
            for i, cue in enumerate(timed):
                a = cue.start + shift
                b = min(cue.end, timed[i+1].start if i+1 < len(timed) else cue.end) + shift
                group = [n for n in rows if a-.011 <= n.start < b-.011]
                if not rows and b > a:
                    if active is not None:
                        l = max(0, round(a / energy_frame_sec))
                        indices = np.flatnonzero(active[l:max(l, round(b / energy_frame_sec))])
                        if not len(indices):
                            continue
                        a, b = (l+indices[0])*energy_frame_sec, (l+indices[-1]+1)*energy_frame_sec
                    group = [_Note(float(a), float(b), cue.lyric, None)]
                if group:
                    groups.append((cue.id, cue.lyric, group))
    if not groups and re.search(r'[\r\n。！？!?，,、；;]', raw_text):
        tier = 'authoritative_text'
        lines = [(i, part.strip()) for i, line in enumerate(raw_text.splitlines())
                 for part in re.split(r'(?<=[。！？!?])', line) if part.strip()]
        groups = _text_groups(lines, rows, language, timed=False)
    if not groups:
        tier = 'acoustic_fallback'
        groups = _fallback(rows, pauses, beat, bar)
        if raw_text.strip() and language == 'zh' and groups:
            units = tokenize_with_punctuation_map(raw_text, language)[0]
            if len(units) == sum(n.lyric.strip() not in _CONTINUATION_LYRICS for n in rows):
                spans = [(g[0].start, g[-1].end, g) for _, _, g in groups]
                labels = _display_chunks(raw_text.strip(), spans, language)
                groups = [(index, label, g) for (index, _, g), label in zip(groups, labels)]
    phrases = []
    for index, line, group in groups:
        chunks = _chunks(group, line, energy, energy_frame_sec, bar, language)
        for (a, b, members), label in zip(chunks, _display_chunks(line, chunks, language)):
            display = label or format_note_lyrics(n.lyric for n in members)
            phrases.append(VocalPhrase(f'{track_id}:phrase:{len(phrases)}', a, b, track_id,
                                       tuple(n.id for n in members if n.id is not None), display, tier,
                                       index, len(chunks) > 1, .65 if tier == 'acoustic_fallback' else .95))
    confirmed = [p for p in confirmed_phrases or () if not track_id or _field(p, 'track_id') in ('', None, track_id)]
    if not confirmed:
        return tuple(phrases)
    merged = merge_confirmed_phrases(confirmed, phrases)
    fixed_ids = {_field(p, 'phrase_id') for p in confirmed}
    return tuple(p if p.phrase_id in fixed_ids else
                 replace(p, note_ids=tuple(n.id for n in rows if n.start < p.end and n.end > p.start))
                 for p in merged)
