"""Experimental lead-to-backing lyric alignment and interjection grouping.

Qt-free pure Python/NumPy helpers used only when the user explicitly opts into
filling unlyriced / placeholder backing notes from the task's verified lead
track. Preserves note geometry, pitch, existing lexical backing lyrics, and
atomic head+continuation groups.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re

ALGORITHM_VERSION = 'backing-lyric-align-v1'

_CONTINUATION_TOKENS = frozenset({'-', '~', '+~', '+*', '-~', 'ー', '—', '–'})
_BREATH_TOKENS = frozenset({'br', 'bre', 'ap', 'breath', 'inhale'})
_SILENCE_TOKENS = frozenset({'sil', 'sp', 'pau', 'ep', 'r', 'rest'})
_BLANK_PLACEHOLDERS = frozenset({'', 'a', 'la', 'ra'})

_INTERJECTIONS_BY_LANG = {
    'zh': frozenset({
        '啊', '呀', '啦', '哦', '喔', '嗯', '呜', '哒', '呐', '哇', '哈', '哎', '诶', '噢', '唉',
        'a', 'ya', 'la', 'o', 'wo', 'en', 'ng', 'wu', 'da', 'na', 'wa', 'ha', 'ai', 'ei',
    }),
    'yue': frozenset({
        '啊', '呀', '啦', '哦', '嗯', '呜', '哒', '喔', '哇', '哈',
        'aa', 'aa1', 'aa3', 'laa', 'laa1', 'laa3', 'o', 'ng', 'wu',
    }),
}

_CJK_RE = re.compile(r'[\u4e00-\u9fff]')
_LATIN_WORD_RE = re.compile(r"[a-zA-Z]+(?:'[a-zA-Z]+)?")


@dataclass(frozen=True)
class LyricGroup:
    head_index: int
    note_indices: tuple[int, ...]
    start: float
    end: float
    lyric: str
    kind: str


def _note_times(note) -> tuple[float, float, str]:
    if isinstance(note, dict):
        onset = float(note.get('onset', note.get('start', 0.0)))
        offset = float(note.get('offset', note.get('end', onset)))
        lyric = str(note.get('lyric') or '')
    else:
        onset = float(getattr(note, 'onset', getattr(note, 'start', 0.0)))
        offset = float(getattr(note, 'offset', getattr(note, 'end', onset)))
        lyric = str(getattr(note, 'lyric', '') or '')
    return onset, offset, lyric


def _set_note_lyric(note, lyric: str) -> None:
    if isinstance(note, dict):
        note['lyric'] = lyric
    else:
        note.lyric = lyric


def reference_token_set(reference_text: str, *, language: str = 'zh') -> frozenset[str]:
    """Extract normalized tokens from reference lyrics for interjection allow-listing."""
    text = str(reference_text or '').strip()
    if not text:
        return frozenset()
    tokens: set[str] = set()
    for ch in _CJK_RE.findall(text):
        tokens.add(ch)
    for word in _LATIN_WORD_RE.findall(text):
        tokens.add(word.lower())
    if language == 'zh' and tokens:
        try:
            from pypinyin import Style, lazy_pinyin
        except ImportError:
            return frozenset(tokens)
        for py in lazy_pinyin(text, style=Style.NORMAL, errors='ignore'):
            cleaned = py.strip().lower()
            if cleaned:
                tokens.add(cleaned)
    return frozenset(tokens)


def classify_interjection(lyric: str, *, language: str = 'zh', reference_tokens: frozenset[str] = frozenset()) -> bool:
    """Return True only when lyric is a language-specific filler absent from reference lyrics."""
    raw = str(lyric or '').strip()
    if not raw:
        return False
    lang = str(language or 'zh').lower()
    candidates = _INTERJECTIONS_BY_LANG.get(lang)
    if not candidates:
        return False
    low = raw.lower()
    if raw not in candidates and low not in candidates:
        return False
    if raw in reference_tokens or low in reference_tokens:
        return False
    return True


def classify_lyric_kind(lyric: str, *, language: str = 'zh', reference_tokens: frozenset[str] = frozenset()) -> str:
    raw = str(lyric or '').strip()
    low = raw.lower()
    if raw in _CONTINUATION_TOKENS or low in _CONTINUATION_TOKENS:
        return 'continuation'
    if low == '+' or (low.startswith('+') and low[1:].isdigit()):
        return 'english_syllable' if str(language or '').lower() == 'en' else 'continuation'
    if low in _BREATH_TOKENS:
        return 'breath'
    if low in _SILENCE_TOKENS:
        return 'silence'
    if raw == '' or (low == 'a' and str(language or '').lower() in ('zh', 'yue', 'en')):
        return 'blank'
    if classify_interjection(raw, language=language, reference_tokens=reference_tokens):
        return 'unmatched_interjection'
    return 'lexical'


def build_lyric_groups(notes, *, language: str = 'zh', reference_tokens: frozenset[str] = frozenset(),
                       max_continuation_gap: float = 0.15) -> list[LyricGroup]:
    """Group each head note with its immediately following continuation chain."""
    groups: list[LyricGroup] = []
    indexed = [(idx, *_note_times(note)) for idx, note in enumerate(notes)]
    indexed.sort(key=lambda row: (row[1], row[0]))
    cursor = 0
    total = len(indexed)
    while cursor < total:
        idx, start, end, lyric = indexed[cursor]
        kind = classify_lyric_kind(lyric, language=language, reference_tokens=reference_tokens)
        indices = [idx]
        group_end = end
        cursor += 1
        if kind in ('lexical', 'blank', 'unmatched_interjection'):
            while cursor < total:
                n_idx, n_start, n_end, n_lyric = indexed[cursor]
                n_kind = classify_lyric_kind(n_lyric, language=language, reference_tokens=reference_tokens)
                if n_kind != 'continuation' or n_start - group_end > max_continuation_gap:
                    break
                indices.append(n_idx)
                group_end = max(group_end, n_end)
                cursor += 1
        groups.append(LyricGroup(
            head_index=idx,
            note_indices=tuple(indices),
            start=start,
            end=group_end,
            lyric=lyric.strip(),
            kind=kind,
        ))
    return groups


def _count_one_to_one_matches(lead_starts: list[float], backing_starts: list[float],
                              shift: float, tol: float) -> tuple[int, int, float]:
    """Fast monotonic one-to-one support count + phrase count + mean residual."""
    i = 0
    j = 0
    matched = 0
    residuals = 0.0
    matched_times: list[float] = []
    n_lead = len(lead_starts)
    n_back = len(backing_starts)
    while i < n_lead and j < n_back:
        target = backing_starts[j] + shift
        diff = lead_starts[i] - target
        if abs(diff) <= tol:
            matched += 1
            residuals += abs(diff)
            matched_times.append(lead_starts[i])
            i += 1
            j += 1
        elif diff < -tol:
            i += 1
        else:
            j += 1
    phrases = 0
    prev_t = -math.inf
    for t in matched_times:
        if t - prev_t > 1.0:
            phrases += 1
        prev_t = t
    mean_res = (residuals / matched) if matched else tol
    return matched, phrases, mean_res


def estimate_backing_shift(
    lead_heads: list[LyricGroup],
    backing_heads: list[LyricGroup],
    *,
    max_shift: float = 1.5,
    bin_seconds: float = 0.02,
    support_tolerance: float = 0.12,
) -> tuple[float, dict]:
    """Estimate a global backing-to-lead shift with multi-peak beat-ambiguity guards.

    Direction: aligned_backing_onset = backing_onset + shift_seconds.
    Returns (shift_seconds, audit_dict). Falls back to 0.0 on ambiguous peaks.
    """
    lead_starts = sorted(g.start for g in lead_heads)
    backing_starts = sorted(g.start for g in backing_heads)
    audit = {
        'shift_seconds': 0.0,
        'status': 'zero',
        'zero_matches': 0,
        'best_candidate': 0.0,
        'best_matches': 0,
        'second_matches': 0,
    }
    if len(lead_starts) < 3 or len(backing_starts) < 3:
        return 0.0, audit

    zero_matches, zero_phrases, zero_res = _count_one_to_one_matches(
        lead_starts, backing_starts, 0.0, support_tolerance
    )
    audit['zero_matches'] = zero_matches

    # Sliding-window pairwise differences within [-max_shift, max_shift].
    bins: dict[int, int] = {}
    lo = 0
    n_lead = len(lead_starts)
    for b_t in backing_starts:
        while lo < n_lead and lead_starts[lo] < b_t - max_shift:
            lo += 1
        hi = lo
        while hi < n_lead and lead_starts[hi] <= b_t + max_shift:
            diff = lead_starts[hi] - b_t
            bucket = int(round(diff / bin_seconds))
            bins[bucket] = bins.get(bucket, 0) + 1
            hi += 1
    if not bins:
        return 0.0, audit

    # Smooth adjacent bins and collect top non-adjacent candidate peaks.
    smoothed = sorted(
        (
            (bins.get(k - 1, 0) + bins.get(k, 0) + bins.get(k + 1, 0), k * bin_seconds)
            for k in bins
        ),
        key=lambda row: (-row[0], abs(row[1])),
    )
    candidates: list[float] = [0.0]
    for _, cand in smoothed:
        if all(abs(cand - prev) > 0.14 for prev in candidates):
            candidates.append(round(cand, 4))
        if len(candidates) >= 12:
            break

    scored = []
    for cand in candidates:
        m, phrases, mean_res = _count_one_to_one_matches(lead_starts, backing_starts, cand, support_tolerance)
        scored.append((m, -mean_res, -abs(cand), cand, phrases))
    scored.sort(reverse=True)

    best_m, _, _, best_shift, best_phrases = scored[0]
    second_m = 0
    for m, _, _, cand, _ in scored[1:]:
        if abs(cand - best_shift) > 0.15:
            second_m = m
            break
    audit.update({
        'best_candidate': best_shift,
        'best_matches': best_m,
        'second_matches': second_m,
    })

    if abs(best_shift) <= 0.04:
        return 0.0, audit

    # Require strong superiority over zero shift and over the runner-up peak.
    enough_gain = best_m >= 8 and best_phrases >= 2 and (best_m - zero_matches) >= max(3, int(math.ceil(zero_matches * 0.20)))
    clear_winner = (best_m - second_m) >= max(2, int(math.ceil(second_m * 0.15)))
    if enough_gain and clear_winner:
        audit['shift_seconds'] = best_shift
        audit['status'] = 'applied'
        return best_shift, audit
    if enough_gain and not clear_winner:
        audit['status'] = 'ambiguous_shift'
        return 0.0, audit
    return 0.0, audit


def align_backing_heads(
    lead_heads: list[LyricGroup],
    backing_heads: list[LyricGroup],
    *,
    shift_seconds: float = 0.0,
    max_error: float = 0.35,
    skip_lead_cost: float = 0.05,
    skip_backing_cost: float = 1.50,
) -> list[tuple[LyricGroup, LyricGroup, float]]:
    """Order-preserving one-to-one DP alignment of backing heads onto lead heads."""
    n = len(lead_heads)
    m = len(backing_heads)
    if n == 0 or m == 0:
        return []

    inf = 1e18
    # dp[j] holds best cost for current row i; store backtrack pointers sparsely.
    dp = [j * skip_backing_cost for j in range(m + 1)]
    back: list[dict[int, int]] = [{} for _ in range(n + 1)]
    for j in range(1, m + 1):
        back[0][j] = 2  # skip backing

    for i in range(1, n + 1):
        lead_t = lead_heads[i - 1].start
        prev_dp = dp
        curr_dp = [inf] * (m + 1)
        curr_dp[0] = i * skip_lead_cost
        row_back: dict[int, int] = {0: 1}
        for j in range(1, m + 1):
            # Option 1: skip lead[i-1]
            best = prev_dp[j] + skip_lead_cost
            choice = 1
            # Option 2: skip backing[j-1]
            cand_skip_b = curr_dp[j - 1] + skip_backing_cost
            if cand_skip_b < best:
                best = cand_skip_b
                choice = 2
            # Option 3: pair lead[i-1] with backing[j-1] if within max_error
            residual = abs(lead_t - (backing_heads[j - 1].start + shift_seconds))
            if residual <= max_error:
                pair_cost = 0.02 + (residual / max(max_error, 1e-6))
                cand_pair = prev_dp[j - 1] + pair_cost
                if cand_pair < best:
                    best = cand_pair
                    choice = 3
            curr_dp[j] = best
            row_back[j] = choice
        dp = curr_dp
        back[i] = row_back

    pairs: list[tuple[LyricGroup, LyricGroup, float]] = []
    i, j = n, m
    while i > 0 and j > 0:
        choice = back[i].get(j, 1)
        if choice == 3:
            lead_g = lead_heads[i - 1]
            back_g = backing_heads[j - 1]
            residual = abs(lead_g.start - (back_g.start + shift_seconds))
            pairs.append((lead_g, back_g, residual))
            i -= 1
            j -= 1
        elif choice == 1:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def fill_backing_lyrics_from_lead(
    backing_notes,
    lead_notes,
    *,
    language: str = 'zh',
    lead_reference: str = '',
    max_error: float = 0.35,
):
    """Fill blank / unmatched-interjection backing heads from verified lead lyrics.

    Never deletes notes, never alters onset/offset/pitch, never overwrites
    existing lexical backing lyrics, and keeps continuation chains intact.
    """
    ref_tokens = reference_token_set(lead_reference, language=language)
    lead_groups = build_lyric_groups(lead_notes, language=language, reference_tokens=ref_tokens)
    lead_heads = [g for g in lead_groups if g.kind == 'lexical' and g.lyric]
    backing_groups = build_lyric_groups(backing_notes, language=language, reference_tokens=ref_tokens)
    backing_heads = [g for g in backing_groups if g.kind in ('lexical', 'blank', 'unmatched_interjection')]

    report = {
        'algorithm_version': ALGORITHM_VERSION,
        'enabled': True,
        'language': language,
        'shift_seconds': 0.0,
        'shift_status': 'zero',
        'lead_heads': len(lead_heads),
        'backing_heads': len(backing_heads),
        'candidate_targets': sum(1 for g in backing_heads if g.kind in ('blank', 'unmatched_interjection')),
        'filled_count': 0,
        'skipped_lexical': 0,
        'unmatched_blanks': 0,
        'unmatched_interjections': 0,
        'filled_entries': [],
    }
    if not lead_heads or not backing_heads or report['candidate_targets'] == 0:
        report['unmatched_blanks'] = sum(1 for g in backing_heads if g.kind == 'blank')
        report['unmatched_interjections'] = sum(1 for g in backing_heads if g.kind == 'unmatched_interjection')
        return list(backing_notes), report

    shift, shift_audit = estimate_backing_shift(lead_heads, backing_heads)
    report['shift_seconds'] = round(shift, 4)
    report['shift_status'] = shift_audit['status']
    report['shift_audit'] = shift_audit

    pairs = align_backing_heads(lead_heads, backing_heads, shift_seconds=shift, max_error=max_error)
    matched_backing_heads: set[int] = set()
    updated = list(backing_notes)
    filled_entries: list[dict] = []
    skipped_lexical = 0

    for lead_g, back_g, residual in pairs:
        matched_backing_heads.add(back_g.head_index)
        if back_g.kind == 'lexical':
            skipped_lexical += 1
            continue
        if back_g.kind in ('blank', 'unmatched_interjection'):
            old_lyric = back_g.lyric
            _set_note_lyric(updated[back_g.head_index], lead_g.lyric)
            filled_entries.append({
                'onset': round(back_g.start, 4),
                'lead_onset': round(lead_g.start, 4),
                'residual': round(residual, 4),
                'old_lyric': old_lyric,
                'new_lyric': lead_g.lyric,
                'kind': back_g.kind,
                'group_size': len(back_g.note_indices),
            })

    report['filled_count'] = len(filled_entries)
    report['skipped_lexical'] = skipped_lexical
    report['unmatched_blanks'] = sum(
        1 for g in backing_heads if g.kind == 'blank' and g.head_index not in matched_backing_heads
    )
    report['unmatched_interjections'] = sum(
        1 for g in backing_heads if g.kind == 'unmatched_interjection' and g.head_index not in matched_backing_heads
    )
    report['filled_entries'] = filled_entries[:128]
    return updated, report
