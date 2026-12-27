"""White-box vocal orchestration actions for song_ops (MCP & offline agents).

Absorbs Phase A (authoritative phrases, score vocal injection), Phase B2-R/B3
(pinyin-preserving Hanzi attachment, multi-phrase style arrangement & batch
distillation), and Phase C1 (reference-vs-rendered vocal Render QA diff) behind
optimistic concurrency, idempotency, and checkpoint/undo guarantees.
"""
from __future__ import annotations

from dataclasses import asdict, replace
from collections import Counter
import json
import os
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from vwa.analysis.diatonic import estimated_key as _estimated_key
from vwa.analysis.phrase_segmenter import format_note_lyrics, segment_vocal_phrases
from vwa.app.vwa_io import atomic_json, publish_without_overwrite
from vwa.app.vwa_paths import DATA_ROOT
from vwa.formats import project_io
from vwa.formats.host_capabilities import inspect_project_capabilities, negotiate_expression
from vwa.preparation import lyrics_sources
from vwa.state.host_finalizer import finalize_host_project  # noqa: F401
from vwa.state.project_state import (
    load_confirmed_phrases,
    read_project,
    resolve_paths,
)
from vwa.state.song_commands import commit_song_mutation, prepare_mutation
from vwa.state.song_ops_service import (
    _assets, _curve_stats, _destination, _note_targets, _request, _source, _track_curves,
)
from vwa.tuning import style_catalog
from vwa.tuning.tone_rescue import score_notes_for_track as _score_notes_for_track
from vwa.tuning.preset_documents import freeze_recipe
from vwa.tuning.style_patch import recipe_has_pitch
from vwa.tuning.style_presets import region_settings

_LATIN_SYLLABLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9']*['-]?$")


def _voice_for_track(score, track_index: int) -> str:
    name = str(score.tracks[track_index].name or '').casefold()
    if any(k in name for k in ('backing', 'harmony', '和声', 'コーラス')):
        return 'backing'
    return 'lead'


def _is_pinyin_dominant(notes: list[dict[str, Any]]) -> bool:
    singable = [str(n.get('lyric', '') or '').strip() for n in notes]
    singable = [s for s in singable if s and s not in ('-', '+', '+~', '+*', 'br', 'R')]
    if len(singable) < 4:
        return False
    latin = sum(1 for s in singable if _LATIN_SYLLABLE_RE.match(s))
    return latin / len(singable) >= 0.5


def _load_review_issues(job: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for rel in ('exports/report.json', 'midi/report.json'):
        report_path = Path(job) / rel
        if not report_path.is_file():
            continue
        try:
            data = json.loads(report_path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        raw = data.get('review_items')
        if not isinstance(raw, list):
            continue
        for row in raw:
            if isinstance(row, dict):
                key = (row.get('id'), row.get('start'), row.get('reason'))
                if key not in seen:
                    seen.add(key)
                    items.append(row)
    return items


def _audit_notes(notes, targets, scale, anomalies, operations, reference):
    from vwa.tuning.lyric_alignment_diff import compare_score_lyrics

    previous = active = chain = None
    lyrics = []
    for n in sorted(notes, key=lambda row: row.start_sec):
        target = targets.get(n.id)
        nid = target.note_id if target else None
        duration = round((n.end_sec - n.start_sec) * 1000, 6)
        lyric = (n.lyric or '').strip()
        if reference:
            lyrics.append(dict(id=nid, lyric=lyric, start=n.start_sec, end=n.end_sec, pitch=n.pitch))
        if scale and n.pitch % 12 not in scale:
            nearest = min((p for p in range(128) if p % 12 in scale), key=lambda p: abs(p - n.pitch))
            anomalies['out_of_key'].append(dict(note_id=nid, pitch=n.pitch, nearest_in_key_pitch=nearest))
        if duration < 70:
            anomalies['micro_notes'].append(dict(note_id=nid, duration_ms=round(duration, 2)))
            if nid and duration < 40 and not lyric:
                operations.append(dict(op='delete', note_id=nid))
        if active and active.end_sec > n.start_sec + 1e-9:
            owner = targets.get(active.id)
            anomalies['overlaps'].append(dict(note_id=nid, prev_note_id=owner.note_id if owner else None))
        if not active or active.end_sec < n.end_sec:
            active = n
        prev = targets.get(previous.id) if previous else None
        pair = dict(note_id=nid, prev_note_id=prev.note_id if prev else None)
        if previous and abs(n.pitch - previous.pitch) > 9:
            anomalies['large_leaps'].append(dict(pair, semitones=n.pitch - previous.pitch))
        if lyric == '-':
            same = bool(previous and previous.pitch == n.pitch)
            anomalies['hold_dash_notes'].append(dict(pair, same_pitch_as_prev=same))
            if (same and target and prev and target.placement_id == prev.placement_id
                    and prev.end == target.start and (previous.lyric or '').strip()):
                if chain and chain[-1] == prev.note_id:
                    chain.append(nid)
                else:
                    chain = [prev.note_id, nid]
                    operations.append(dict(op='merge', note_ids=chain))
        previous = n
    if reference and lyrics:
        edits = compare_score_lyrics(lyrics, reference)['suggested_edits']
        operations.extend(dict(op='update', note_id=k, patch={'lyric': v}) for k, v in edits.items())


def _tone_language(job, doc, language, _asset):
    from vwa.preparation.preparation_languages import load_preparation_request

    if language == 'auto':
        hint = str(doc.get('language') or '').strip().lower()
        if not hint and _asset(Path(job) / 'request.json').is_file():
            hint = str(load_preparation_request(job).get('language') or '').strip().lower()
        return hint or language
    return language


def _tone_context(job, score, i, notes, reference, confirmed):
    ref = None
    if not reference and any(_LATIN_SYLLABLE_RE.fullmatch(n['lyric']) for n in notes):
        ref = lyrics_sources.load_reference_lyrics(job, voice=_voice_for_track(score, i))
        reference = ref.display_text if ref else None
    phrases = segment_vocal_phrases(notes, track_id=str(i), confirmed_phrases=confirmed,
                                     raw_text=reference or '', cues=ref.cues if ref else None)
    groups = [tuple(n['id'] for n in notes if p.start <= n['start'] < p.end)
              if p in confirmed else p.note_ids for p in phrases]
    return reference, groups


def audit_tone_alignment(job, *, source=None, track_index=None, language='auto', reference_text=None,
                         include_rescued=False, min_severity='medium', _asset=Path):
    """Read native contours and attached lyrics without creating a mutation."""
    from vwa.analysis.tone_alignment import analyze_tone_alignment
    from vwa.tuning.harmony_native import HOSTS
    from vwa.tuning.tuning_native_pitch import snapshot_tone_sampler

    doc = resolve_paths(job, read_project(job))
    snap = _source(job, doc, source, _asset)
    score = snap.score
    if track_index is not None and not 0 <= track_index < len(score.tracks):
        raise ValueError('Invalid track_index.')
    if min_severity not in ('medium', 'high', 'info'):
        raise ValueError('Invalid min_severity.')
    hint = _tone_language(job, doc, language, _asset)
    if language == 'auto' and hint not in ('zh', 'yue', 'auto'):
        return dict(source=str(snap.path), format=snap.format, language=hint,
                    status='unsupported_language', tracks=[], issues=[],
                    issue_count=0, rescued_count=0, resolved_count=0, truncated=False)
    language = hint
    indices = range(len(score.tracks)) if track_index is None else [track_index]
    confirmed = load_confirmed_phrases(job)
    lead = max(indices, key=lambda i: len(score.tracks[i].notes), default=None)
    tracks, issues = [], []
    for i in indices:
        notes = _score_notes_for_track(score, i)
        reference, groups = _tone_context(job, score, i, notes, reference_text if i == lead else None, confirmed)
        sampler = snapshot_tone_sampler(snap, i) if snap.format in HOSTS else None
        result = analyze_tone_alignment(notes, phrases=groups, reference_text=reference, language=language,
                                        include_rescued=include_rescued, pitch_sampler=sampler)
        findings = result.pop('issues')
        issues.extend(dict(row, track_index=i) for row in findings
                      if min_severity != 'high' or row['severity'] == 'high')
        tracks.append(dict(result, track_index=i))
    report = dict(source=str(snap.path), format=snap.format, tracks=tracks, issues=issues[:30],
                  issue_count=len(issues), rescued_count=sum(t['rescued_count'] for t in tracks),
                  truncated=len(issues) > 30)
    if lead is not None:
        report.update(next(t for t in tracks if t['track_index'] == lead))
        report['rescued_count'] = sum(t['rescued_count'] for t in tracks)
    del tracks[30:]
    while len(json.dumps(report).encode()) >= 8000 and (issues := report['issues'] or tracks):
        issues.pop()
        report['truncated'] = True
    return report


def audit_score(job, *, source=None, track_index=None, reference_text=None, _asset=Path):
    """Inspect native note identities without mutating the score or its journal."""
    doc = resolve_paths(job, read_project(job))
    snap = _source(job, doc, source, _asset)
    score = snap.score
    if track_index is not None and not 0 <= track_index < len(score.tracks):
        raise ValueError('Invalid track_index.')
    indices = range(len(score.tracks)) if track_index is None else [track_index]
    lead = max(range(len(score.tracks)), key=lambda i: len(score.tracks[i].notes), default=None)
    key = _estimated_key(n for i in indices for n in score.tracks[i].notes)
    ir = score.to_editable_score()
    anomalies = {name: [] for name in ('out_of_key', 'hold_dash_notes', 'micro_notes', 'overlaps', 'large_leaps')}
    tracks, density, operations = [], [], []
    for i in indices:
        track = score.tracks[i]
        pitches = [n.pitch for n in track.notes]
        sparse = len(pitches) <= max(2, len(score.tracks[lead].notes) * .05)
        tracks.append(dict(track_index=i, name=track.name, role=track.role, note_count=len(pitches),
                           pitch_range=[min(pitches), max(pitches)] if pitches else [],
                           suspected_bleed_track=i != lead and sparse))
        placements = ir.tracks[i].placements
        _audit_notes(track.notes, _note_targets(score, i, placements), key['scale_pcs'], anomalies, operations,
                     reference_text if track_index is not None or i == lead else None)
        for row in _curve_stats(score, i, placements, len(pitches)):
            density.append(dict(track_index=i, parameter=row['parameter'], points=row['point_count'],
                                pts_per_note=row['pts_per_note'], median_dt_ms=row['median_dt_ms'],
                                dense_warning=row['pts_per_note'] > 16))
    issues = _load_review_issues(job)
    counts = Counter(str(item.get('kind') or item.get('code') or 'other') for item in issues)
    report = dict(source=str(snap.path), format=snap.format, bpm=score.geometry[1].clock.bpms[0],
                  total_tracks=len(score.tracks), song_revision=doc.get('song_revision', 0), estimated_key=key,
                  tracks=tracks, anomalies=anomalies, curve_density=density,
                  review_summary=dict(total=len(issues), by_kind=dict(counts.most_common(10))),
                  anomaly_counts={k: len(v) for k, v in anomalies.items()}, ready_operations=operations)
    # Preserve totals and whole executable operations while bounding examples by encoded size.
    examples = [*anomalies.values(), operations]
    for rows in examples:
        if len(rows) > 30:
            del rows[30:]
            report['truncated'] = True
    while len(json.dumps(report).encode()) >= 8000:
        candidates = [rows for rows in examples if len(rows) > 1] or [*examples, density, tracks]
        rows = max(candidates, key=lambda r: len(json.dumps(r)))
        if not rows:
            break
        rows.pop()
        report['truncated'] = True
    return report


def _build_phrases(job: Path, snap, track_index: int, *, attachment=None,
                   voice=None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    score = snap.score
    if not 0 <= track_index < len(score.tracks):
        raise ValueError('轨道索引无效。')
    notes = _score_notes_for_track(score, track_index)
    by_id = {n['id']: n for n in notes}
    voice = voice or _voice_for_track(score, track_index)
    confirmed = () if attachment else load_confirmed_phrases(job)
    ref = attachment or lyrics_sources.load_reference_lyrics(job, voice=voice)
    if ref is None and voice != 'lead':
        ref = lyrics_sources.load_reference_lyrics(job, voice='lead')
    clock = score.geometry[1].clock
    bpm = float(clock.bpms[0]) if getattr(clock, 'bpms', None) else 120.0
    groups = segment_vocal_phrases(
        notes,
        track_id=str(track_index),
        confirmed_phrases=confirmed,
        cues=ref.cues if ref else None,
        raw_text=ref.display_text if ref else '',
        bpm=bpm,
    )
    items = [
        replace(p, note_ids=tuple(n['id'] for n in notes if p.start <= n['start'] < p.end))
        if p in confirmed else p
        for p in groups
    ]
    review_items = _load_review_issues(job)
    pinyin_dom = _is_pinyin_dominant(notes)
    rows: list[dict[str, Any]] = []
    for idx, p in enumerate(items):
        p_notes = [by_id[k] for k in p.note_ids if k in by_id]
        score_text = format_note_lyrics(n['lyric'] for n in p_notes)
        display_lyric = p.lyric_display or score_text
        pitches = [n['pitch'] for n in p_notes]
        p_issues = [
            {
                'category': str(item.get('category') or ''),
                'severity': str(item.get('severity') or 'medium'),
                'reason': str(item.get('reason') or ''),
                'start': float(item.get('start', p.start)),
            }
            for item in review_items
            if p.start - 0.05 <= float(item.get('start', -1.0)) <= p.end + 0.05
        ]
        rows.append({
            'phrase_id': p.phrase_id,
            'number': idx,
            'time': f'{int(p.start // 60):02d}:{int(p.start % 60):02d}',
            'start': round(float(p.start), 3),
            'end': round(float(p.end), 3),
            'lyric_display': display_lyric,
            'score_lyrics': score_text,
            'has_reference_lyric': bool(p.lyric_display and p.source_tier != 'acoustic_fallback'
                                        and p.lyric_display != score_text),
            'source_tier': p.source_tier,
            'confidence': round(float(p.confidence), 3),
            'note_count': len(p_notes),
            'note_ids': list(p.note_ids),
            'pitch_range': [min(pitches), max(pitches)] if pitches else [],
            'issues': p_issues,
        })
    return rows, notes, pinyin_dom


def inspect_phrases(
    job,
    *,
    source=None,
    track_index=0,
    attach_reference_lyrics=None,
    voice=None,
    actor='agent',
    if_revision=None,
    command_id=None,
    note='',
    _asset=Path,
):
    """Inspect phrases or attach display lyrics without modifying score notes."""
    payload = _request(locals())
    doc = resolve_paths(job, read_project(job))
    snap = _source(job, doc, source, _asset)
    score = snap.score
    if not 0 <= int(track_index) < len(score.tracks):
        raise ValueError('轨道索引无效。')
    track_idx = int(track_index)
    target_voice = voice if voice in ('lead', 'backing') else _voice_for_track(score, track_idx)

    ref = None
    if attach_reference_lyrics is not None:
        if not isinstance(attach_reference_lyrics, str):
            raise ValueError("attach_reference_lyrics must be lyric text.")
        raw = attach_reference_lyrics.strip()
        if not raw:
            raise ValueError('挂钩的参考歌词不能为空。')
        _, replay = prepare_mutation(job, actor, command_id, if_revision,
                                     action='inspect_phrases', request_payload=payload)
        if replay:
            return replay
        ref = lyrics_sources.LyricReference(raw, [], {'provider': 'agent', 'format': 'txt'}, raw)

    phrases, notes, pinyin_dom = _build_phrases(Path(job), snap, track_idx, attachment=ref, voice=target_voice)
    caps = inspect_project_capabilities(snap.data, snap.format, track_index=track_idx)
    result = {
        'source': str(snap.path),
        'format': snap.format,
        'host_variant': caps.host_variant,
        'track_index': track_idx,
        'track_name': score.tracks[track_idx].name,
        'voice': target_voice,
        'pinyin_dominant': pinyin_dom,
        'notes_untouched': True,
        'attached_reference_lyrics': ref is not None,
        'total_phrases': len(phrases),
        'total_notes': len(notes),
        'phrases': phrases,
        'host_capabilities': asdict(caps),
        'song_revision': doc.get('song_revision', 0),
    }
    if ref is not None:
        filename = 'backing_reference_lyrics.json' if target_voice == 'backing' else 'reference_lyrics.json'

        def attach(current):
            lyrics_sources.save_reference_lyrics(Path(job), ref, voice=target_voice)
            current['confirmed_phrases'] = [row for row in current.get('confirmed_phrases', ())
                                            if str(row.get('track_id')) != str(track_idx)]

        return commit_song_mutation(
            job, action='inspect_phrases', actor=actor, command_id=command_id,
            request_payload=payload, asset_paths=[Path(job) / "lyrics" / filename],
            if_revision=doc.get('song_revision', 0),
            mutate_fn=attach,
            note=note or '挂钩汉字参考歌词并重新分句（原工程拼音未改动）',
            summary_zh='已挂钩参考歌词并更新权威分句',
            result=result,
        )
    return result


def _library_root(override):
    if override is not None:
        return Path(override)
    jobs = os.getenv('VWA_JOBS_DIR')
    return Path(jobs).expanduser() / '_style_library' if jobs else DATA_ROOT / 'user-presets'


def _resolve_style_card(card: str | None, *, asset, presets_root: Path) -> tuple[str, dict | None, bool]:
    """Resolve a built-in style ID, user library ``id@version``, or ``.vwastyle``/``.json`` file."""
    if not card or card == 'none':
        return 'none', None, False
    if card in style_catalog.VISIBLE_STYLES:
        return card, None, style_catalog.style_pitch_default(card)
    if '@' in card and Path(card).name == card and not card.endswith(('.json', '.vwastyle')):
        from vwa.state.preset_store import PresetStore
        store = PresetStore(presets_root)
        identity, version = card.split('@', 1)
        raw = store.get_snapshot(identity, version)['raw']
        recipe = freeze_recipe(raw)
        return 'none', recipe, recipe_has_pitch(recipe)
    path = Path(asset(card))
    if not path.is_file():
        raise ValueError(f'找不到指定的白盒风格卡：{card}')
    recipe = freeze_recipe(path.read_bytes())
    return 'none', recipe, recipe_has_pitch(recipe)


def _merge_phrase_indices(phrases: list[dict[str, Any]], indices: list[int]) -> list[tuple[float, float]]:
    ordered = sorted({int(i) for i in indices})
    if not ordered or ordered[0] < 0 or ordered[-1] >= len(phrases):
        raise ValueError('phrase_indices 超出当前轨道乐句范围。')
    spans: list[tuple[float, float]] = []
    prev = -2
    for i in ordered:
        p = phrases[i]
        if i == prev + 1:
            spans[-1] = (spans[-1][0], float(p['end']))
        else:
            spans.append((float(p['start']), float(p['end'])))
        prev = i
    return spans


def _overlay_non_overlapping(base_rows: list[dict[str, Any]],
                             overrides: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Slice base/earlier rows around later override intervals so region_settings sees disjoint spans."""
    result: list[dict[str, Any]] = []
    for row in [*base_rows, *overrides]:
        a, b = float(row['start']), float(row['end'])
        if b <= a:
            continue
        next_rows: list[dict[str, Any]] = []
        for existing in result:
            ea, eb = float(existing['start']), float(existing['end'])
            if eb <= a or ea >= b:
                next_rows.append(existing)
            else:
                if a - ea >= .025:
                    next_rows.append({**existing, 'end': a})
                if eb - b >= .025:
                    next_rows.append({**existing, 'start': b})
        next_rows.append(row)
        result = next_rows
    result.sort(key=lambda r: (r['track_index'], r['start'], r['end']))
    return result


def _curve_summary(before, after, index, note_count):
    from statistics import fmean, median

    def collect(snapshot):
        lanes = {}
        layout = snapshot.score.geometry[1]
        for name, points in _track_curves(snapshot.score, index):
            lanes.setdefault(name, []).extend((layout.clock.to_seconds(x), y) for x, y in points)
        return lanes

    old, new = collect(before), collect(after)
    result = {}
    for name in sorted(old.keys() | new.keys()):
        points = sorted(new.get(name, []))
        values = [y for _, y in points]
        gaps = [(b[0]-a[0])*1000 for a, b in zip(points, points[1:])]
        if points or old.get(name):
            result[name] = dict(points_before=len(old.get(name, [])), points_after=len(points),
                                pts_per_note=round(len(points)/note_count, 3),
                                median_dt_ms=round(median(gaps), 3) if gaps else None,
                                min=min(values, default=None), max=max(values, default=None),
                                mean=fmean(values) if values else None)
    return result


def arrange_phrase_styles(
    job,
    *,
    source=None,
    output=None,
    track_index=0,
    default_style=None,
    assignments=None,
    expression_density='editable',
    actor='agent',
    if_revision=None,
    command_id=None,
    note='',
    _asset=Path,
    _presets_root=None,
):
    """Compile declarative phrase-level multi-style arrangement into a sparse native score copy."""
    payload = _request(locals())
    payload.pop('_presets_root', None)
    from vwa.tuning import tuning_workflow

    if expression_density not in ('editable', 'dense', 'original'):
        raise ValueError('expression_density 仅支持 editable、dense 或 original。')
    if assignments is None:
        assignments = []
    if not isinstance(assignments, list):
        raise ValueError('assignments 必须是乐句编排对象数组。')
    doc, replay = prepare_mutation(job, actor, command_id, if_revision,
                                   action='arrange_phrase_styles', request_payload=payload)
    if replay:
        return replay
    doc = resolve_paths(job, doc)
    snap = _source(job, doc, source, _asset)
    track_idx = int(track_index)
    phrases, notes, _ = _build_phrases(Path(job), snap, track_idx)
    if not notes:
        raise ValueError('当前轨道没有可编排的音符。')
    presets_root = _library_root(_presets_root)

    base_rows: list[dict[str, Any]] = []
    override_rows: list[dict[str, Any]] = []
    min_t = min(n['start'] for n in notes)
    max_t = max(n['end'] for n in notes)
    if default_style:
        if isinstance(default_style, str):
            default_spec = {'source': 'style' if default_style != 'none' else 'reference', 'card': default_style}
        elif isinstance(default_style, dict):
            default_spec = dict(default_style)
        else:
            raise ValueError('default_style 必须是风格名或配置对象。')
        d_src = str(default_spec.get('mode') or default_spec.get('source', 'style'))
        preset_id, recipe, pitch_default = _resolve_style_card(
            default_spec.get('card') if d_src != 'reference' else 'none', asset=_asset, presets_root=presets_root)
        row = {
            'track_index': track_idx,
            'start': min_t,
            'end': max_t,
            'source': d_src,
            'base': True,
            'preset': preset_id,
            'pitch': bool(default_spec.get('pitch', d_src == 'reference' or pitch_default)),
            'strength': float(default_spec.get('strength', 0.65)),
            'pitch_amount': float(default_spec.get('pitch_amount', 1.0)),
            'dynamics': float(default_spec.get('dynamics', 1.0)),
            'adherence': float(default_spec.get('adherence', 0.8)),
            'transition_ms': int(default_spec.get('transition_ms', 100)),
        }
        if recipe is not None:
            row['style_recipe'] = recipe
        base_rows.append(row)

    for entry in assignments:
        if not isinstance(entry, dict):
            raise ValueError('assignments 的每一项必须是对象。')
        indices = entry.get('phrase_indices')
        if indices is None and 'phrase_index' in entry:
            indices = [entry['phrase_index']]
        if not isinstance(indices, list) or not indices:
            raise ValueError('每条编排必须提供非空的 phrase_indices。')
        spans = _merge_phrase_indices(phrases, indices)
        src_mode = str(entry.get('mode') or entry.get('source', 'style'))
        if src_mode not in ('style', 'reference', 'blend'):
            raise ValueError('编排 source 仅支持 style、reference 或 blend。')
        preset_id, recipe, pitch_default = _resolve_style_card(
            entry.get('card') if src_mode != 'reference' else 'none', asset=_asset, presets_root=presets_root)
        for a, b in spans:
            row = {
                'track_index': track_idx,
                'start': a,
                'end': b,
                'source': src_mode,
                'base': False,
                'preset': preset_id,
                'pitch': bool(entry.get('pitch', src_mode == 'reference' or pitch_default)),
                'strength': float(entry.get('strength', 0.65)),
                'pitch_amount': float(entry.get('pitch_amount', 1.0)),
                'dynamics': float(entry.get('dynamics', 1.0)),
                'adherence': float(entry.get('adherence', 0.8)),
                'transition_ms': int(entry.get('transition_ms', 100)),
            }
            if recipe is not None:
                row['style_recipe'] = recipe
            override_rows.append(row)

    raw_regions = _overlay_non_overlapping(base_rows, override_rows)
    if not raw_regions:
        raise ValueError('请至少提供 default_style 或一条 assignments 乐句风格编排。')

    normalized_regions = region_settings(raw_regions)
    path, staged = _destination(job, 'exports', 'arranged', snap.path.suffix, output)
    if snap.format in ('acep', 'ufdata') and path.parent != snap.path.parent:
        raise ValueError('请将工程保存到原目录以保留音频引用。')

    options = {
        'expression_mode': 'preserve',
        'expression_density': expression_density,
        'track_indices': [track_idx],
        'style_regions': normalized_regions,
    }
    channels = dict.fromkeys(('loudness', 'tension', 'breathiness', 'voicing'), 1.0)
    analysis = {}
    try:
        tuning_workflow.export_current_project(
            snap.path, snap.sha256, options, staged,
            channels, job=Path(job), analysis_report=analysis,
        )
        caps = inspect_project_capabilities(snap.data, snap.format, track_index=track_idx)
        result = {
            'file': str(path),
            'format': snap.format,
            'track_index': track_idx,
            'expression_density': expression_density,
            'applied_regions': len(normalized_regions),
            'curve_summary': _curve_summary(snap, project_io.read_source(staged), track_idx, len(notes)),
            'applied_phrase_summary': [
                dict(phrase_index=p['number'], start=p['start'], end=p['end'], source=r['source'],
                     preset=r['preset'], status=details.get('status', 'unknown'))
                for r, details in zip(normalized_regions, analysis.get('style', {}).get('regions') or
                                      [{} for _ in normalized_regions])
                for p in phrases if r['start'] <= (p['start']+p['end'])/2 < r['end']
            ],
            'capability_negotiation': negotiate_expression(channels, caps),
            'host_capabilities': asdict(caps),
        }

        def apply(current):
            current['tuning'].update(active_project_path=str(path), mode='phrase_arrangement',
                                     capability_negotiation=result['capability_negotiation'])
            if not publish_without_overwrite(staged, path):
                raise FileExistsError(path)

        return commit_song_mutation(
            job, action='arrange_phrase_styles', actor=actor, command_id=command_id,
            request_payload=payload, asset_paths=[path],
            if_revision=doc.get('song_revision', 0), mutate_fn=apply,
            note=note or f'乐句级多风格编排（{len(normalized_regions)} 段）',
            summary_zh='已完成乐句级多风格编排并导出工程',
            result=result,
        )
    finally:
        staged.unlink(missing_ok=True)


def distill_style_card(
    job,
    *,
    name,
    source=None,
    reference_audio=None,
    track_index=0,
    phrase_indices=None,
    spans=None,
    tags=(),
    output_json=None,
    save_to_library=True,
    _asset=Path,
    _presets_root=None,
):
    """Batch-distill selected phrases/audio into a white-box Style Recipe JSON readable by humans & LLMs."""
    from vwa.state.preset_store import PresetStore
    from vwa.tuning.style_authoring import (
        adopt_reference_part,
        adopt_reference_position,
        analyze_dry_vocal,
        analyze_reference,
        make_structure_recipe,
        project_card_span,
        structure_draft,
    )

    clean_name = str(name or '').strip()[:80]
    if not clean_name:
        raise ValueError('请提供风格卡片名称 name。')
    doc = resolve_paths(job, read_project(job))
    stems = _assets(job, doc)[0]
    snap = _source(job, doc, source, _asset) if (source or _assets(job, doc)[1] or doc['tuning']['active_project_path']) else None
    track_idx = int(track_index)
    audio_path = Path(_asset(reference_audio)) if reference_audio else None
    if audio_path is None:
        auto_audio = stems.get('lead') or stems.get('vocals')
        if auto_audio and Path(_asset(auto_audio)).is_file():
            audio_path = Path(_asset(auto_audio))

    target_spans: list[tuple[float, float]] = []
    if spans:
        target_spans = [(float(s[0]), float(s[1])) for s in spans]
    elif phrase_indices is not None and snap is not None:
        phrases, _, _ = _build_phrases(Path(job), snap, track_idx)
        target_spans = _merge_phrase_indices(phrases, list(phrase_indices))
    elif snap is not None:
        span = project_card_span(snap, track_idx)
        if span:
            target_spans = [span]
    if not target_spans and audio_path is None:
        raise ValueError('请提供工程或参考原唱音频以蒸馏风格卡片。')
    if not target_spans:
        target_spans = [None]  # type: ignore[list-item]

    draft = structure_draft()
    extracted_spans = []
    for sp in target_spans:
        if snap is None:
            measured = analyze_dry_vocal(audio_path, span=sp, cancel=lambda: None, progress=lambda _m: None)
        else:
            measured = analyze_reference(
                snap.path, track_idx, sp,
                audio=audio_path, pitch=True, timbre=bool(audio_path),
                feature_cache=Path(job) / 'tuning' / '.ref_analysis_cache',
                snapshot=snap, cancel=lambda: None, progress=lambda _m: None,
            )
        for key, matches in (('loudness', 'points'), ('pitch', 'gestures')):
            if measured.get(matches):
                adopt_reference_part(draft, measured, key)
        if measured.get('connection'):
            draft['pitch']['connection'].update(measured['connection'])
        if measured.get('vibrato'):
            draft['pitch']['vibrato'].update(measured['vibrato'])
        for row in measured.get('positions') or ():
            kind = row.get('id')
            if kind in ('repeated', 'rising', 'falling', 'sustain') and row.get('adoptable'):
                adopt_reference_position(draft, measured, kind)
        if measured.get('timbre'):
            try:
                adopt_reference_part(draft, measured, 'timbre')
            except ValueError:
                pass
        extracted_spans.append(list(sp) if sp else [])

    document = make_structure_recipe(clean_name, draft)
    clean_tags = [str(t).strip()[:40] for t in (tags or ()) if str(t).strip()][:16]
    document['metadata']['tags'] = clean_tags
    card_id = f"{document['id']}@{document['version']}"
    saved_library = False
    if save_to_library:
        store = PresetStore(_library_root(_presets_root))
        snap_lib = store.snapshot()
        store.put_document(document, expected_revision=snap_lib['revision'])
        saved_library = True

    exported_path = ''
    if output_json:
        dest = Path(_asset(output_json))
        dest.parent.mkdir(parents=True, exist_ok=True)
        staged = dest.with_name(f'.vwa-{uuid4().hex}.json')
        try:
            atomic_json(staged, document)
            if not publish_without_overwrite(staged, dest):
                raise FileExistsError(dest)
        finally:
            staged.unlink(missing_ok=True)
        exported_path = str(dest)

    pitch = draft['pitch']
    return {
        'card_id': card_id,
        'name': clean_name,
        'tags': clean_tags,
        'saved_to_library': saved_library,
        'exported_json': exported_path,
        'extracted_spans': extracted_spans,
        'features': {
            'onset_cents': pitch['onset']['cents'],
            'connection_cents_per_st': pitch['connection']['cents_per_semitone'],
            'vibrato_depth_cents': pitch['vibrato']['depth'],
            'release_cents': pitch['release']['cents'],
            'loudness_release_db': draft['controls']['loudness']['note']['release'],
            'tension_sustain': draft['controls']['tension']['note']['sustain'],
            'breathiness_sustain': draft['controls']['breathiness']['note']['sustain'],
            'voicing_sustain': draft['controls']['voicing']['note']['sustain'],
        },
        'document': document,
    }


def _validate_reference_alignment(tracks):
    for track in tracks:
        if track['confidence'] < .8:
            raise ValueError(f"Low confidence matching reference vocal to score ({track['confidence']:.3f})")
    for track in tracks:
        coverage = track.get('score_coverage', 0.)
        if not .10 <= coverage <= 1:
            raise ValueError(f"Low score coverage matching reference vocal to score ({coverage:.1%})")


def inject_reference_to_score(
    job,
    *,
    source=None,
    audio_path=None,
    voice_sources=None,
    output=None,
    strength=0.6,
    expression_options=None,
    expression_density='editable',
    actor='agent',
    if_revision=None,
    command_id=None,
    note='',
    _asset=Path,
    _pitch_provider=None,
    _expression_analyzer=None,
):
    """Inject aligned reference vocal parameters into an existing clean score with 100% note preservation."""
    payload = _request(locals())
    payload.pop('_pitch_provider', None)
    payload.pop('_expression_analyzer', None)
    from vwa.preparation.score_vocal_injection import inject_reference_vocal_to_score

    doc, replay = prepare_mutation(job, actor, command_id, if_revision,
                                   action='inject_reference_to_score', request_payload=payload)
    if replay:
        return replay
    doc = resolve_paths(job, doc)
    snap = _source(job, doc, source, _asset)
    stems = _assets(job, doc)[0]
    sources_map: dict[str, Path] = {}
    if isinstance(voice_sources, dict):
        for k, v in voice_sources.items():
            if v:
                sources_map[str(k)] = Path(_asset(v))
    if audio_path:
        sources_map.setdefault('lead', Path(_asset(audio_path)))
    if not sources_map:
        for voice in ('lead', 'vocals'):
            if stems.get(voice) and Path(stems[voice]).is_file():
                sources_map['lead'] = Path(_asset(stems[voice]))
                break
        if stems.get('backing') and Path(stems['backing']).is_file() and len(snap.score.tracks) >= 2:
            sources_map['backing'] = Path(_asset(stems['backing']))
    if not sources_map:
        raise ValueError('请提供原唱干声 audio_path 或先完成人声分离。')

    path, staged = _destination(job, 'exports', f'{snap.path.stem}-injected', snap.path.suffix, output)
    receipt_path = path.with_suffix('.injection_receipt.json')
    staged_receipt = staged.with_suffix('.injection_receipt.json')
    if receipt_path.exists() or receipt_path.is_symlink():
        raise FileExistsError(receipt_path)
    ref = lyrics_sources.load_reference_lyrics(Path(job), voice='lead')
    try:
        report = inject_reference_vocal_to_score(
            snap.path,
            output_path=staged,
            receipt_path=staged_receipt,
            voice_sources=sources_map,
            strength=float(strength),
            expression_options=dict(expression_options or {}),
            expression_density=expression_density,
            reference_cues=ref.cues if ref else None,
            raw_lyrics=ref.display_text if ref else '',
            pitch_provider=_pitch_provider,
            expression_analyzer=_expression_analyzer,
        )

        # Unattended publication cannot rely on a human reviewing alignment warnings.
        _validate_reference_alignment(report['tracks'])

        def apply(current):
            if not publish_without_overwrite(staged_receipt, receipt_path):
                raise FileExistsError(receipt_path)
            current['tuning'].update(
                active_project_path=str(path),
                mode='reference_injection',
                capability_negotiation=report.get('capability_negotiation', {}),
            )
            if not publish_without_overwrite(staged, path):
                raise FileExistsError(path)

        return commit_song_mutation(
            job, action='inject_reference_to_score', actor=actor, command_id=command_id,
            request_payload=payload, asset_paths=[path, receipt_path],
            if_revision=doc.get('song_revision', 0), mutate_fn=apply,
            note=note or '已有工程无损注入原唱白盒参数',
            summary_zh='已完成原唱白盒参数注入（原音符与歌词 100% 保留）',
            result={'file': str(path), 'receipt_path': str(receipt_path), **report},
        )
    finally:
        staged_receipt.unlink(missing_ok=True)
        staged.unlink(missing_ok=True)


def diff_rendered_vocal(
    job,
    *,
    rendered_audio,
    reference_audio=None,
    source=None,
    track_index=0,
    global_offset_s=None,
    transpose_semitones=None,
    save_report=True,
    _asset=Path,
    _pitch_extractor=None,
):
    """Run Render QA acoustic diff comparing reference vocal vs external editor rendered vocal."""
    from vwa.analysis.vocal_render_diff import analyze_vocal_render_diff

    if not rendered_audio:
        raise ValueError('请提供外部编辑器渲染出的歌手干声 rendered_audio。')
    doc = resolve_paths(job, read_project(job))
    stems, scores, _ = _assets(job, doc)
    ren_path = Path(_asset(rendered_audio))
    if reference_audio:
        ref_path = Path(_asset(reference_audio))
    else:
        auto_ref = stems.get('lead') or stems.get('vocals')
        if not auto_ref or not Path(auto_ref).is_file():
            raise ValueError('找不到原唱干声，请通过 reference_audio 指定。')
        ref_path = Path(_asset(auto_ref))

    phrases = None
    notes = None
    caps = None
    if source or scores or doc['tuning']['active_project_path']:
        try:
            snap = _source(job, doc, source, _asset)
            track_idx = int(track_index)
            if 0 <= track_idx < len(snap.score.tracks):
                phrases, notes, _ = _build_phrases(Path(job), snap, track_idx)
                sv2 = bool(snap.score.geometry[1].sv2) if snap.format == 'svp' else None
                caps = inspect_project_capabilities(snap.data, snap.format, track_index=track_idx, sv2_native=sv2)
        except ValueError:
            pass

    custom = isinstance(save_report, str)
    if custom:
        relative = Path(save_report)
        if not save_report.strip() or relative.anchor or '..' in relative.parts:
            raise ValueError('Expected a relative report path inside the song directory.')
        out, staged = _destination(job, 'tuning', 'render_diff', '.json', _asset(Path(job).resolve() / relative))
    elif type(save_report) is not bool:
        raise ValueError('Expected a boolean or a relative report path.')
    report = analyze_vocal_render_diff(
        ref_path,
        ren_path,
        phrases=phrases,
        notes=notes,
        host_capabilities=caps,
        pitch_extractor=_pitch_extractor,
        global_offset_s=global_offset_s,
        transpose_semitones=transpose_semitones,
    )
    report_path = ''
    if custom:
        try:
            atomic_json(staged, report)
            if not publish_without_overwrite(staged, out):
                raise FileExistsError(out)
            report_path = str(out)
        finally:
            staged.unlink(missing_ok=True)
    elif save_report:
        out = Path(job) / 'tuning' / 'render_diff_report.json'
        out.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(out, report)
        report_path = str(out)
    return {**report, 'report_path': report_path, 'song_revision': doc.get('song_revision', 0)}


def rescue_tone_pitch(job, *, source=None, output=None, track_index=0, language='auto', reference_text=None,
                      note_ids=None, min_severity='high', intensity='standard', dry_run=False, actor='agent',
                      if_revision=None, command_id=None, note='', _asset=Path):
    """Publish a verified native copy and journal it as one undoable edit."""
    payload = _request(locals())
    from vwa.tuning.tone_rescue import rescue_tone_pitch_in_snapshot, write_tone_rescue

    action = 'rescue_tone_pitch'
    doc, replay = prepare_mutation(job, actor, command_id, if_revision, action=action, request_payload=payload)
    if replay:
        return replay
    snap = _source(job, resolve_paths(job, doc), source, _asset)
    if not 0 <= track_index < len(snap.score.tracks):
        raise ValueError('Invalid track_index.')
    notes = _score_notes_for_track(snap.score, track_index)
    reference, groups = _tone_context(job, snap.score, track_index, notes, reference_text, load_confirmed_phrases(job))
    settings = dict(track_index=track_index, language=_tone_language(job, doc, language, _asset),
                    reference_text=reference, phrases=groups, note_ids=note_ids,
                    min_severity=min_severity, intensity=intensity)
    if dry_run:
        return rescue_tone_pitch_in_snapshot(snap, dry_run=True, **settings)
    if not output and snap.path.parent.resolve().is_relative_to(Path(job).resolve()):
        output = snap.path.with_name(f'tone_rescue-{uuid4().hex[:12]}{snap.path.suffix}')
    path, staged = _destination(job, 'exports', 'tone_rescue', snap.path.suffix, output)
    if (path.parent.resolve() != snap.path.parent.resolve()
            and (snap.format == 'acep' or any(not m.embedded and m.reference and not Path(m.reference).is_absolute()
                                              for m in snap.score.geometry[1].native.media))):
        raise ValueError('Keep the rescued project beside its source to preserve audio references.')
    try:
        summary = write_tone_rescue(snap, staged, **settings)
        if not summary['operations_count']:
            return summary

        def apply(current):
            current['tuning'].update(active_project_path=str(path))
            if not publish_without_overwrite(staged, path):
                raise FileExistsError(path)

        return commit_song_mutation(
            job, action=action, actor=actor, command_id=command_id, request_payload=payload, asset_paths=[path],
            if_revision=doc.get('song_revision', 0), mutate_fn=apply, note=note,
            summary_zh='已完成曲线救字', result=dict(summary, file=str(path), format=snap.format))
    finally:
        staged.unlink(missing_ok=True)


def generate_harmony_track(job, *, source=None, output=None, track_index=0, actor='agent',
                           if_revision=None, command_id=None, note='', dry_run=False, mode='upper_3rd',
                           key='auto', scope='all', phrase_indices=None, min_pitch=48, max_pitch=79,
                           min_note_ms=90., pitch_damp=.65, loudness_db=-4., soften_backing=True,
                           onset_shift_ms=12., release_trim_ms=20., _asset=Path):
    """Append a backing track to a new checkpointed project copy."""
    payload = _request(locals())
    from vwa.tuning.harmony_generator import preview_harmony
    from vwa.tuning.harmony_native import write_harmony

    action = 'generate_harmony_track'
    doc, replay = prepare_mutation(job, actor, command_id, if_revision, action=action, request_payload=payload)
    if replay:
        return replay
    snap = _source(job, resolve_paths(job, doc), source, _asset)
    phrases, _, _ = _build_phrases(Path(job), snap, track_index)
    settings = dict(track_index=track_index, phrases=[p['note_ids'] for p in phrases], scope=scope,
                    phrase_indices=phrase_indices, mode=mode, key=key, min_pitch=min_pitch, max_pitch=max_pitch,
                    min_note_ms=min_note_ms, pitch_damp=pitch_damp, loudness_db=loudness_db,
                    soften_backing=soften_backing, onset_shift_ms=onset_shift_ms, release_trim_ms=release_trim_ms)
    if dry_run:
        return dict(preview_harmony(snap.score, **settings), dry_run=True)
    if not output and snap.path.parent.resolve().is_relative_to(Path(job).resolve()):
        output = snap.path.with_name(f'harmony-{uuid4().hex[:12]}{snap.path.suffix}')
    path, staged = _destination(job, 'exports', 'harmony', snap.path.suffix, output)
    if (path.parent.resolve() != snap.path.parent.resolve()
            and (snap.format == 'acep' or any(not m.embedded and m.reference and not Path(m.reference).is_absolute()
                                              for m in snap.score.geometry[1].native.media))):
        raise ValueError('Keep the harmony project beside its source to preserve audio references.')
    try:
        summary = write_harmony(snap, staged, **settings)

        def apply(current):
            current['tuning'].update(active_project_path=str(path))
            if not publish_without_overwrite(staged, path):
                raise FileExistsError(path)

        return commit_song_mutation(
            job, action=action, actor=actor, command_id=command_id, request_payload=payload, asset_paths=[path],
            if_revision=doc.get('song_revision', 0), mutate_fn=apply, note=note or summary['track_name'],
            summary_zh='已生成和声轨', result=dict(summary, file=str(path), format=snap.format))
    finally:
        staged.unlink(missing_ok=True)
