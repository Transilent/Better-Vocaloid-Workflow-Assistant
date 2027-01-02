"""Banded Needleman-Wunsch lyric diff and safe cross-script (Hanzi <-> Pinyin) comparison.

Design inspired by community contributor @茉茶旷世奇才 (banded DP lyric comparison and
in-place lyric replacement workflow), adapted cleanly as a Qt-free VWA core module shared
between the desktop tuning dialog and the Song-Level MCP layer.
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path
import re
from typing import Any

from vwa.app.common import ROOT, bundled_export_module

_LOG = logging.getLogger(__name__)

_LRC_TAG_RE = re.compile(r'\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]')
_CJK_CHAR_RE = re.compile(r'[\u4e00-\u9fff]')
_LATIN_WORD_RE = re.compile(r'[A-Za-z]+')
_PUNCT_CHARS = frozenset(" \t\r\n,，.。!！?？、;；:：'\"“”‘’「」『』()（）[]【】<>《》/\\|_=*&#@~～-—…·•")
_FILLER_LYRICS = frozenset({
    '', '-', '+', '+~', '+*', '~', '～', '—', '–', '…', '.', 'br', 'bre', 'sil', 'sp', 'ap', 'pau', 'ep', '・',
})

STATUS_LABELS = {
    'matched': '一致',
    'wrong': '错字',
    'missing': '丢字(无音符)',
    'extra': '多字(谱内多余)',
}


def strip_lrc_timestamps(text: str) -> str:
    return _LRC_TAG_RE.sub(' ', str(text or ''))


def normalize_lyric_token(value: str) -> str:
    text = str(value or '').strip().lower()
    text = re.sub(r'[0-9]+$', '', text)
    text = text.replace('ü', 'v').replace('u:', 'v')
    return text.strip("'\"’‘ ")


def is_filler_lyric(value: str) -> bool:
    raw = str(value or '').strip()
    return raw in _FILLER_LYRICS or normalize_lyric_token(raw) in _FILLER_LYRICS


def tokenize_reference_lyrics(text: str) -> list[str]:
    """Split reference text into single CJK/kana characters or Latin words, stripping LRC tags."""
    cleaned = strip_lrc_timestamps(text)
    raw_tokens: list[str] = []
    for ch in cleaned:
        if ch in _PUNCT_CHARS or ch.isdigit() or ch.isspace():
            if raw_tokens and raw_tokens[-1] != '\x00':
                raw_tokens.append('\x00')
            continue
        raw_tokens.append(ch)
    merged: list[str] = []
    for tok in raw_tokens:
        if tok == '\x00':
            if merged and merged[-1] != '\x00':
                merged.append('\x00')
            continue
        if _LATIN_WORD_RE.fullmatch(tok) and merged and _LATIN_WORD_RE.fullmatch(merged[-1]):
            merged[-1] += tok
        else:
            merged.append(tok)
    return [tok for tok in merged if tok and tok != '\x00']


def hanzi_tokens_to_pinyin(tokens: list[str]) -> list[str] | None:
    """Convert single CJK characters to toneless lowercase pinyin (ü -> v) via bundled pypinyin."""
    try:
        pypinyin = bundled_export_module(ROOT, 'pypinyin')
    except Exception as exc:
        _LOG.debug('Bundled pypinyin unavailable for pinyin diff: %s', exc)
        return None
    out: list[str] = []
    for tok in tokens:
        if len(tok) == 1 and _CJK_CHAR_RE.fullmatch(tok):
            rows = pypinyin.pinyin(tok, style=pypinyin.Style.NORMAL, heteronym=False, errors='default')
            syl = rows[0][0] if rows and rows[0] else tok
            out.append(normalize_lyric_token(syl))
        else:
            out.append(normalize_lyric_token(tok))
    return out


def _should_use_pinyin_compare(ref_tokens: list[str], score_tokens: list[str]) -> bool:
    if not ref_tokens or not score_tokens:
        return False
    cjk = sum(1 for tok in ref_tokens if len(tok) == 1 and _CJK_CHAR_RE.fullmatch(tok))
    latin = sum(1 for tok in score_tokens if _LATIN_WORD_RE.fullmatch(tok))
    return cjk > 0 and cjk >= len(ref_tokens) * 0.5 and latin >= len(score_tokens) * 0.5


def _pair_score(a: str, b: str) -> float:
    if a == b:
        return 2.0
    # Slight preference for phonetically similar substitutions (e.g. ji vs jie, lin vs ling)
    # and slightly lower penalty than gap (-1.1) so ties stay aligned in place.
    if a and b and (a[0] == b[0] or a in b or b in a):
        return -0.5
    return -1.0


def banded_nw_align(ref: list[str], got: list[str]) -> list[tuple[str, int | None, int | None]]:
    """Adaptive banded Needleman-Wunsch alignment for order-preserving lyric sequences.

    Prevents whole-verse drift on repeated choruses/syllables compared to generic difflib.
    """
    n, m = len(ref), len(got)
    if n == 0:
        return [('insert', None, j) for j in range(m)]
    if m == 0:
        return [('delete', i, None) for i in range(n)]

    band = max(16, abs(n - m) * 2 + 8)
    while True:
        dp: dict[tuple[int, int], tuple[float, tuple[str, int, int] | None]] = {(0, 0): (0.0, None)}
        for i in range(n + 1):
            lo, hi = max(0, i - band), min(m, i + band)
            for j in range(lo, hi + 1):
                cur = dp.get((i, j))
                if cur is None:
                    continue
                score = cur[0]
                if i < n and j < m:
                    cand = score + _pair_score(ref[i], got[j])
                    key = (i + 1, j + 1)
                    if dp.get(key, (-1e9, None))[0] < cand:
                        dp[key] = (cand, ('m', i, j))
                if i < n and abs((i + 1) - j) <= band:
                    key, cand = (i + 1, j), score - 1.1
                    if dp.get(key, (-1e9, None))[0] < cand:
                        dp[key] = (cand, ('d', i, j))
                if j < m and abs(i - (j + 1)) <= band:
                    key, cand = (i, j + 1), score - 1.1
                    if dp.get(key, (-1e9, None))[0] < cand:
                        dp[key] = (cand, ('x', i, j))
        if (n, m) in dp or band >= n + m:
            break
        band = min(n + m, band * 2)

    if (n, m) not in dp:
        return [('delete', i, None) for i in range(n)] + [('insert', None, j) for j in range(m)]

    path: list[tuple[str, int | None, int | None]] = []
    i, j = n, m
    while (i, j) != (0, 0):
        step = dp[(i, j)][1]
        assert step is not None
        tag, pi, pj = step
        if tag == 'm':
            path.append(('equal' if ref[pi] == got[pj] else 'replace', pi, pj))
        elif tag == 'd':
            path.append(('delete', pi, None))
        else:
            path.append(('insert', None, pj))
        i, j = pi, pj
    path.reverse()
    return path


def compare_score_lyrics(notes: list[dict[str, Any]], reference_text: str, *,
                         compare_mode: str = 'auto', write_mode: str = 'reference') -> dict[str, Any]:
    """Compare score note lyrics against reference lyrics using banded DP.

    Never blindly shifts lyrics across missing notes: only `wrong` (substitution) rows
    receive an automatic replacement proposal in `suggested_edits`.
    """
    scored: list[tuple[dict[str, Any], str]] = []
    for note in notes:
        raw_lyric = str(note.get('lyric') or '')
        if is_filler_lyric(raw_lyric):
            continue
        scored.append((note, normalize_lyric_token(raw_lyric)))

    got = [norm for _, norm in scored]
    ref_raw = tokenize_reference_lyrics(reference_text)
    converted = False
    ref_cmp = [normalize_lyric_token(tok) for tok in ref_raw]

    want_pinyin = compare_mode in ('pinyin', 'zh-pinyin') or (
        compare_mode == 'auto' and _should_use_pinyin_compare(ref_raw, got)
    )
    pinyin_tokens = hanzi_tokens_to_pinyin(ref_raw) if (want_pinyin or write_mode in ('pinyin', 'zh-pinyin')) else None
    if want_pinyin and pinyin_tokens is not None:
        ref_cmp = pinyin_tokens
        converted = True

    use_pinyin_output = write_mode in ('pinyin', 'zh-pinyin') and pinyin_tokens is not None
    rows: list[dict[str, Any]] = []
    suggested_edits: dict[str, str] = {}
    matched = wrong = missing = extra = 0

    for tag, i, j in banded_nw_align(ref_cmp, got):
        if tag in ('equal', 'replace'):
            assert i is not None and j is not None
            note, _ = scored[j]
            before = str(note.get('lyric') or '')
            ref_tok = ref_raw[i]
            proposed = pinyin_tokens[i] if use_pinyin_output else ref_tok
            status = 'matched' if tag == 'equal' else 'wrong'
            changed = (status == 'wrong') and (before.strip() != proposed.strip())
            note_id = str(note.get('id') or '')
            if changed and note_id:
                suggested_edits[note_id] = proposed
            rows.append({
                'no': len(rows) + 1,
                'id': note_id,
                'start': round(float(note.get('start', note.get('onset', 0.0))), 3),
                'before': before,
                'reference': ref_tok,
                'after': proposed if changed else before,
                'status': status,
                'statusLabel': STATUS_LABELS[status],
                'changed': changed,
                'preserved': status != 'wrong',
                'blocked': False,
                'reason': '' if status == 'matched' else '与参考歌词不一致',
                'overlap': False,
                'readings': [],
            })
            if status == 'matched':
                matched += 1
            else:
                wrong += 1
        elif tag == 'delete':
            assert i is not None
            prev_start = next((r['start'] for r in reversed(rows) if r['id']), 0.0)
            rows.append({
                'no': len(rows) + 1,
                'id': '',
                'start': prev_start,
                'before': '',
                'reference': ref_raw[i],
                'after': '',
                'status': 'missing',
                'statusLabel': STATUS_LABELS['missing'],
                'changed': False,
                'preserved': True,
                'blocked': False,
                'reason': '参考歌词在此处缺少对应音符，建议跳转补音符',
                'overlap': False,
                'readings': [],
            })
            missing += 1
        else:
            assert j is not None
            note, _ = scored[j]
            before = str(note.get('lyric') or '')
            rows.append({
                'no': len(rows) + 1,
                'id': str(note.get('id') or ''),
                'start': round(float(note.get('start', note.get('onset', 0.0))), 3),
                'before': before,
                'reference': '',
                'after': before,
                'status': 'extra',
                'statusLabel': STATUS_LABELS['extra'],
                'changed': False,
                'preserved': True,
                'blocked': False,
                'reason': '谱内多出歌词音节，可检查是否应改为延音 -',
                'overlap': False,
                'readings': [],
            })
            extra += 1

    match_rate = round(matched / len(ref_raw), 4) if ref_raw else 0.0
    stats = {
        'note_lyrics': len(got),
        'reference_chars': len(ref_raw),
        'matched': matched,
        'wrong': wrong,
        'missing': missing,
        'extra': extra,
        'match_rate': match_rate,
        'converted': converted,
        'mode': 'pinyin' if converted else 'direct',
    }
    return {
        'rows': rows,
        'stats': stats,
        'suggested_edits': suggested_edits,
        'ref_tokens': ref_raw,
    }


def export_lyric_diff_csv(rows: list[dict[str, Any]], path: str | Path) -> Path:
    """Export lyric comparison or in-place replacement preview rows to UTF-8 BOM CSV."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(['序号', '起始秒', '原歌词', '参考/新歌词', '拟写入', '状态', '说明'])
        for idx, row in enumerate(rows, 1):
            writer.writerow([
                row.get('no', idx),
                row.get('start', ''),
                row.get('before', ''),
                row.get('reference', row.get('after', '')),
                row.get('after', ''),
                row.get('statusLabel', row.get('status', '')),
                row.get('reason', ''),
            ])
    return target
