"""Extract timed lyric cues from song jobs/scores and render JIZURA LRC or styled ASS subtitles."""
from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Iterable

from vwa.formats.conversion_registry import EXTENSION_TO_FORMAT, NATIVE_INSPECT_FORMATS, READABLE_FORMATS
from vwa.formats.lyrics_io import Cue, is_display_lyric, load as load_lyrics, score_cues, validate as validate_cues

_SUBTITLE_SUFFIXES = ('.lrc', '.srt', '.vtt', '.csv')
_MIDI_SUFFIXES = ('.mid', '.midi')
_SCORE_SUFFIXES = tuple(
    ext for spec in READABLE_FORMATS for ext in spec.extensions
    if ext not in _MIDI_SUFFIXES
)
ALL_LYRIC_SOURCE_EXTENSIONS = frozenset((*_SUBTITLE_SUFFIXES, *_MIDI_SUFFIXES, *_SCORE_SUFFIXES))
_TICK_FACTOR = 1470000
_SRT_TIME = re.compile(
    r'(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})'
)


def parse_srt_vtt(text: str) -> list[Cue]:
    """Parse standard SRT or WebVTT subtitles into validated Cue objects."""
    cues: list[Cue] = []
    blocks = re.split(r'\r?\n\s*\r?\n', text.lstrip('\ufeff').strip())
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or lines[0].upper().startswith('WEBVTT'):
            continue
        match = None
        body_start = 0
        for idx, line in enumerate(lines[:2]):
            m = _SRT_TIME.search(line)
            if m:
                match = m
                body_start = idx + 1
                break
        if match is None:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = match.groups()
        start = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1.ljust(3, '0')) / 1000.0
        end = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(ms2.ljust(3, '0')) / 1000.0
        body = ' '.join(re.sub(r'<[^>]+>', '', ln).strip() for ln in lines[body_start:]).strip()
        if body and end > start:
            cues.append(Cue(start, end, body))
    cues.sort(key=lambda c: c.start)
    return validate_cues(cues)


def _cues_from_libresvip(path: Path, format_id: str) -> list[Cue]:
    """Fallback timed lyric extractor for all extended LibreSVIP formats (.ust/.svip/.svip3/.ccs/.ds/.dspx/.musicxml/.mxl)."""
    from vwa.app.vwa_io import resilient_tempdir
    from vwa.formats.project_convert_worker import (
        _build_input_options,
        _get_converter,
        _load_ccs,
        _load_svip3,
        _load_with_converter,
    )
    from vwa.formats.project_io import library
    from vwa.tuning.tuning_clock import TempoMap

    library()
    if format_id == 'svip3':
        project = _load_svip3(path)[0]
    elif format_id == 'ccs':
        project = _load_ccs(path, _build_input_options('ccs', path))[0]
    elif format_id == 'musicxml' and path.suffix.lower() == '.mxl':
        from vwa.formats.musicxml_io import read_score_document

        doc = read_score_document(path)
        with resilient_tempdir(prefix='vwa-pv-mxl-') as tmp:
            xml_path = tmp / f'{path.stem}.musicxml'
            xml_path.write_bytes(doc.score)
            project = _load_with_converter(_get_converter('musicxml')(), xml_path, 'musicxml')
    else:
        project = _load_with_converter(_get_converter(format_id)(), path, format_id)
    tempos = [
        {'position': int(round(t.position * _TICK_FACTOR)), 'bpm': float(t.bpm)}
        for t in (getattr(project, 'song_tempo_list', None) or ())
        if float(getattr(t, 'bpm', 0) or 0) > 0
    ]
    if not tempos or min(t['position'] for t in tempos) > 0:
        tempos.insert(0, {'position': 0, 'bpm': 120.0})
    clock = TempoMap(tempos)
    best_notes = []
    for track in getattr(project, 'track_list', None) or ():
        note_list = getattr(track, 'note_list', None) or ()
        singing = [n for n in note_list if is_display_lyric(str(getattr(n, 'lyric', '') or ''))]
        if len(singing) > len(best_notes):
            best_notes = list(note_list)
    if not best_notes:
        raise ValueError('工程音轨中没有可显示的歌词音符。')
    return score_cues(
        ((int(round(n.start_pos * _TICK_FACTOR)), int(round((n.start_pos + n.length) * _TICK_FACTOR)),
          str(getattr(n, 'lyric', '') or '')) for n in best_notes),
        clock.to_seconds,
    )


def _cues_from_score(path: Path) -> list[Cue]:
    """Extract phrase-level timed lyric cues from all 14 VWA score formats (native + LibreSVIP)."""
    from vwa.formats.project_io import read_source
    from vwa.formats.score_ir import ScoreProject

    fmt_id = EXTENSION_TO_FORMAT.get(path.suffix.lower(), '')
    if fmt_id and fmt_id not in NATIVE_INSPECT_FORMATS:
        return _cues_from_libresvip(path, fmt_id)
    try:
        snap = read_source(path)
    except Exception:
        if fmt_id:
            return _cues_from_libresvip(path, fmt_id)
        raise
    score = snap.score if isinstance(snap.score, ScoreProject) else None
    if score is None or not score.tracks:
        if fmt_id:
            return _cues_from_libresvip(path, fmt_id)
        raise ValueError('工程中没有可用的音符轨道。')

    # Prefer the vocal track with the most displayable lyric notes
    best_notes = []
    for track in score.tracks:
        if getattr(track, 'role', '') == 'instrumental':
            continue
        notes = [n for n in track.notes if is_display_lyric(getattr(n, 'lyric', '') or '')]
        if len(notes) > len(best_notes):
            best_notes = sorted(notes, key=lambda n: n.start_sec)
    if not best_notes:
        raise ValueError('工程音轨中没有可显示的歌词音符。')

    groups: list[list] = []
    for note in best_notes:
        text = str(note.lyric).strip()
        if not is_display_lyric(text):
            continue
        if groups:
            prev = groups[-1][-1]
            first = groups[-1][0]
            gap = float(note.start_sec) - float(prev.end_sec)
            phrase_span = float(note.start_sec) - float(first.start_sec)
            join = gap <= 0.65 and phrase_span < 7.5 and len(groups[-1]) < 24
        else:
            join = False
        if join:
            groups[-1].append(note)
        else:
            groups.append([note])

    cues: list[Cue] = []
    for idx, grp in enumerate(groups):
        tokens = [str(n.lyric).strip() for n in grp]
        ascii_only = all(re.fullmatch(r'[\x20-\x7e]+', tok) for tok in tokens)
        line = (' ' if ascii_only else '').join(tokens).strip()
        if not line:
            continue
        start = max(0.0, float(grp[0].start_sec))
        end = max(start + 0.15, float(grp[-1].end_sec))
        if idx + 1 < len(groups):
            next_start = max(0.0, float(groups[idx + 1][0].start_sec))
            if next_start > start + 0.05:
                end = min(end, next_start)
        cues.append(Cue(start, end, line))
    return validate_cues(cues)


def discover_song_lyric_sources(job_dir: str | Path | None) -> list[dict[str, str]]:
    """Return prioritized candidate lyric/score sources inside a VWA song job."""
    if not job_dir:
        return []
    root = Path(job_dir)
    if not root.is_dir():
        return []
    candidates: list[tuple[int, Path, str]] = []
    seen: set[str] = set()

    def _add(priority: int, path: Path, kind: str) -> None:
        if not path.is_file():
            return
        key = str(path.resolve()).casefold()
        if key in seen:
            return
        seen.add(key)
        candidates.append((priority, path, kind))

    # 1. Explicit subtitles in delivery/ or exports/
    for sub in ('delivery', 'exports', 'lyrics', ''):
        folder = root / sub if sub else root
        if not folder.is_dir():
            continue
        for ext in _SUBTITLE_SUFFIXES:
            for p in sorted(folder.glob(f'*{ext}')):
                _add(10, p, 'subtitle')
    # 2. Tuned/exported score projects (SVP/USTX/VPR/etc.)
    for sub in ('tuning', 'exports'):
        folder = root / sub
        if not folder.is_dir():
            continue
        for ext in _SCORE_SUFFIXES:
            for p in sorted(folder.glob(f'*{ext}')):
                prio = 20 if sub == 'tuning' else 25
                _add(prio, p, 'score')
    # 3. Preparation MIDI files (lead preferred over vocals)
    for rel, prio in (
        ('midi/lead/lead.mid', 30),
        ('midi/vocals.mid', 32),
        ('midi/lead.mid', 34),
    ):
        _add(prio, root / rel, 'midi')

    candidates.sort(key=lambda row: (row[0], row[1].name.casefold()))
    return [{'path': str(p), 'label': p.name, 'kind': kind} for _, p, kind in candidates]


def load_timed_cues(source_path: str | Path) -> list[Cue]:
    """Load validated Cue list from LRC, SRT, VTT, CSV, MIDI, or any VWA score project."""
    p = Path(source_path)
    if not p.is_file():
        raise FileNotFoundError(f'找不到歌词或工程文件：{p}')
    ext = p.suffix.lower()
    if ext in ('.srt', '.vtt'):
        return parse_srt_vtt(p.read_text(encoding='utf-8-sig', errors='replace'))
    if ext in ('.lrc', '.csv', *_MIDI_SUFFIXES):
        cues, _ = load_lyrics(p)
        return cues
    if ext in _SCORE_SUFFIXES:
        return _cues_from_score(p)
    raise ValueError(f'暂不支持从 {ext or p.name} 提取歌词时间轴。')


def extract_song_cues(job_dir: str | Path | None = None,
                      source_path: str | Path | None = None) -> tuple[list[Cue], str]:
    """Extract cues from explicit source_path or auto-discover the best source in job_dir."""
    if source_path:
        p = Path(source_path)
        return load_timed_cues(p), str(p)
    for row in discover_song_lyric_sources(job_dir):
        try:
            return load_timed_cues(row['path']), row['path']
        except (OSError, ValueError, RuntimeError) as exc:
            import logging
            logging.getLogger(__name__).debug('Skip unreadable lyric candidate %s: %s', row.get('path'), exc)
            continue
    return [], ''


def render_jizura_lrc(
    cues: Iterable[Cue],
    *,
    interlude_threshold_s: float = 4.0,
    offset_seconds: float = 0.0,
) -> tuple[str, int]:
    """Render JIZURA-ready LRC with automatic [interlude N] markers for long instrumental gaps.

    Returns ``(lrc_text, interlude_count)``.
    """
    ordered = validate_cues(list(cues))
    lines: list[str] = []
    interludes = 0

    def _stamp(sec: float) -> str:
        total_cs = max(0, round(sec * 100))
        mins, cs = divmod(total_cs, 6000)
        secs, frac = divmod(cs, 100)
        return f'[{mins:02d}:{secs:02d}.{frac:02d}]'

    prev_end = 0.0
    for idx, cue in enumerate(ordered):
        start = max(0.0, cue.start + offset_seconds)
        end = max(start + 0.1, cue.end + offset_seconds)
        gap = start - prev_end
        if gap >= interlude_threshold_s:
            dur_int = max(2, int(round(gap)))
            interlude_at = 0.0 if idx == 0 else prev_end + 0.15
            if interlude_at < start - 0.5:
                lines.append(f'{_stamp(interlude_at)}[interlude {dur_int}]')
                interludes += 1
        text = ' '.join(cue.text.split())
        if text:
            lines.append(f'{_stamp(start)}{text}')
        prev_end = max(prev_end, end)
    return '\n'.join(lines) + '\n', interludes


def _ass_time(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    hours, rem = divmod(total_cs, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f'{hours}:{minutes:02d}:{secs:02d}.{cs:02d}'


def _escape_ass(text: str) -> str:
    cleaned = text.replace('\\', r'\\').replace('{', r'\{').replace('}', r'\}')
    return cleaned.replace('\r\n', r'\N').replace('\n', r'\N').strip()


def render_ass(
    cues: Iterable[Cue],
    *,
    width: int = 1920,
    height: int = 1080,
    font_name: str = 'Microsoft YaHei',
    offset_seconds: float = 0.0,
) -> str:
    """Render clean, readable ASS subtitles scaled for 16:9 or 9:16 video canvases."""
    ordered = validate_cues(list(cues))
    portrait = height > width
    font_size = 54 if portrait else 58
    margin_v = 240 if portrait else 74
    margin_lr = 70 if portrait else 110
    header = (
        '[Script Info]\n'
        'ScriptType: v4.00+\n'
        f'PlayResX: {int(width)}\n'
        f'PlayResY: {int(height)}\n'
        'ScaledBorderAndShadow: yes\n'
        'WrapStyle: 2\n\n'
        '[V4+ Styles]\n'
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, '
        'Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, '
        'Alignment, MarginL, MarginR, MarginV, Encoding\n'
        f'Style: Default,{font_name},{font_size},&H00FFFFFF,&H0000FFFF,&H00181822,&H88000000,'
        f'-1,0,0,0,100,100,1.5,0,1,3.2,1.6,2,{margin_lr},{margin_lr},{margin_v},1\n\n'
        '[Events]\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
    )
    rows: list[str] = []
    for cue in ordered:
        start = cue.start + offset_seconds
        end = cue.end + offset_seconds
        if end <= 0.0 or end <= start:
            continue
        start = max(0.0, start)
        if not math.isfinite(start) or not math.isfinite(end):
            continue
        text = _escape_ass(cue.text)
        if not text:
            continue
        # Subtle 120 ms fade in/out for polished PV appearance
        rows.append(
            f'Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,0,,{{\\fad(120,120)}}{text}'
        )
    if not rows:
        raise ValueError('字幕在当前时间范围内没有可显示的歌词行。')
    return header + '\n'.join(rows) + '\n'
