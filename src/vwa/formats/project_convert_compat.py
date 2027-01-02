"""Compatibility, language-detection, and normalization helpers for Project Convert.

Kept separate from project_convert_worker.py and project_convert_service.py so both
stay below the 800-line architecture ratchet with zero circular imports.
"""
from __future__ import annotations

import json
import math
from bisect import bisect_right
import os
from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

_CJK_RE = re.compile(r'[\u4e00-\u9fff]')
_KANA_RE = re.compile(r'[\u3040-\u30ff]')
_LATIN_RE = re.compile(r'[A-Za-z]')
_USTX_MASKED_CURVE_RE = re.compile(r'(?m)^([ \t]*type:[ \t]*)MaskedCurve([ \t]*(?:#.*)?)$')
_NON_WORD_EDGE_RE = re.compile(r'^[^\w\u3040-\u30ff\u4e00-\u9fff]+|[^\w\u3040-\u30ff\u4e00-\u9fff]+$')
_GEMINATE_RE = re.compile(r'^([bcdfghjklmnpqrstvwxyz])\1([a-z]+)$')

# Standard Japanese romaji syllables (Hepburn + Kunrei + loanword morae + common vowel clusters)
_JA_ROMAJI_SYLLABLES = frozenset({
    'a', 'i', 'u', 'e', 'o', 'n', 'nn',
    'ka', 'ki', 'ku', 'ke', 'ko', 'kya', 'kyu', 'kyo',
    'ga', 'gi', 'gu', 'ge', 'go', 'gya', 'gyu', 'gyo',
    'sa', 'si', 'shi', 'su', 'se', 'so', 'sha', 'shu', 'sho', 'sya', 'syu', 'syo', 'she',
    'za', 'zi', 'ji', 'zu', 'ze', 'zo', 'ja', 'ju', 'jo', 'jya', 'jyu', 'jyo', 'je',
    'ta', 'ti', 'chi', 'tu', 'tsu', 'te', 'to', 'cha', 'chu', 'cho', 'tya', 'tyu', 'tyo', 'che', 'tsa', 'tsi', 'tse', 'tso',
    'da', 'di', 'du', 'de', 'do', 'dzu', 'dya', 'dyu', 'dyo',
    'na', 'ni', 'nu', 'ne', 'no', 'nya', 'nyu', 'nyo',
    'ha', 'hi', 'hu', 'fu', 'he', 'ho', 'hya', 'hyu', 'hyo', 'fa', 'fi', 'fe', 'fo',
    'ba', 'bi', 'bu', 'be', 'bo', 'bya', 'byu', 'byo',
    'pa', 'pi', 'pu', 'pe', 'po', 'pya', 'pyu', 'pyo',
    'ma', 'mi', 'mu', 'me', 'mo', 'mya', 'myu', 'myo',
    'ya', 'yi', 'yu', 'ye', 'yo',
    'ra', 'ri', 'ru', 're', 'ro', 'rya', 'ryu', 'ryo',
    'wa', 'wi', 'wu', 'we', 'wo',
    'va', 'vi', 'vu', 've', 'vo',
    # Common diphthong / nasalized romaji single-note lyrics in SV/UTAU/VSQX
    'ai', 'ao', 'au', 'ei', 'oi', 'ou', 'ui',
    'kai', 'sai', 'tai', 'nai', 'hai', 'mai', 'rai', 'wai', 'gai', 'zai', 'dai', 'bai', 'pai',
    'kei', 'sei', 'tei', 'nei', 'hei', 'mei', 'rei', 'gei', 'zei', 'dei', 'bei', 'pei',
    'kou', 'sou', 'tou', 'nou', 'hou', 'mou', 'rou', 'gou', 'zou', 'dou', 'bou', 'pou',
    'kan', 'san', 'tan', 'nan', 'han', 'man', 'ran', 'wan', 'gan', 'zan', 'dan', 'ban', 'pan',
    'kin', 'sin', 'shin', 'tin', 'chin', 'nin', 'hin', 'min', 'rin', 'gin', 'jin', 'bin', 'pin',
    'kun', 'sun', 'tsun', 'nun', 'fun', 'mun', 'run', 'gun', 'zun', 'bun', 'pun',
    'ken', 'sen', 'ten', 'nen', 'hen', 'men', 'ren', 'gen', 'zen', 'den', 'ben', 'pen',
    'kon', 'son', 'ton', 'non', 'hon', 'mon', 'ron', 'gon', 'zon', 'don', 'bon', 'pon',
    'shun', 'chun', 'jun', 'ryo', 'kyo', 'sho', 'cho', 'nyo', 'hyo', 'myo',
})
_EN_STRONG_WORDS = frozenset({
    'the', 'and', 'you', 'that', 'with', 'this', 'from', 'your', 'have', 'they',
    'will', 'what', 'when', 'where', 'there', 'their', 'about', 'would', 'could',
    'should', 'love', 'heart', 'world', 'night', 'light', 'dream', 'time', 'life',
    'eyes', 'mind', 'soul', 'feel', 'know', 'want', 'need', 'just', 'like', 'never',
    'always', 'every', 'still', 'again', 'away', 'back', 'down', 'into', 'over',
    'under', 'through', 'because', 'before', 'after', 'until', 'while', 'hello',
    'good', 'more', 'some', 'only', 'come', 'make', 'take', 'give', 'find', 'hold',
    'keep', 'let', 'say', 'see', 'look', 'here', 'now', 'all', 'out', 'not', 'but',
    'for', 'are', 'was', 'were', 'been', 'being', 'has', 'had', 'can', 'may', 'our',
    'his', 'her', 'she', 'him', 'who', 'why', 'how', 'one', 'two', 'day', 'way',
})
_CONTROL_LYRICS = frozenset({'', '-', '+', '+~', '+*', '~', 'r', 'sil', 'sp', 'pau', 'br', 'ap', 'ー'})


def strip_extended_prefix(path: str | Path) -> str:
    """Remove Windows \\\\?\\ extended-length prefix for clean UI display & QUrl.fromLocalFile."""
    text = str(path or '')
    if text.startswith('\\\\?\\UNC\\'):
        return '\\\\' + text[8:]
    if text.startswith('\\\\?\\'):
        return text[4:]
    return text


def friendly_project_error(exc: Exception, *, file_name: str = '') -> str:
    """Translate raw low-level parser exceptions into clear Chinese user guidance."""
    msg = str(exc or '').strip()
    label = f'「{file_name}」' if file_name else '所选文件'
    if isinstance(exc, json.JSONDecodeError):
        return f'{label} JSON 结构损坏或不完整，无法解析为有效工程。'
    if isinstance(exc, ET.ParseError):
        return f'{label} XML 结构损坏或不完整，无法解析为有效工程。'
    if isinstance(exc, zipfile.BadZipFile):
        return f'{label} 压缩包结构损坏，不是有效的 VPR/工程文件。'
    if isinstance(exc, UnicodeDecodeError):
        return f'{label} 文本编码异常或文件已损坏，无法读取。'
    if isinstance(exc, PermissionError):
        return f'没有权限访问 {label}，请检查文件是否被其他程序占用。'
    if isinstance(exc, FileNotFoundError):
        if _CJK_RE.search(msg):
            return msg
        return f'找不到 {label} 或关联依赖文件，请确认路径有效。'
    if msg and _CJK_RE.search(msg):
        return msg
    return f'无法解析 {label}：{msg or type(exc).__name__}'


def _is_ja_romaji_token(token: str) -> bool:
    t = token.lower()
    if t in _JA_ROMAJI_SYLLABLES:
        return True
    # Geminate sokuon (e.g. tto, kka, ssa, cchi, ttsu)
    m = _GEMINATE_RE.match(t)
    if m and (m.group(1) + m.group(2)) in _JA_ROMAJI_SYLLABLES:
        return True
    if t.startswith('tch') and ('ch' + t[3:]) in _JA_ROMAJI_SYLLABLES:
        return True
    return False


def _kana_table():
    rows = {'': 'あいうえお', 'k': 'かきくけこ', 'g': 'がぎぐげご', 's': 'さしすせそ',
            'z': 'ざじずぜぞ', 't': 'たちつてと', 'd': 'だぢづでど', 'n': 'なにぬねの',
            'h': 'はひふへほ', 'b': 'ばびぶべぼ', 'p': 'ぱぴぷぺぽ', 'm': 'まみむめも',
            'r': 'らりるれろ'}
    table = {prefix + v: k for prefix, row in rows.items() for v, k in zip('aiueo', row)}
    table.update(n='ん', nn='ん', shi='し', chi='ち', tsu='つ', fu='ふ', ji='じ', dzu='づ',
                 ya='や', yi='い', yu='ゆ', ye='いぇ', yo='よ', wa='わ', wi='うぃ', wu='う',
                 we='うぇ', wo='を', she='しぇ', che='ちぇ', je='じぇ', vu='ゔ')
    for prefix, base in zip(('ky', 'gy', 'sh', 'sy', 'j', 'jy', 'ch', 'ty', 'dy', 'ny',
                             'hy', 'by', 'py', 'my', 'ry'), 'きぎししじじちちぢにひびぴみり', strict=True):
        table.update({prefix + v: base + k for v, k in zip('auo', 'ゃゅょ')})
    for prefix, base in (('f', 'ふ'), ('v', 'ゔ'), ('ts', 'つ')):
        table.update({prefix + v: base + k for v, k in zip('aieo', 'ぁぃぇぉ')})
    for token in _JA_ROMAJI_SYLLABLES - table.keys():
        table[token] = table[token[:-1]] + table[token[-1]]
    return table


_CCS_KANA = _kana_table()


def ccs_lyric(lyric, kana=None):
    """Convert one recognized Japanese note, leaving controls and mixed text intact."""
    token = lyric.strip().lower()
    if token == '-':
        return 'ー'
    if not _is_ja_romaji_token(token):
        return lyric
    prefix = ''
    if _GEMINATE_RE.match(token) or token.startswith('tch'):
        prefix, token = 'っ', token[1:]
    if token == 'nn':
        token = 'n'
    value = kana.to_hiragana(token) if kana else ''
    return prefix + (value if re.fullmatch('[ぁ-ゖ]+', value) else _CCS_KANA[token])


def prepare_ccs_project(project, language):
    from vwa.app.common import ROOT
    from vwa.app.vwa_io import bundled_export_module

    draft = project.model_copy(deep=True)
    if language == 'ja':
        try:
            kana = bundled_export_module(ROOT, 'wanakana.japanese')
        except ImportError:
            kana = None
        for track in draft.track_list:
            for note in getattr(track, 'note_list', ()):
                lyric = ccs_lyric(note.lyric, kana)
                if lyric != note.lyric:
                    note.lyric = lyric
                    note.pronunciation = None
    return draft


def detect_tracks_language(tracks) -> str:
    """Detect zh / ja / en from SingingTrack note lyrics, distinguishing Japanese romaji from English."""
    cjk = kana = latin_total = ja_romaji = en_strong = non_romaji = 0
    for track in tracks:
        for note in getattr(track, 'note_list', ()):
            lyr = str(getattr(note, 'lyric', '') or '').strip()
            if not lyr or lyr.casefold() in _CONTROL_LYRICS:
                continue
            if _KANA_RE.search(lyr):
                kana += 1
            elif _CJK_RE.search(lyr):
                cjk += 1
            elif _LATIN_RE.search(lyr):
                parts = [p for p in re.split(r"[\s_\-]+", lyr) if _LATIN_RE.search(p)]
                for part in parts:
                    clean = re.sub(r"^[^A-Za-z']+|[^A-Za-z']+$", '', part).lower()
                    if not clean or clean in _CONTROL_LYRICS:
                        continue
                    latin_total += 1
                    if clean in _EN_STRONG_WORDS or "'" in clean:
                        en_strong += 1
                    if _is_ja_romaji_token(clean):
                        ja_romaji += 1
                    else:
                        non_romaji += 1

    if kana > 0 and kana >= cjk and kana >= latin_total:
        return 'ja'
    if cjk > 0 and cjk >= latin_total:
        return 'zh'
    if latin_total > 0:
        if en_strong >= max(2, int(latin_total * 0.08)):
            return 'en'
        if ja_romaji >= max(3, int(latin_total * 0.72)) and non_romaji <= int(latin_total * 0.20):
            return 'ja'
        return 'en'
    return 'zh'


def patch_ustx_masked_curve(raw_text: str) -> tuple[str, int]:
    """Downgrade modern OpenUtau `type: MaskedCurve` expressions to `type: Curve` for LibreSVIP 2.9.2."""
    return _USTX_MASKED_CURVE_RE.subn(r'\1Curve\2', raw_text)


def detect_ust_encoding(path: Path) -> str:
    """Detect whether a .ust file is UTF-8 (UST 2.0 / OpenUtau) or legacy Shift-JIS."""
    try:
        raw = path.read_bytes()[:4096]
    except OSError:
        return 'SHIFT_JIS'
    if raw.startswith(b'\xef\xbb\xbf'):
        return 'utf-8'
    head_ascii = raw.decode('latin-1', errors='ignore').lower()
    if 'charset=utf-8' in head_ascii or 'charset=utf8' in head_ascii:
        return 'utf-8'
    try:
        full = path.read_bytes()
        full.decode('utf-8')
        if any(b >= 0x80 for b in full):
            try:
                full.decode('shift_jis')
            except UnicodeDecodeError:
                return 'utf-8'
    except (OSError, UnicodeDecodeError):
        pass
    return 'SHIFT_JIS'


def normalize_ds_candidate(token: str, table: dict[str, str], *, is_ja: bool) -> str | None:
    """Try progressively normalized forms (case, edge punctuation, sokuon, multi-token split) against DS dict."""
    raw = str(token or '').strip()
    if not raw:
        return None
    if raw in table:
        return raw
    low = raw.lower()
    if low in table:
        return low
    stripped = _NON_WORD_EDGE_RE.sub('', low)
    if stripped and stripped in table:
        return stripped
    # Space/hyphen-separated compound syllable (e.g. "ro n" -> "ro")
    if ' ' in stripped or '_' in stripped:
        first = re.split(r'[\s_]+', stripped)[0]
        if first in table:
            return first
    if is_ja and stripped:
        # Japanese sokuon geminate consonant (e.g. "tto" -> "to", "kka" -> "ka", "cchi" -> "chi", "tchi" -> "chi")
        m = _GEMINATE_RE.match(stripped)
        if m:
            folded = m.group(1) + m.group(2)
            if folded in table:
                return folded
        if stripped.startswith('tch') and ('ch' + stripped[3:]) in table:
            return 'ch' + stripped[3:]
        if stripped.startswith('ltu') or stripped.startswith('xtu'):
            if 'tsu' in table:
                return 'tsu'
        # Trailing repeated vowel (e.g. "aa" -> "a", "oo" -> "o")
        dedup = re.sub(r'([aeiou])\1+$', r'\1', stripped)
        if dedup != stripped and dedup in table:
            return dedup
        # Two-mora romaji compounds written on one note (e.g. "kai"->"ka", "nai"->"na", "mon"->"mo", "shou"->"sho")
        if len(stripped) >= 3 and stripped[-1] in ('i', 'u', 'n'):
            stem = stripped[:-1]
            if stem in table:
                return stem
    return None


def prepare_diffsinger_project(draft, *, language: str) -> tuple[Any, str, int, list[str]]:
    """Auto-select DS dictionary and normalize rest/slur/geminate/compound syllables before dump."""
    from libresvip.core.lyric_phoneme.chinese import get_pinyin_series
    from libresvip.core.lyric_phoneme.japanese import to_romaji
    from libresvip.model.base import SingingTrack
    from libresvip.plugins.ds.utils.phoneme_dict import get_opencpop_dict

    zh_table = get_opencpop_dict('opencpop-extension')
    ja_table = get_opencpop_dict('japanese_dict_full')
    rest_markers = {'', 'r', 'sil', 'sp', 'pau', 'br', 'ap'}
    slur_markers = {'+', '~', '+~', '+*', 'ー'}

    def _resolve(lyr: str, pron: str, table: dict[str, str], is_ja: bool) -> str | None:
        for cand in (pron, lyr):
            hit = normalize_ds_candidate(cand, table, is_ja=is_ja)
            if hit is not None:
                return hit
        if is_ja:
            rom = to_romaji(lyr).strip().lower()
            hit = normalize_ds_candidate(rom, table, is_ja=True)
            if hit is not None:
                return hit
        else:
            py_list = get_pinyin_series([lyr])
            py = (py_list[0] if py_list else '').strip().lower()
            hit = normalize_ds_candidate(py, table, is_ja=False)
            if hit is not None:
                return hit
        return None

    singing_notes = [n for tr in draft.track_list if isinstance(tr, SingingTrack) for n in tr.note_list]
    zh_hits = ja_hits = 0
    for note in singing_notes:
        lyr = str(note.lyric or '').strip()
        pron = str(note.pronunciation or '').strip() if note.pronunciation is not None else ''
        if (lyr.casefold() in rest_markers and not pron) or lyr in slur_markers or '-' in lyr:
            continue
        if _resolve(lyr, pron, zh_table, False) is not None:
            zh_hits += 1
        if _resolve(lyr, pron, ja_table, True) is not None:
            ja_hits += 1

    use_ja = (ja_hits > zh_hits) or (ja_hits == zh_hits and language == 'ja')
    dict_name = 'japanese_dict_full' if use_ja else 'opencpop-extension'
    table = ja_table if use_ja else zh_table
    fallback_vowel = 'a' if 'a' in table else next(iter(table))

    skipped = 0
    first_track_skipped = 0
    singing_idx = 0
    substituted: list[str] = []
    cleaned_tracks = []
    for tr in draft.track_list:
        if not isinstance(tr, SingingTrack):
            cleaned_tracks.append(tr)
            continue
        is_first = (singing_idx == 0)
        singing_idx += 1
        kept = []
        last_pron = fallback_vowel
        prev_was_skipped = False
        for note in tr.note_list:
            lyr = str(note.lyric or '').strip()
            pron = str(note.pronunciation or '').strip() if note.pronunciation is not None else ''
            if lyr.casefold() in rest_markers and not pron:
                skipped += 1
                if is_first:
                    first_track_skipped += 1
                prev_was_skipped = True
                continue
            if lyr in slur_markers or '-' in lyr:
                if not kept:
                    skipped += 1
                    if is_first:
                        first_track_skipped += 1
                    prev_was_skipped = True
                    continue
                prev_end = int(kept[-1].start_pos) + int(kept[-1].length)
                gap = int(note.start_pos) - prev_end
                # Never emit a DS slur after a rest or gap (>30 ticks) — DiffSinger inserts 'rest'
                # before the slur, desynchronizing note_seq vs text in LibreSVIP's DS parser.
                if prev_was_skipped or gap > 30:
                    kept.append(note.model_copy(update={'lyric': last_pron, 'pronunciation': last_pron}))
                else:
                    kept.append(note.model_copy(update={'lyric': '-', 'pronunciation': None}))
                prev_was_skipped = False
                continue
            resolved = _resolve(lyr, pron, table, use_ja)
            if resolved is None:
                # Pure digits or punctuation carry no vocal syllable in DS
                if not _CJK_RE.search(lyr) and not _KANA_RE.search(lyr) and not _LATIN_RE.search(lyr):
                    skipped += 1
                    if is_first:
                        first_track_skipped += 1
                    prev_was_skipped = True
                    continue
                resolved = fallback_vowel
                if len(substituted) < 8 and lyr not in substituted:
                    substituted.append(lyr)
            last_pron = resolved
            prev_was_skipped = False
            updates: dict[str, Any] = {'pronunciation': resolved}
            # DiffSinger serializes `text` as a space-delimited string; whitespace inside a single
            # note's lyric splits into multiple tokens and desynchronizes `text` vs `note_seq`.
            if not lyr or any(ch.isspace() for ch in lyr):
                updates['lyric'] = resolved
            kept.append(note.model_copy(update=updates))
        cleaned_tracks.append(tr.model_copy(update={'note_list': kept}))

    warnings: list[str] = []
    if substituted:
        sample = '、'.join(substituted[:5])
        warnings.append(
            f'DiffSinger 词典（{dict_name}）中未收录部分特殊音节（如 {sample}），已自动回退为「{fallback_vowel}」以保证可导出，请在目标软件中复核。'
        )
    return draft.model_copy(update={'track_list': cleaned_tracks}), dict_name, first_track_skipped, warnings


def vsqx_english_dict_available(root: Path) -> bool:
    """Return True when the optional vocal2midi CMU English dictionary is installed."""
    from vwa.formats.vocaloid_english import DICTIONARY_PATH

    candidates = [root / DICTIONARY_PATH]
    explicit = os.environ.get('VWA_EXPORT_RUNTIME', '').strip()
    if explicit:
        exp_path = Path(explicit)
        candidates.append(exp_path.parent.parent / DICTIONARY_PATH)
    return any(p.is_file() for p in candidates)


_UFDATA_PITCH_POINT_LIMIT = 350_000
_OPENSVIP_MIN_SENTINEL_X = -192_000
_OPENSVIP_MAX_SENTINEL_X = 1_073_741_823


def _downsample_runs_to_budget(runs: list[list[tuple[int, float]]], budget: int) -> list[list[tuple[int, float]]]:
    """Uniformly decimate inside each contiguous run to fit ``budget`` while preserving endpoints and None breaks."""
    # Each run needs at most len(run) points plus 1 trailing break sentinel.
    total = sum(len(r) + 1 for r in runs)
    if total <= budget:
        return runs
    overhead = len(runs) * 3  # endpoints + trailing break per run
    available = max(len(runs) * 2, budget - overhead)
    interior_total = sum(max(0, len(r) - 2) for r in runs)
    if interior_total <= 0:
        return [[r[0], r[-1]] if len(r) > 1 else r for r in runs[: max(1, budget // 3)]]
    keep_ratio = min(1.0, available / interior_total)
    stride = max(2, math.ceil(1.0 / max(keep_ratio, 1e-6)))
    downsampled: list[list[tuple[int, float]]] = []
    for run in runs:
        if len(run) <= 2:
            downsampled.append(run)
            continue
        reduced = [run[0], *run[1:-1:stride], run[-1]]
        downsampled.append(reduced)
    return downsampled


def _emit_ufdata_absolute_runs(runs: list[list[tuple[int, float]]]) -> dict[str, Any] | None:
    """Serialize ordered absolute pitch runs into spec-compliant UFData v1 ticks/values.

    UtaFormatix Data v1 requires strictly ascending ``ticks`` and JSON ``null``
    (Python ``None``) as the break/default sentinel when ``isAbsolute`` is True.
    """
    ordered = [run for run in runs if run]
    if not ordered:
        return None
    ordered.sort(key=lambda r: r[0][0])

    # Downsample inside contiguous runs if needed so None phrase breaks are preserved.
    estimated = sum(len(r) + 1 for r in ordered)
    if estimated > _UFDATA_PITCH_POINT_LIMIT:
        ordered = _downsample_runs_to_budget(ordered, _UFDATA_PITCH_POINT_LIMIT)

    ticks: list[int] = []
    values: list[float | None] = []
    for run in ordered:
        started_run = False
        for t, v in run:
            if ticks:
                last_t = ticks[-1]
                if t < last_t:
                    continue
                if t == last_t:
                    values[-1] = v
                    started_run = True
                    continue
                if not started_run and t > last_t + 1 and values[-1] is not None:
                    ticks.append(last_t + 1)
                    values.append(None)
            ticks.append(t)
            values.append(v)
            started_run = True

    if ticks and values[-1] is not None:
        ticks.append(ticks[-1] + 1)
        values.append(None)

    if not any(v is not None for v in values):
        return None
    if len(ticks) > _UFDATA_PITCH_POINT_LIMIT:
        ordered = _downsample_runs_to_budget(ordered, max(1000, _UFDATA_PITCH_POINT_LIMIT - len(ordered) * 2))
        return _emit_ufdata_absolute_runs(ordered)
    return {'ticks': ticks, 'values': values, 'isAbsolute': True}


def extract_ufdata_pitch_from_curve(points: Any, *, first_bar_tick: int = 1920) -> dict[str, Any] | None:
    """Convert an OpenSVIP pitch ParamCurve point list to clean UFData v1 pitch data.

    Translates OpenSVIP ``y <= -100`` break sentinels into strict-monotonic ticks
    with ``null`` breaks, avoiding LibreSVIP's non-standard ``0`` break markers
    and duplicate boundary timestamps that cause ACE Studio / UtaFormatix to drop
    the pitch curve.
    """
    if not points:
        return None
    runs: list[list[tuple[int, float]]] = []
    current: list[tuple[int, float]] = []
    for pt in points:
        if hasattr(pt, 'x') and hasattr(pt, 'y'):
            raw_x, raw_y = pt.x, pt.y
        elif isinstance(pt, (tuple, list)) and len(pt) >= 2:
            raw_x, raw_y = pt[0], pt[1]
        else:
            continue
        if type(raw_x) not in (int, float) or type(raw_y) not in (int, float):
            continue
        if not (math.isfinite(raw_x) and math.isfinite(raw_y)):
            continue
        x = int(round(raw_x))
        y = float(raw_y)
        if x <= _OPENSVIP_MIN_SENTINEL_X or x >= _OPENSVIP_MAX_SENTINEL_X:
            if current:
                runs.append(current)
                current = []
            continue
        if y <= -100.0 or y <= 0.0:
            if current:
                runs.append(current)
                current = []
            continue
        if not (100.0 <= y <= 12700.0):
            continue
        tick = x - int(first_bar_tick)
        if tick < 0:
            continue
        semitone = round(y / 100.0, 6)
        if current and tick == current[-1][0]:
            current[-1] = (tick, semitone)
        elif current and tick < current[-1][0]:
            runs.append(current)
            current = [(tick, semitone)]
        else:
            current.append((tick, semitone))
    if current:
        runs.append(current)
    return _emit_ufdata_absolute_runs(runs)


def sanitize_ufdata_pitch_dict(pitch: Any) -> dict[str, Any] | None:
    """Normalize an existing UFData pitch dict to strictly ascending ticks and null breaks."""
    if not isinstance(pitch, dict):
        return None
    raw_ticks = pitch.get('ticks')
    raw_values = pitch.get('values')
    is_absolute = pitch.get('isAbsolute')
    if (not isinstance(raw_ticks, list) or not isinstance(raw_values, list)
            or len(raw_ticks) != len(raw_values) or type(is_absolute) is not bool):
        return None
    if not raw_ticks:
        return None
    if not is_absolute:
        dedup: dict[int, float] = {}
        for t, v in zip(raw_ticks, raw_values):
            if type(t) is int and t >= 0 and type(v) in (int, float) and math.isfinite(v) and -128.0 <= v <= 128.0:
                dedup[t] = round(float(v), 6)
        if not dedup or all(v == 0.0 for v in dedup.values()):
            return None
        sorted_ticks = sorted(dedup)
        return {'ticks': sorted_ticks, 'values': [dedup[t] for t in sorted_ticks], 'isAbsolute': False}

    runs: list[list[tuple[int, float]]] = []
    current: list[tuple[int, float]] = []
    for t, v in zip(raw_ticks, raw_values):
        if type(t) is not int or t < 0:
            continue
        if v is None or (type(v) in (int, float) and (not math.isfinite(v) or v <= 0.0)):
            if current:
                runs.append(current)
                current = []
            continue
        if type(v) not in (int, float) or v > 127.0:
            continue
        val = round(float(v), 6)
        if current and t == current[-1][0]:
            current[-1] = (t, val)
        elif current and t < current[-1][0]:
            runs.append(current)
            current = [(t, val)]
        else:
            current.append((t, val))
    if current:
        runs.append(current)
    return _emit_ufdata_absolute_runs(runs)


def _first_bar_tick_from_project(project: Any) -> int:
    meters = getattr(project, 'time_signature_list', None) or []
    if meters:
        first = meters[0]
        if hasattr(first, 'bar_length'):
            return int(round(first.bar_length()))
        numer = int(getattr(first, 'numerator', 4) or 4)
        denom = int(getattr(first, 'denominator', 4) or 4)
        return int(round(1920.0 * numer / denom))
    return 1920


def normalize_ufdata_pitch(
    ufdata_path: Path,
    project: Any,
    *,
    strip_pitch: bool = False,
) -> dict[str, int]:
    """Rewrite UFData pitch curves from the OpenSVIP project into spec-compliant UFData v1."""
    doc = json.loads(ufdata_path.read_text(encoding='utf-8-sig'))
    proj_obj = doc.get('project') if isinstance(doc, dict) else None
    uf_tracks = proj_obj.get('tracks') if isinstance(proj_obj, dict) else None
    if not isinstance(uf_tracks, list):
        raise ValueError('UFData 输出结构无效，缺少轨道列表。')

    singing_tracks = [t for t in getattr(project, 'track_list', ()) if hasattr(t, 'note_list')]
    if len(uf_tracks) != len(singing_tracks):
        raise ValueError('UFData 输出轨数与源工程不一致，无法写入音高曲线。')

    first_bar_tick = _first_bar_tick_from_project(project)
    expected_tracks_with_pitch = 0
    tracks_with_pitch = 0
    total_pitch_points = 0

    for uf_track, singing_track in zip(uf_tracks, singing_tracks):
        if not isinstance(uf_track, dict):
            continue
        if strip_pitch:
            uf_track['pitch'] = None
            continue
        pitch_curve = getattr(getattr(singing_track, 'edited_params', None), 'pitch', None)
        points_obj = getattr(pitch_curve, 'points', None)
        raw_points = list(getattr(points_obj, 'root', None) or ())
        rebuilt = extract_ufdata_pitch_from_curve(raw_points, first_bar_tick=first_bar_tick)
        if rebuilt is not None:
            expected_tracks_with_pitch += 1
            uf_track['pitch'] = rebuilt
            tracks_with_pitch += 1
            total_pitch_points += sum(1 for v in rebuilt['values'] if v is not None)
        else:
            sanitized = sanitize_ufdata_pitch_dict(uf_track.get('pitch'))
            uf_track['pitch'] = sanitized
            if sanitized is not None:
                tracks_with_pitch += 1
                total_pitch_points += sum(1 for v in sanitized['values'] if v is not None)

    ufdata_path.write_text(json.dumps(doc, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    return {
        'expected_tracks_with_pitch': expected_tracks_with_pitch,
        'tracks_with_pitch': tracks_with_pitch,
        'total_pitch_points': total_pitch_points,
    }


def verify_ufdata_pitch_output(
    doc: dict[str, Any],
    *,
    expected_tracks_with_pitch: int,
    strip_pitch: bool,
) -> None:
    """Verify read-back UFData pitch conforms to utaformatix-data v1 without lost curves."""
    proj_obj = doc.get('project') if isinstance(doc, dict) else None
    tracks = proj_obj.get('tracks') if isinstance(proj_obj, dict) else None
    if not isinstance(tracks, list):
        raise ValueError('UFData 输出的音高曲线回读校验失败，未写出这个文件。')

    actual_with_pitch = 0
    for track in tracks:
        if not isinstance(track, dict):
            continue
        pitch = track.get('pitch')
        if pitch is None:
            continue
        if not isinstance(pitch, dict):
            raise ValueError('UFData 输出的音高曲线回读校验失败，未写出这个文件。')
        ts = pitch.get('ticks')
        vs = pitch.get('values')
        is_abs = pitch.get('isAbsolute')
        if (not isinstance(ts, list) or not isinstance(vs, list)
                or len(ts) != len(vs) or type(is_abs) is not bool):
            raise ValueError('UFData 输出的音高曲线回读校验失败，未写出这个文件。')
        if strip_pitch and any(v is not None for v in vs):
            raise ValueError('UFData 剥离音高后仍残留音高曲线，未写出这个文件。')
        if any(type(t) is not int or t < 0 for t in ts) or any(a >= b for a, b in zip(ts, ts[1:])):
            raise ValueError('UFData 输出的音高曲线时间轴无效，未写出这个文件。')
        if is_abs:
            if any(v is not None and (type(v) not in (int, float) or not math.isfinite(v) or not (0.0 < v <= 127.0))
                   for v in vs):
                raise ValueError('UFData 输出的音高曲线包含无效断点或越界音高，未写出这个文件。')
        if any(v is not None for v in vs):
            actual_with_pitch += 1

    if not strip_pitch and actual_with_pitch < expected_tracks_with_pitch:
        raise ValueError('UFData 输出的音高曲线回读校验失败，未写出这个文件。')


def _coerce_acep_float(value: Any) -> float | None:
    if value is None or type(value) is bool:
        return None
    if type(value) in (int, float):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            num = float(text)
        except ValueError:
            return None
        return num if math.isfinite(num) else None
    return None


def _parse_acep_anchor_runs(raw_points: Any) -> list[list[tuple[float, float]]]:
    """Parse ACE Studio anchor points (flat [t, v, ...] or nested [[t, v], ...]) into gap-split runs."""
    if not isinstance(raw_points, list) or not raw_points:
        return []
    pairs: list[tuple[Any, Any]] = []
    if isinstance(raw_points[0], (list, tuple)):
        for item in raw_points:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                pairs.append((item[0], item[1]))
    elif len(raw_points) >= 2:
        for i in range(0, len(raw_points) - 1, 2):
            pairs.append((raw_points[i], raw_points[i + 1]))

    runs: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    # v30 tapers to/from zero over several ticks. Only trim a steep
    # monotone ramp directly attached to zero, keeping the voiced endpoint.
    mute = set()
    for i, (raw_t, raw_v) in enumerate(pairs):
        origin = _coerce_acep_float(raw_t)
        if origin is None or _coerce_acep_float(raw_v) != 0:
            continue
        for direction in (-1, 1):
            t, v = origin, 0.
            j = i + direction
            while 0 <= j < len(pairs):
                x, y = map(_coerce_acep_float, pairs[j])
                if (x is None or y is None or not 0 < (x - t) * direction
                        or abs(x - origin) > 12 or y - v < 2 * abs(x - t)):
                    break
                if v > 0:
                    mute.add(j - direction)
                t, v = x, y
                j += direction
    for index, (raw_t, raw_v) in enumerate(pairs):
        t = _coerce_acep_float(raw_t)
        if t is None:
            if current:
                runs.append(current)
                current = []
            continue
        v = None if index in mute else _coerce_acep_float(raw_v)
        if v is None or v <= 0.0 or v > 127.0:
            if current:
                runs.append(current)
                current = []
            continue
        if current and t < current[-1][0]:
            runs.append(current)
            current = [(t, v)]
        elif current and t == current[-1][0]:
            current[-1] = (t, v)
        else:
            current.append((t, v))
    if current:
        runs.append(current)
    return runs


def _monotonic_hermite_eval(points: list[tuple[float, float]], query_ticks: list[int]) -> list[float]:
    """Evaluate Fritsch-Carlson monotonic cubic Hermite spline (matching ACE Studio MonotonicHermite)."""
    n = len(points)
    if n == 1:
        return [points[0][1] for _ in query_ticks]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    if n == 2:
        dx = xs[1] - xs[0]
        if dx <= 0.0:
            return [ys[0] for _ in query_ticks]
        slope = (ys[1] - ys[0]) / dx
        return [ys[0] + slope * (q - xs[0]) for q in query_ticks]

    h = [xs[i + 1] - xs[i] for i in range(n - 1)]
    d = [(ys[i + 1] - ys[i]) / h[i] if h[i] > 0.0 else 0.0 for i in range(n - 1)]
    m = [0.0] * n
    m[0] = d[0]
    m[-1] = d[-1]
    for i in range(1, n - 1):
        if d[i - 1] * d[i] > 0.0:
            w1 = 2.0 * h[i] + h[i - 1]
            w2 = h[i] + 2.0 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i])
        else:
            m[i] = 0.0
    # Clamp endpoint tangents for monotonicity
    if d[0] == 0.0:
        m[0] = 0.0
    elif m[0] * d[0] < 0.0:
        m[0] = 0.0
    elif abs(m[0]) > 3.0 * abs(d[0]):
        m[0] = 3.0 * d[0]
    if d[-1] == 0.0:
        m[-1] = 0.0
    elif m[-1] * d[-1] < 0.0:
        m[-1] = 0.0
    elif abs(m[-1]) > 3.0 * abs(d[-1]):
        m[-1] = 3.0 * d[-1]

    out: list[float] = []
    seg = 0
    for q in query_ticks:
        if q <= xs[0]:
            out.append(ys[0])
            continue
        if q >= xs[-1]:
            out.append(ys[-1])
            continue
        while seg + 1 < n - 1 and q > xs[seg + 1]:
            seg += 1
        dx = h[seg]
        if dx <= 0.0:
            out.append(ys[seg])
            continue
        s = (q - xs[seg]) / dx
        s2 = s * s
        s3 = s2 * s
        h00 = 2.0 * s3 - 3.0 * s2 + 1.0
        h10 = s3 - 2.0 * s2 + s
        h01 = -2.0 * s3 + 3.0 * s2
        h11 = s3 - s2
        out.append(h00 * ys[seg] + h10 * dx * m[seg] + h01 * ys[seg + 1] + h11 * dx * m[seg + 1])
    return out


def _acep_tempo_ticks_to_secs(tempos: list[tuple[int, float]]) -> Any:
    """Build a fast tick -> seconds converter from sorted (tick, bpm) tempo events."""
    ordered = sorted(tempos, key=lambda item: item[0])
    if not ordered or ordered[0][0] != 0:
        ordered.insert(0, (0, ordered[0][1] if ordered else 120.0))
    starts: list[int] = []
    cum_secs: list[float] = []
    bpms: list[float] = []
    acc = 0.0
    for idx, (pos, bpm) in enumerate(ordered):
        if idx > 0:
            acc += (pos - ordered[idx - 1][0]) * 60.0 / (480.0 * ordered[idx - 1][1])
        starts.append(pos)
        cum_secs.append(acc)
        bpms.append(bpm)

    def to_secs(tick: float) -> float:
        lo, hi = 0, len(starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if starts[mid] <= tick:
                lo = mid
            else:
                hi = mid - 1
        return cum_secs[lo] + (tick - starts[lo]) * 60.0 / (480.0 * bpms[lo])

    return to_secs


def _acep_base_pitch_at_tick(
    notes: list[tuple[int, int, int]],
    to_secs: Any,
    pat_pos: int,
) -> Any:
    """Compute smooth ACE Studio base pitch (119 ms cosine transition) for relative pitchDelta data."""
    if not notes:
        return lambda _t: 60.0
    ordered = sorted(notes, key=lambda n: n[0])
    # Precompute note boundaries in seconds (matching ACE Studio / BasePitchCurve)
    sec_notes = [
        (to_secs(max(0, start + pat_pos)), to_secs(max(0, end + pat_pos)), float(key))
        for start, end, key in ordered
    ]
    midpoints = [0.5 * (sec_notes[i][1] + sec_notes[i + 1][0]) for i in range(len(sec_notes) - 1)]
    half_win = 0.060  # 60 ms half-width -> 120 ms cosine transition

    def base_at(local_tick: int) -> float:
        ts = to_secs(max(0, local_tick + pat_pos))
        # Binary search the owning note segment by midpoint boundaries
        lo, hi = 0, len(midpoints)
        while lo < hi:
            mid = (lo + hi) // 2
            if ts >= midpoints[mid]:
                lo = mid + 1
            else:
                hi = mid
        key = sec_notes[lo][2]
        # Smooth cosine crossfade near adjacent midpoint boundary
        if lo > 0:
            dist = ts - midpoints[lo - 1]
            if dist < half_win:
                prev_key = sec_notes[lo - 1][2]
                alpha = 0.5 * (1.0 + math.sin(math.pi * dist / (2.0 * half_win)))
                return prev_key + (key - prev_key) * alpha
        if lo < len(midpoints):
            dist = midpoints[lo] - ts
            if dist < half_win:
                next_key = sec_notes[lo + 1][2]
                alpha = 0.5 * (1.0 + math.sin(math.pi * dist / (2.0 * half_win)))
                return next_key + (key - next_key) * alpha
        return key

    return base_at


def _parse_acep_vuv_pairs(raw_points: Any) -> list[tuple[float, float]]:
    """Parse ACEP pointsVUV pairs (preserving 0.0 unvoiced flags alongside 1.0 voiced flags)."""
    if not isinstance(raw_points, list) or not raw_points:
        return []
    pairs: list[tuple[Any, Any]] = []
    if isinstance(raw_points[0], (list, tuple)):
        for item in raw_points:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                pairs.append((item[0], item[1]))
    elif len(raw_points) >= 2:
        for i in range(0, len(raw_points) - 1, 2):
            pairs.append((raw_points[i], raw_points[i + 1]))
    out: list[tuple[float, float]] = []
    for raw_t, raw_v in pairs:
        t = _coerce_acep_float(raw_t)
        v = _coerce_acep_float(raw_v)
        if t is not None and v is not None:
            out.append((t, v))
    out.sort(key=lambda item: item[0])
    return out


def _build_acep_vuv_mask(params: dict[str, Any]) -> list[tuple[int, int, list[float | None]]]:
    """Extract clip-local VUV segments where 0.0 marks unvoiced ticks."""
    vuv_segs: list[tuple[int, int, list[float | None]]] = []
    raw_vuv = params.get('vuv')
    if not isinstance(raw_vuv, list):
        return vuv_segs
    for row in raw_vuv:
        if not isinstance(row, dict):
            continue
        offset = _coerce_acep_float(row.get('offset'))
        values = row.get('values')
        if offset is None or not isinstance(values, list) or not values:
            continue
        start = int(round(offset))
        parsed = [_coerce_acep_float(x) for x in values]
        vuv_segs.append((start, start + len(parsed), parsed))
    return vuv_segs


def _is_unvoiced(local_tick: int, vuv_segs: list[tuple[int, int, list[float | None]]],
                 anchor_vuv: list[tuple[float, float]] | None = None) -> bool:
    for start, end, vals in vuv_segs:
        if start <= local_tick < end:
            v = vals[local_tick - start]
            if v is not None and v == 0.0:
                return True
    if anchor_vuv:
        # Step-hold lookup on pointsVUV pairs (tick, voiced_flag)
        index = bisect_right(anchor_vuv, local_tick, key=lambda pair: pair[0]) - 1
        if index >= 0 and anchor_vuv[index][1] == 0.0:
            return True
    return False


def _extract_acep_track_pitch(
    track: dict[str, Any],
    to_secs: Any,
    *,
    sample_step: int = 5,
) -> dict[str, Any] | None:
    """Extract an ACEP Sing track's full user pitch curves directly into UFData v1 format.

    Supports both ACE Studio 2.x (ACEP2) absolute ``type: 'anchor'`` curves
    (with MonotonicHermite interpolation and ``pointsVUV``) and ACE Studio 1.x/2.x
    relative ``type: 'data'`` curves (including numeric-string values, ``vuv``
    masking, and smooth ``BasePitchCurve`` addition), respecting clip cropping
    (``clipPos`` / ``clipDur``) and clip timeline placement (``pos``).
    """
    runs: list[list[tuple[int, float]]] = []
    patterns = track.get('patterns')
    if not isinstance(patterns, list):
        return None

    budget = 2_000_000
    for pat in patterns:
        if not isinstance(pat, dict) or pat.get('enabled') is False:
            continue
        pat_pos = int(round(_coerce_acep_float(pat.get('pos')) or 0.0))
        clip_pos = int(round(_coerce_acep_float(pat.get('clipPos')) or 0.0))
        clip_dur_val = _coerce_acep_float(pat.get('clipDur'))
        if clip_dur_val is None or clip_dur_val <= 0.0:
            clip_dur_val = _coerce_acep_float(pat.get('dur'))
        clip_end = (clip_pos + int(round(clip_dur_val))) if (clip_dur_val is not None and clip_dur_val > 0.0) else None

        params = pat.get('parameters')
        if not isinstance(params, dict):
            continue

        # Collect pitch segments from pitchDelta (plus fallback keys if present in newer ACEP2 revisions).
        # ACE Studio v24+ stores pitchDelta as a sparse curve (type: 'curve' / 'sparse' / 'anchor')
        # either as a list of segment dicts, a single segment dict, or a flat/nested points list.
        pitch_segments: list[dict[str, Any]] = []
        for key in ('pitchDelta', 'pitch', 'userPitch'):
            raw = params.get(key)
            if isinstance(raw, dict):
                pitch_segments.append(raw)
            elif isinstance(raw, list) and raw:
                if any(isinstance(seg, dict) for seg in raw):
                    pitch_segments.extend(seg for seg in raw if isinstance(seg, dict))
                else:
                    # Direct flat [t0, v0, ...] or nested [[t0, v0], ...] points array
                    pitch_segments.append({'type': 'curve', 'points': raw})
        if not pitch_segments:
            continue

        # Build clip-local note list for BasePitchCurve (needed for relative 'data' curves)
        clip_notes: list[tuple[int, int, int]] = []
        for note in pat.get('notes', []) if isinstance(pat.get('notes'), list) else ():
            if not isinstance(note, dict):
                continue
            npos = _coerce_acep_float(note.get('pos'))
            ndur = _coerce_acep_float(note.get('dur'))
            npitch = _coerce_acep_float(note.get('pitch'))
            if npos is None or ndur is None or ndur <= 0.0 or npitch is None:
                continue
            clip_notes.append((int(round(npos)), int(round(npos + ndur)), int(round(npitch))))

        vuv_segs = _build_acep_vuv_mask(params)
        base_at = _acep_base_pitch_at_tick(clip_notes, to_secs, pat_pos)

        for seg in pitch_segments:
            seg_type = str(seg.get('type') or '').lower()
            has_points = isinstance(seg.get('points'), list) and bool(seg.get('points'))
            has_ticks_values = (
                isinstance(seg.get('ticks'), list) and isinstance(seg.get('values'), list)
                and len(seg['ticks']) == len(seg['values']) and bool(seg['ticks'])
            )
            if seg_type in ('anchor', 'curve', 'sparse') or (has_points and seg_type != 'data') or has_ticks_values:
                if has_ticks_values and not has_points:
                    raw_pts = [[t, v] for t, v in zip(seg['ticks'], seg['values'])]
                else:
                    raw_pts = seg.get('points')
                anchor_runs = _parse_acep_anchor_runs(raw_pts)
                anchor_vuv = _parse_acep_vuv_pairs(seg.get('pointsVUV'))
                for arun in anchor_runs:
                    t_lo = math.floor(arun[0][0])
                    t_hi = math.ceil(arun[-1][0])
                    if clip_end is not None:
                        t_lo = max(t_lo, clip_pos)
                        t_hi = min(t_hi, clip_end - 1)
                    else:
                        t_lo = max(t_lo, clip_pos)
                    if t_hi < t_lo:
                        continue
                    # Include every local_step tick + exact anchor ticks + endpoints; adapt stride to stay within budget.
                    local_step = max(1, sample_step)
                    span = t_hi - t_lo
                    est = span // local_step + 1 + len(arun)
                    if est > max(budget, 1):
                        allowed_grid = max(2, max(budget, 64) - min(len(arun), max(budget // 2, 32)))
                        local_step = max(local_step, math.ceil(span / max(1, allowed_grid)))
                    budget = max(0, budget - (span // local_step + 1 + len(arun)))
                    grid_set = set(range(t_lo, t_hi + 1, local_step))
                    grid_set.add(t_lo)
                    grid_set.add(t_hi)
                    for ax, _ in arun:
                        ai = int(round(ax))
                        if t_lo <= ai <= t_hi:
                            grid_set.add(ai)
                    grid = sorted(grid_set)
                    evals = _monotonic_hermite_eval(arun, grid)
                    cur: list[tuple[int, float]] = []
                    for lt, val in zip(grid, evals):
                        val = round(val, 6)
                        gt = lt + pat_pos
                        if gt < 0 or _is_unvoiced(lt, vuv_segs, anchor_vuv) or not (0.0 < val <= 127.0):
                            if cur:
                                runs.append(cur)
                                cur = []
                            continue
                        cur.append((gt, round(val, 6)))
                    if cur:
                        runs.append(cur)
            elif seg_type in ('data', ''):
                offset_val = _coerce_acep_float(seg.get('offset'))
                raw_vals = seg.get('values')
                if offset_val is None or not isinstance(raw_vals, list) or not raw_vals:
                    continue
                seg_start = int(round(offset_val))
                seg_end = seg_start + len(raw_vals)
                vis_start = max(seg_start, clip_pos)
                vis_end = min(seg_end, clip_end) if clip_end is not None else seg_end
                if vis_end <= vis_start:
                    continue
                cur = []
                last_emitted = None
                for lt in range(vis_start, vis_end):
                    delta = _coerce_acep_float(raw_vals[lt - seg_start])
                    gt = lt + pat_pos
                    if delta is None or gt < 0 or _is_unvoiced(lt, vuv_segs):
                        if cur:
                            runs.append(cur)
                            cur = []
                            last_emitted = None
                        continue
                    # Keep segment starts, ends, and every sample_step ticks for compact fidelity
                    is_edge = (not cur) or (lt == vis_end - 1)
                    if not is_edge and last_emitted is not None and (lt - last_emitted) < sample_step:
                        # Also check if next tick is a break so we don't drop the last voiced sample
                        nxt = lt + 1
                        nxt_delta = _coerce_acep_float(raw_vals[nxt - seg_start]) if nxt < vis_end else None
                        if nxt_delta is not None and not _is_unvoiced(nxt, vuv_segs):
                            continue
                    abs_semi = round(base_at(lt) + delta, 6)
                    if not (0.0 < abs_semi <= 127.0):
                        if cur:
                            runs.append(cur)
                            cur = []
                            last_emitted = None
                        continue
                    cur.append((gt, round(abs_semi, 6)))
                    last_emitted = lt
                if cur:
                    runs.append(cur)

    return _emit_ufdata_absolute_runs(runs)


def build_ufdata_from_acep(
    acep_data: dict[str, Any],
    *,
    project_name: str,
    selected_vocal_indices: set[int] | list[int] | None = None,
    include_pitch: bool = True,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Build a complete spec-compliant UFData v1 document directly from decoded ACEP data."""
    proj = acep_data.get('project') if isinstance(acep_data, dict) else None
    if not isinstance(proj, dict):
        raise ValueError('ACEP 工程缺少可用的项目数据。')

    # Tempos (deduplicated by tickPosition so read-back strictly-increasing check always holds)
    tempos_by_tick: dict[int, float] = {}
    for row in proj.get('tempos', []) if isinstance(proj.get('tempos'), list) else ():
        if not isinstance(row, dict):
            continue
        pos = _coerce_acep_float(row.get('position'))
        bpm = _coerce_acep_float(row.get('bpm'))
        if pos is None or bpm is None or not (0.0 < bpm <= 1000.0):
            continue
        tempos_by_tick[max(0, int(round(pos)))] = float(bpm)
    tempo_pairs = sorted(tempos_by_tick.items())
    if not tempo_pairs or tempo_pairs[0][0] != 0:
        first_bpm = tempo_pairs[0][1] if tempo_pairs else 120.0
        tempo_pairs.insert(0, (0, first_bpm))
    tempos_out = [{'tickPosition': tick, 'bpm': bpm} for tick, bpm in tempo_pairs]
    to_secs = _acep_tempo_ticks_to_secs(tempo_pairs)

    # Time signatures (deduplicated by measurePosition)
    meters_by_bar: dict[int, tuple[int, int]] = {}
    for row in proj.get('timeSignatures', []) if isinstance(proj.get('timeSignatures'), list) else ():
        if not isinstance(row, dict):
            continue
        bar_pos = max(0, int(round(_coerce_acep_float(row.get('barPos')) or 0.0)))
        numer = int(round(_coerce_acep_float(row.get('numerator')) or 4.0))
        denom = int(round(_coerce_acep_float(row.get('denominator')) or 4.0))
        if numer > 0 and denom > 0:
            meters_by_bar[bar_pos] = (numer, denom)
    if not meters_by_bar:
        bpb = int(round(_coerce_acep_float(proj.get('beatsPerBar')) or 4.0))
        meters_by_bar[0] = (max(1, bpb), 4)
    elif 0 not in meters_by_bar:
        meters_by_bar[0] = (4, 4)
    meters_out = [
        {'measurePosition': bar_pos, 'numerator': numer, 'denominator': denom}
        for bar_pos, (numer, denom) in sorted(meters_by_bar.items())
    ]

    # Sing tracks
    raw_tracks = proj.get('tracks', [])
    if not isinstance(raw_tracks, list):
        raise ValueError('ACEP 工程缺少轨道列表。')
    sing_tracks = [tr for tr in raw_tracks if isinstance(tr, dict) and tr.get('type') == 'sing']
    selected_set = set(selected_vocal_indices) if selected_vocal_indices is not None else None

    uf_tracks: list[dict[str, Any]] = []
    tracks_with_pitch = 0
    total_notes = 0
    total_pitch_points = 0

    for vocal_idx, tr in enumerate(sing_tracks):
        if selected_set is not None and vocal_idx not in selected_set:
            continue
        notes_out: list[dict[str, Any]] = []
        for pat in tr.get('patterns', []) if isinstance(tr.get('patterns'), list) else ():
            if not isinstance(pat, dict) or pat.get('enabled') is False:
                continue
            pat_pos = int(round(_coerce_acep_float(pat.get('pos')) or 0.0))
            clip_pos = int(round(_coerce_acep_float(pat.get('clipPos')) or 0.0))
            clip_dur_val = _coerce_acep_float(pat.get('clipDur'))
            if clip_dur_val is None or clip_dur_val <= 0.0:
                clip_dur_val = _coerce_acep_float(pat.get('dur'))
            clip_end = (clip_pos + int(round(clip_dur_val))) if (clip_dur_val is not None and clip_dur_val > 0.0) else None
            for note in pat.get('notes', []) if isinstance(pat.get('notes'), list) else ():
                if not isinstance(note, dict):
                    continue
                npos = _coerce_acep_float(note.get('pos'))
                ndur = _coerce_acep_float(note.get('dur'))
                npitch = _coerce_acep_float(note.get('pitch'))
                if npos is None or ndur is None or ndur <= 0.0 or npitch is None:
                    continue
                a = max(int(round(npos)), clip_pos, -pat_pos)
                b = int(round(npos + ndur))
                if clip_end is not None:
                    b = min(b, clip_end)
                if a >= b:
                    continue
                tick_on = pat_pos + a
                tick_off = pat_pos + b
                key = max(0, min(127, int(round(npitch))))
                lyric = str(note.get('lyric') or '')
                entry: dict[str, Any] = {'key': key, 'tickOn': tick_on, 'tickOff': tick_off, 'lyric': lyric}
                phoneme = note.get('syllable') or note.get('pronunciation')
                if isinstance(phoneme, str) and phoneme.strip():
                    entry['phoneme'] = phoneme.strip()
                notes_out.append(entry)
        notes_out.sort(key=lambda item: (item['tickOn'], item['key'], item['tickOff']))
        total_notes += len(notes_out)

        pitch_obj = _extract_acep_track_pitch(tr, to_secs) if include_pitch else None
        if pitch_obj is not None:
            tracks_with_pitch += 1
            total_pitch_points += sum(1 for v in pitch_obj['values'] if v is not None)

        track_name = str(tr.get('name') or f'轨道 {vocal_idx + 1}')
        uf_tracks.append({
            'name': track_name,
            'notes': notes_out,
            'pitch': pitch_obj,
        })

    if not uf_tracks:
        raise ValueError('源工程中未找到选中的人声轨。')

    doc = {
        'formatVersion': 1,
        'project': {
            'name': project_name or 'converted',
            'tracks': uf_tracks,
            'timeSignatures': meters_out,
            'tempos': tempos_out,
            'measurePrefix': 0,
        },
    }
    stats = {
        'tracks_with_pitch': tracks_with_pitch,
        'total_notes': total_notes,
        'total_pitch_points': total_pitch_points,
    }
    return doc, stats
