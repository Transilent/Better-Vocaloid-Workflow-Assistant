"""Pure-Python view-model projection helpers for QuickTuning (no PySide6 dependency)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from vwa.app.common import native_path
from vwa.app.i18n import tr
from vwa.tuning import style_catalog
from vwa.tuning import tuning_engine as engine
from vwa.tuning import tuning_workflow as workflow
from vwa.tuning.style_patch import recipe_has_pitch
from vwa.tuning.tuning_expression_helpers import REFERENCE_DETAIL_DEFAULTS
from vwa.tuning.tuning_pitch_layer import EDGE_SECONDS, MAX_CENTS, MIN_STROKE_SECONDS

_REFERENCE_FLAGS = tuple('reference_' + name for name in engine.REFERENCE)
_SOURCES = ('preserve', 'reference', 'retained')
_PORTABLE_PREFERENCE_KEYS = frozenset((
    'performance_style', 'style_strength', 'style_pitch', 'style_detail',
    'style_technique', 'technique_strength', 'technique_pitch',
    'dynamics_strength', 'expression_density',
))
_SETTING_KEYS = _REFERENCE_FLAGS + (
    *REFERENCE_DETAIL_DEFAULTS, 'dynamics_strength', 'expression_density',
    'style_technique', 'technique_strength', 'technique_pitch',
)
_REGION_BRUSH_FIELDS = {
    'preset': 'performance_style', 'strength': 'style_strength', 'pitch': 'style_pitch',
    'detail': 'style_detail', 'technique': 'style_technique', 'technique_strength': 'technique_strength',
    'technique_pitch': 'technique_pitch', 'style_recipe': 'style_recipe',
}
_BRUSH_KEYS = tuple(_REGION_BRUSH_FIELDS.values())
_RECIPE_CHANNELS = {'loudness': '力度', 'tension': '张力', 'breathiness': '气声', 'voicing': '发声强度'}
_REVIEW_CATEGORIES = {
    'octave_or_pitch': ('pitch', '音高偏差'), 'mild_pitch_offset': ('pitch', '轻微音高偏差'),
    'falsetto_flip': ('pitch', '真假声转换'), 'ghost_note': ('split_ghost', '幽灵碎音'),
    'over_segmented': ('split_ghost', '可能多切'), 'under_segmented': ('split_ghost', '可能少切'),
    'short_ornament': ('split_ghost', '短装饰音'), 'missed_syllable': ('lyric_gap', '可能漏音'),
    'lyric_suspect': ('lyric_gap', '歌词待核对'),
}
_REVIEW_FIXES = frozenset(('set_pitch', 'delete_note', 'merge_next', 'split_note', 'insert_note'))


def _view_brush(brush):
    brush = dict(brush)
    recipe = brush.pop('style_recipe')
    if recipe is not None:
        brush['recipeName'] = recipe['document']['metadata']['name']
        brush['recipeHasPitch'] = recipe_has_pitch(recipe)
    return brush


def build_selected_region_info(row, project, muted_regions) -> dict[str, Any]:
    if not row or not project:
        return {}
    recipe = row.get('recipe') or {}
    custom = recipe.get('style_recipe')
    if isinstance(custom, dict) and isinstance(custom.get('document'), dict):
        doc = custom['document']
        style_id = f"{doc['id']}@{doc['version']}"
        label = doc.get('metadata', {}).get('name') or style_id
    else:
        style_id = str(recipe.get('preset') or style_catalog.DEFAULT_STYLE_ID)
        label = tr(style_catalog.style_label(style_id))
    track_meta = project.tracks.get(row['track_id'], {})
    return {
        'id': row['id'],
        'trackId': row['track_id'],
        'trackName': track_meta.get('name', row['track_id']),
        'start': float(recipe.get('start', 0.0)),
        'end': float(recipe.get('end', 0.0)),
        'styleId': style_id,
        'label': label,
        'strength': float(recipe.get('strength', engine.DEFAULTS['style_strength'])),
        'pitch': bool(recipe.get('pitch', True)),
        'enabled': row['id'] not in muted_regions,
    }


def build_region_rows(project, regions, muted_regions) -> list[dict[str, Any]]:
    if not project:
        return []
    result = []
    for row in regions:
        recipe, key = row['recipe'], row['track_id']
        style, technique = recipe['preset'], recipe.get('technique', 'none')
        external = recipe.get('style_recipe')
        if external is not None:
            metadata = external['document']['metadata']
            label, color = metadata['name'], metadata.get('color', '')
        elif style != 'none':
            label, color = tr(style_catalog.style_region_label(style)), style_catalog.style_color(style)
        else:
            label, color = tr(style_catalog.technique_region_label(technique)), style_catalog.technique_color(technique)
        if (external is not None or style != 'none') and technique != 'none':
            label += ' · ' + tr(style_catalog.technique_region_label(technique))
        result.append({
            'id': row['id'], 'trackId': key, 'trackName': project.tracks[key]['name'],
            'start': recipe['start'], 'end': recipe['end'], 'style': style,
            'label': label, 'color': color, 'strength': recipe['strength'],
            'enabled': row['id'] not in muted_regions,
        })
    return result


def build_selected_note_view(project, selected_notes) -> dict[str, Any]:
    note = project.notes.get(selected_notes[-1]) if project and selected_notes else None
    if not note:
        return {}
    editor = project.score_editor
    target = editor.targets.get(note['id']) if editor else None
    minimum, maximum = note['start'], note['end']
    if target:
        minimum = editor.clock.to_seconds(target.offset + target.step * target.minimum)
        maximum = editor.clock.to_seconds(target.offset + target.step * target.maximum)
    details, pronunciation = (
        editor.note_details(note['id'], project.note_patches.get(note['id'], {}))
        if editor else ([], '')
    )
    return {
        **note,
        'timingReason': tr(note.get('timingReason', '')),
        'pitchReason': tr(note.get('pitchReason', '')),
        'timeMin': minimum, 'timeMax': maximum,
        'details': details, 'pronunciation': pronunciation,
        'pronunciationEditable': bool(target and 'pronunciation' in target.fields),
    }


def build_lyric_context(project, active_track, matches, lyric_match_index, start, end) -> dict[str, Any]:
    """Project the current search hit or focused-track lyric from visible notes."""
    if not project or active_track not in project.tracks:
        return {}
    if 0 <= lyric_match_index < len(matches):
        row = matches[lyric_match_index]
        if row['trackId'] == active_track:
            return {key: row[key] for key in ('lyric', 'trackId', 'trackName', 'start', 'end')}
    if end <= start + 1e-9:
        return {}
    # A view pan may hide selected notes; keep reporting the actual selection.
    selected = project.visible((active_track,), start, end, limit=80)
    if not selected:
        return {}
    selected.sort(key=lambda row: (row['start'], row['end'], row['id']))
    return {
        'lyric': ''.join(row['lyric'] for row in selected),
        'trackId': active_track,
        'trackName': project.tracks[active_track]['name'],
        'start': selected[0]['start'],
        'end': max(row['end'] for row in selected),
    }


def build_lyric_batch_view(
    review,
    *,
    scope_current: bool,
    score_block: str,
    editing_blocked: bool,
    can_realign: bool,
) -> dict[str, Any]:
    if review is None:
        return {}
    rows, extra = review['rows'], review['extra']
    reason = review['reason'] or score_block
    if not scope_current:
        reason = '轨道、选区或草稿已变化，请重新核对贴词。'
    blocked = sum(bool(row.get('blocked')) for row in rows)
    changes = sum(row['changed'] for row in rows)
    preserved = sum(row['preserved'] for row in rows)
    visible_rows = rows[:200]
    return {
        'rows': [{**row, 'reason': tr(row['reason'])} for row in visible_rows],
        'rowsTruncated': len(rows) > len(visible_rows),
        'scopeCurrent': scope_current,
        'scopeMode': review.get('scopeMode', 'selected'),
        'batchKind': review.get('batchKind', 'replace'),
        'compareStats': review.get('compareStats') or {},
        'noteCount': len(rows), 'preservedCount': preserved,
        'fillableCount': len(rows) - preserved,
        'original': ' '.join(row['before'] for row in rows[:200] if not row['preserved'] and row['before']),
        'extra': extra[:32], 'extraCount': len(extra),
        'reason': tr(reason), 'blocked': blocked, 'changes': changes,
        'pending': bool(review.get('pending')),
        'track': review['track'],
        'canApply': bool((changes or can_realign) and not reason and not editing_blocked),
    }


def build_view(
    *,
    busy: bool,
    project_obj,
    candidate,
    preset,
    regions,
    targets,
    legacy,
    draft_conflict,
    draft_review,
    session,
    job: str,
    session_parent: Path,
    lyric_match_scope: list,
    lyric_match_index: int,
    active_track: str,
    options: dict[str, Any],
    indices_fn: Callable,
    source_mode_reason_fn: Callable,
    score_block: str,
    pitch_block: str,
    selected_region: str,
    selected_region_info: dict[str, Any],
    style_brush: dict[str, Any],
    display_source: str,
    mode: str,
    selected_tracks,
    score_tool: str,
    selected_note_view,
    selected_notes,
    lyric_context,
    query: str,
    start: float,
    end: float,
    left: float,
    span: float,
    state: str,
    message: str,
    region_undo,
    region_redo,
    view_preferences: dict[str, Any],
    origin,
    confirmed: bool,
    plan,
    candidate_stale: bool,
    saved_copy: str,
    summary: str,
    drafts_root: Path,
    preset_review,
    file_url_fn: Callable,
    draft_dirty: bool = False,
    draft_saved_at: str = '',
) -> dict[str, Any]:
    project = project_obj.project if project_obj else {}
    receipt = candidate or {}
    report = receipt.get('report', {})
    missing = ' '.join(preset.get('missing', [])) if preset else ''
    duration = project_obj.maximum - project_obj.minimum if project_obj else 0.
    note_count = len(project_obj.note_edits) if project_obj else 0
    pitch_count = len(project_obj.pitch_strokes) if project_obj else 0
    usable = bool(regions or targets or note_count or pitch_count) and not missing and not draft_conflict
    session_exists = bool(session and Path(native_path(session)).is_file())
    session_root = (Path(session).parent if session_exists else
                    ((Path(job) / 'tuning-sessions') if job else session_parent))
    match_position = (lyric_match_scope.index(lyric_match_index)
                      if lyric_match_index in lyric_match_scope else -1)
    active = project_obj.tracks.get(active_track, {}) if project_obj else {}
    preset_options = (preset.get('options') or {}) if preset else {}
    expr_mode = preset_options.get('expression_mode', options['expression_mode'])
    source_indices = preset_options.get('track_indices') or indices_fn(segments=True)
    source_reasons = {value: tr(source_mode_reason_fn(value, source_indices)) for value in _SOURCES}
    reference_controls = project_obj.reference_controls(source_indices) if project_obj else ()
    usable = usable and not source_reasons.get(expr_mode)
    fmt = project.get('format', 'svp')
    return {
        'source': display_source or project.get('path', ''),
        'title': Path(display_source or project.get('path', '')).stem if project else '',
        'sha256': project.get('sha256', ''), 'job': job,
        'format': fmt if project else '',
        'projectFormat': (fmt.upper() + ' · ' + str(project['format_version'])) if fmt in workflow.STYLE_ADAPTERS else
                         ('SV2 · ' + str(project['format_version'])) if project.get('synthesizer_v_2') else
                         ('SVP · ' + str(project['format_version'])) if project and project.get('format_version') else
                         ('SVP' if project else ''),
        'projectSuffix': fmt,
        'formatNotice': tr(project['format_notice']) if project.get('format_notice') else '',
        'formatReadOnly': bool(project and fmt in workflow.STYLE_ADAPTERS and not project_obj.editable),
        'trackReadOnlyReason': tr(active['reason']) if active.get('reason') else '',
        'expressionSourceReasons': source_reasons,
        'referenceControls': list(reference_controls),
        'session': str(session) if session else '',
        'sessionExists': session_exists,
        'sessionLocation': str(session_root),
        'sessionOutput': str(session_root / 'outputs'),
        'sessionFolder': file_url_fn(str(session_root)),
        'canChooseSessionLocation': bool(project and not job and not session_exists
                                          and not receipt and not busy),
        'canReload': bool(project and not busy),
        'mode': mode, 'activeTrack': active_track, 'selectedTracks': list(selected_tracks),
        'noteTool': score_tool == 'note' and not score_block, 'scoreEditReason': tr(score_block),
        'styleTool': score_tool == 'style',
        'pitchTool': score_tool if score_tool in ('draw', 'erase') and not pitch_block else '',
        'pitchEditReason': tr(pitch_block), 'pitchStrokeCount': pitch_count,
        'pitchMaxCents': MAX_CENTS, 'pitchEdgeSeconds': EDGE_SECONDS,
        'pitchStrokeMinimum': MIN_STROKE_SECONDS,
        'noteEditCount': note_count,
        'selectedRegion': selected_region,
        'selectedRegionInfo': dict(selected_region_info or {}),
        'styleBrush': _view_brush(style_brush),
        'supportsTension': fmt in ('svp', 'vpr', 'vsqx', 'acep'),
        'supportsBreathiness': fmt in ('svp', 'vpr', 'vsqx', 'acep'),
        'selectedNote': selected_note_view,
        'selectedNoteIds': list(selected_notes),
        'lyricContext': lyric_context,
        'lyricMatchIndex': match_position,
        'lyricMatchCount': len(lyric_match_scope),
        'canPreviousLyricMatch': bool(lyric_match_scope) and match_position != 0,
        'canNextLyricMatch': bool(lyric_match_scope) and match_position != len(lyric_match_scope) - 1,
        'query': query, 'start': start, 'end': end,
        'viewportStart': left, 'viewportSpan': span, 'duration': duration,
        'timelineStart': project_obj.minimum if project_obj else 0.,
        'style': options['performance_style'], 'styleStrength': options['style_strength'],
        'hasStyleRecipe': options.get('style_recipe') is not None,
        'styleDetail': dict(options['style_detail']),
        'stylePitch': options['style_pitch'], 'busy': busy, 'state': state, 'message': message,
        'canUndoRegions': bool(region_undo), 'canRedoRegions': bool(region_redo),
        'canReloadDraft': bool(project and not busy),
        'canSaveDraftRevision': bool(project and not busy),
        'draftDirty': bool(draft_dirty),
        'draftSavedAt': str(draft_saved_at or ''),
        'snapEnabled': view_preferences['snap'],
        'autoApplySelection': view_preferences['auto_apply_selection'],
        'parameterOpen': view_preferences['parameter_open'],
        'beatDivision': view_preferences['beat_division'],
        'canUseBeatGrid': bool(project_obj and project_obj.score_editor.clock),
        'canFreeze': bool(project and not busy and usable),
        'canRun': bool(plan and not busy), 'canRegister': bool(job and receipt.get('receipt_verified')
                   and fmt != 'acep' and not candidate_stale and not busy and state != 'registered'),
        'candidate': receipt.get('output', ''), 'candidateStale': candidate_stale,
        'candidateVerified': bool(receipt.get('receipt_verified')),
        'candidateHistorical': bool(receipt.get('historical')),
        'candidateReceipt': receipt.get('receipt', ''),
        'candidateDetails': {
            'sha256': receipt.get('output_sha256', ''), 'bytes': receipt.get('output_bytes', 0),
            'tracks': len(report.get('track_indices', [])), 'status': receipt.get('status', ''),
            'mode': report.get('mode', ''), 'pitchChanged': report.get('pitch_changed') is True,
            'notesPreserved': report.get('notes_and_timing_unchanged') is True,
            'noteChanges': len(report.get('note_changes', [])),
            'pitchSpans': report.get('hand_pitch', {}).get('spans', 0),
        } if receipt else {},
        'savedCopy': saved_copy,
        'previewSummary': summary,
        'draftConflict': draft_conflict or '',
        'draftFolder': file_url_fn(str(drafts_root)),
        'draftReview': draft_review['summary'] if draft_review else {},
        'legacyDraft': ({
            'summary': tr('发现 {count} 个旧版全轨片段。转换后会另存逐轨草稿。')
                .format(count=len(legacy['style_regions'])),
            'missingTracks': [] if legacy['track_indices'] else ['targets'],
        } if legacy else None),
        'candidateNeedsConfirmation': False, 'candidateConfirmed': bool(confirmed or origin),
        'presetName': preset['preset']['name'] if preset else '', 'presetPending': missing,
        'presetReview': preset_review['summary'] if preset_review else {},
        'expressionMode': options['expression_mode'], 'calibration': options['reference_calibration'] or '',
        **{key: options[key] for key in _SETTING_KEYS},
    }
