"""Extract timed lyric cues from song jobs/scores and render JIZURA LRC or styled ASS subtitles."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import re
from typing import Iterable

from vwa.app.vwa_io import cached_file_hash
from vwa.formats.conversion_registry import EXTENSION_TO_FORMAT, NATIVE_INSPECT_FORMATS, READABLE_FORMATS
from vwa.formats.lyrics_io import Cue, TimedWord, is_display_lyric, load as load_lyrics, validate as validate_cues

_SUBTITLE_SUFFIXES = ('.lrc', '.srt', '.vtt', '.ass', '.ssa', '.csv', '.yrc')
_MIDI_SUFFIXES = ('.mid', '.midi')
_SCORE_SUFFIXES = tuple(
    ext for spec in READABLE_FORMATS for ext in spec.extensions
    if ext not in _MIDI_SUFFIXES
)
ALL_LYRIC_SOURCE_EXTENSIONS = frozenset((*_SUBTITLE_SUFFIXES, *_MIDI_SUFFIXES, *_SCORE_SUFFIXES))
_SRT_TIME = re.compile(
    r'(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})'
)
_ASS_TIME = re.compile(r'(\d+):(\d{2}):(\d{2})[.](\d{1,3})')
_ASS_OVERRIDE = re.compile(r'\{[^}]*\}')


def parse_ass_ssa(text: str) -> list[Cue]:
    """Parse ASS/SSA Dialogue events into validated Cue objects."""
    cues: list[Cue] = []
    for raw in text.lstrip('\ufeff').splitlines():
        line = raw.strip()
        if not line.lower().startswith('dialogue:'):
            continue
        fields = line.split(':', 1)[1].split(',', 9)
        if len(fields) < 10:
            continue
        m1 = _ASS_TIME.search(fields[1].strip())
        m2 = _ASS_TIME.search(fields[2].strip())
        if not m1 or not m2:
            continue
        h1, mn1, s1, cs1 = m1.groups()
        h2, mn2, s2, cs2 = m2.groups()
        start = int(h1) * 3600 + int(mn1) * 60 + int(s1) + int(cs1) / (10 ** len(cs1))
        end = int(h2) * 3600 + int(mn2) * 60 + int(s2) + int(cs2) / (10 ** len(cs2))
        body = _ASS_OVERRIDE.sub('', fields[9]).replace(r'\N', ' ').replace(r'\n', ' ').replace(r'\h', ' ').strip()
        if body and end > start:
            cues.append(Cue(start, end, body))
    cues.sort(key=lambda c: c.start)
    return validate_cues(cues)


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
    from vwa.delivery.choreography_worker import extract_extended_score_cues_isolated
    return extract_extended_score_cues_isolated(path, format_id)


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
        end = max(start + 0.15, max(float(note.end_sec) for note in grp))
        if idx + 1 < len(groups):
            next_start = max(0.0, float(groups[idx + 1][0].start_sec))
            if next_start > start + 0.05:
                end = min(end, next_start)
        words = tuple(TimedWord(max(start, n.start_sec), min(end, n.end_sec), str(n.lyric).strip())
                      for n in grp if max(start, n.start_sec) < min(end, n.end_sec))
        cues.append(Cue(start, end, line, words))
    return validate_cues(cues)


def _generated_subtitles(root: Path) -> set[Path]:
    generated = set()

    def collect(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key not in ('inputs', 'source'):
                    collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, str) and value.lower().endswith(_SUBTITLE_SUFFIXES):
            generated.add((root / value).resolve())
            generated.add((manifest.parent / value).resolve())

    manifests = (root / 'delivery').rglob('*manifest*.json')
    folders = (root, root / 'lyrics', root / 'exports', root / 'subtitles')
    for manifest in (*manifests, *(p for folder in folders for p in folder.glob('*manifest*.json'))):
        try:
            collect(json.loads(manifest.read_bytes()))
        except (ValueError, OSError, RecursionError):
            continue
    return generated


def discover_song_lyric_sources(job_dir: str | Path | None) -> list[dict[str, str]]:
    """Return prioritized candidate lyric/score sources inside a VWA song job."""
    if not job_dir:
        return []
    root = Path(job_dir).resolve()
    if not root.is_dir():
        return []
    candidates: list[tuple[int, Path, str]] = []
    seen: set[str] = set()
    generated = _generated_subtitles(root)

    def _add(priority: int, path: Path, kind: str) -> None:
        if not path.is_file():
            return
        resolved = path.resolve()
        if resolved in generated:
            return
        try:
            relative = path.relative_to(root).as_posix().casefold()
        except ValueError:
            if not resolved.is_relative_to(root):
                return
            relative = resolved.relative_to(root).as_posix().casefold()
        if ('.vwa.' in path.name.casefold() or relative.startswith(('delivery/handoff/', 'delivery/previews/',
                'delivery/outputs/', 'delivery/choreography')) or relative == 'delivery/pv.jizura.json'):
            return
        key = str(resolved).casefold()
        if key in seen:
            return
        seen.add(key)
        candidates.append((priority, path, kind))

    # 1. Explicit subtitles in delivery/ or exports/
    for sub in ('delivery', 'exports', 'lyrics', 'subtitles', ''):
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
    _add(27, root / 'midi/lead/lead.quality.json', 'quality')
    # 3. Preparation MIDI files (lead preferred over vocals)
    for rel, prio in (
        ('midi/lead/lead.csv', 29),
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
    if p.name == 'lead.quality.json':
        return _quality_cues(p, _lead_report(p.parent))
    if ext == '.yrc':
        from vwa.preparation.lyrics_sources import parse_yrc
        return validate_cues(parse_yrc(p.read_text(encoding='utf-8-sig')))
    if ext in ('.srt', '.vtt'):
        return parse_srt_vtt(p.read_text(encoding='utf-8-sig', errors='replace'))
    if ext in ('.ass', '.ssa'):
        return parse_ass_ssa(p.read_text(encoding='utf-8-sig', errors='replace'))
    if ext in ('.lrc', '.csv', *_MIDI_SUFFIXES):
        cues, _ = load_lyrics(p)
        return cues
    if ext in _SCORE_SUFFIXES:
        return _cues_from_score(p)
    raise ValueError(f'暂不支持从 {ext or p.name} 提取歌词时间轴。')


_CANDIDATE_ERRORS = (OSError, ValueError, RuntimeError, TypeError, KeyError, OverflowError)


def _lead_report(lead):
    try:
        report = json.loads((lead / 'report.json').read_bytes())
    except (OSError, ValueError):
        return {}
    return report if isinstance(report, dict) else {}


def _quality_cues(path, report, warnings=None):
    midi = path.with_name('lead.mid')
    if report.get('midi_sha256') and midi.is_file() and cached_file_hash(midi) != report['midi_sha256']:
        if warnings is not None:
            warnings.append('lead.mid changed since lead.quality.json; falling back to lead.mid.')
        try:
            midi_cues, _ = load_lyrics(midi)
            if midi_cues:
                return midi_cues
        except _CANDIDATE_ERRORS:
            pass
    rows = json.loads(path.read_bytes())['syllables']
    cues = []
    for row in rows:
        start, end, text = row['start'], row['end'], row['lyric']
        if (type(start) not in (float, int) or type(end) not in (float, int)
                or not isinstance(text, str) or not is_display_lyric(text)):
            raise ValueError('invalid syllable')
        cues.append(Cue(start, end, text, (TimedWord(start, end, text),)))
    return validate_cues(cues)


def choose_lyric_source(root, explicit, report, warnings):
    """Select the highest fidelity readable input and preserve fallback diagnostics."""
    quality = root / 'midi/lead/lead.quality.json'
    if explicit:
        path = Path(explicit).resolve()
        if path == quality:
            return path, _quality_cues(path, report, warnings), 'syllable'
        cues = load_timed_cues(path)
        return path, cues, 'word' if path.suffix.lower() in ('.lrc', '.srt', '.vtt', '.ass', '.ssa', '.yrc') else 'syllable'

    candidates = discover_song_lyric_sources(root)
    lines = []
    for row in candidates:
        if row['kind'] != 'subtitle':
            continue
        path = Path(row['path'])
        try:
            cues = load_timed_cues(path)
            if any(c.words for c in cues):
                return path, cues, 'word'
            if cues:
                lines.append((path, cues, 'line'))
        except _CANDIDATE_ERRORS as exc:
            warnings.append(f'Skipped {path.name}: {exc}')
    for kind in ('score', 'quality', 'midi'):
        paths = [Path(row['path']) for row in candidates if row['kind'] == kind]
        for path in paths:
            try:
                cues = _quality_cues(path, report, warnings) if kind == 'quality' else load_timed_cues(path)
                if cues:
                    if kind == 'quality' and not report.get('midi_sha256'):
                        warnings.append('Syllable timings validated without a MIDI hash.')
                    return path, cues, 'syllable'
            except _CANDIDATE_ERRORS as exc:
                warnings.append(f'Skipped {path.name}: {exc}')
    return lines[0] if lines else (None, [], 'line')


def extract_song_cues(job_dir: str | Path | None = None,
                      source_path: str | Path | None = None) -> tuple[list[Cue], str]:
    """Keep an explicit choice pinned, otherwise try candidates in timing priority order."""
    if source_path:
        return load_timed_cues(source_path), str(source_path)
    if not job_dir:
        return [], ''
    root = Path(job_dir).resolve()
    warnings = []
    path, cues, _ = choose_lyric_source(root, None, _lead_report(root / 'midi/lead'), warnings)
    for warning in warnings:
        logging.getLogger(__name__).debug('%s', warning)
    return cues, str(path) if path else ''


def render_jizura_lrc(
    cues: Iterable[Cue],
    *,
    interlude_threshold_s: float = 4.0,
    offset_seconds: float = 0.0,
    **options,
) -> tuple[str, int]:
    from vwa.delivery.pv_director import render_directed_jizura_lrc
    return render_directed_jizura_lrc(cues, interlude_threshold_s=interlude_threshold_s,
                                      offset_seconds=offset_seconds, **options)


def render_ass(cues: Iterable[Cue], *, width=1920, height=1080, font_name='Microsoft YaHei',
               offset_seconds=0.0, style_mode='line', translation_cues=None, sample_rate=48000):
    from vwa.delivery.handoff_subtitles import render_karaoke_ass
    return render_karaoke_ass(cues, width=width, height=height, font_name=font_name,
                              offset_seconds=offset_seconds, style_mode=style_mode,
                              translation_cues=translation_cues, sample_rate=sample_rate)
