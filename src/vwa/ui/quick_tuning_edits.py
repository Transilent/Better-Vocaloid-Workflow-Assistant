"""Quick tuning piano-roll pitch drawing, note geometry/structural edits, regions, and QUndoStack history."""

from copy import deepcopy
import json
import math
from uuid import uuid4
from PySide6.QtCore import QTimer, Slot
from vwa.app.i18n import tr
from vwa.tuning import style_catalog
from vwa.tuning.preset_documents import freeze_recipe
from vwa.tuning.style_patch import recipe_has_pitch
from vwa.tuning.style_presets import DETAIL_DEFAULTS, region_settings, time_range_settings
from vwa.tuning import tuning_engine as engine
from vwa.tuning.tuning_note_detail import DETAILS
from vwa.tuning.tuning_pitch_layer import (FORMATS as DRAW_FORMATS,
                                UNSUPPORTED as DRAW_UNSUPPORTED)
from vwa.tuning.tuning_score_edits import FORMATS as SCORE_EDIT_FORMATS, UNSUPPORTED as SCORE_EDIT_UNSUPPORTED
from vwa.tuning.tuning_score_edits import normalize_edits, plan_merge_notes
from vwa.tuning import tuning_workflow as workflow
_REGION_BRUSH_FIELDS = {
    'preset': 'performance_style', 'strength': 'style_strength', 'pitch': 'style_pitch',
    'detail': 'style_detail', 'technique': 'style_technique', 'technique_strength': 'technique_strength',
    'technique_pitch': 'technique_pitch', 'style_recipe': 'style_recipe',
}


class QuickTuningEditsMixin:
    """Vertical controller slice extracted from quick_tuning.py."""

    def _is_shared_placement_detached(self, edits, identity):
        editor = self.project.score_editor if self.project else None
        if not editor or identity not in editor.shared_ids:
            return True
        row = editor.rows.get(identity)
        if not row:
            return True
        target_key = (row['track_index'], row.get('group_placement', 'main'))
        for edit in edits:
            nid = edit.get('note_id')
            if nid and edit.get('native', {}).get('detach') is True and nid in editor.rows:
                erow = editor.rows[nid]
                if (erow['track_index'], erow.get('group_placement', 'main')) == target_key:
                    return True
        return False

    def _ensure_shared_detached(self, edits, identities):
        """Auto-detach shared SVP library groups on first edit in the same undoable transaction."""
        editor = self.project.score_editor if self.project else None
        if not editor or not editor.shared_ids:
            return edits, False
        result = [deepcopy(row) for row in edits]
        by_id = {row['note_id']: row for row in result if 'note_id' in row}
        detached_any = False
        for identity in identities:
            if identity not in editor.shared_ids:
                continue
            if self._is_shared_placement_detached(result, identity):
                continue
            detached_any = True
            existing = by_id.get(identity)
            if existing is not None:
                native = deepcopy(existing.get('native', {}))
                native['detach'] = True
                existing['native'] = native
            else:
                entry = {'note_id': identity, 'native': {'detach': True}}
                result.append(entry)
                by_id[identity] = entry
        if detached_any:
            return normalize_edits(result), True
        return edits, False

    def _notify_auto_detach(self):
        notice = tr('已自动独立此复用音符组并应用修改')
        self._studio_notice = notice
        if hasattr(self.parent(), 'pushToast'):
            self.parent().pushToast(notice, 'info')

    @Slot(str, str, 'QVariant', result=bool)
    def editNoteField(self, identity, key, value):
        from vwa.tuning.note_field_specs import SPECS, TOKENS
        if not self.project or self._editing_blocked:
            return False
        spec = SPECS.get((self.project.score_editor.format, key))
        if not spec:
            return False
        try:
            if hasattr(value, 'toVariant'):
                value = value.toVariant()
            if spec.value_type in ('number', 'integer', 'approx'):
                value = float(value)
                if value.is_integer():
                    value = int(value)
            elif spec.value_type in ('phones', 'bool') and isinstance(value, str):
                value = json.loads(value)
            if key == 'lyric_kind' and value in TOKENS:
                key = 'lyric'
            if key in ('onset', 'duration', 'pitch', 'lyric') and identity not in self.project.score_editor.shared_ids:
                return self._desktop_edit(identity, {key: value})
            native = deepcopy(self.project.note_patches.get(identity, {}).get('native', {}))
            patch = native.setdefault('patch', {})
            if key in ('vibrato.frequency_hz', 'vibrato.period_ms'):
                patch.pop('vibrato.period_ms' if key.endswith('hz') else 'vibrato.frequency_hz', None)
            patch[key] = value
            auto_detached = False
            if (identity in self.project.score_editor.shared_ids
                    and not self._is_shared_placement_detached(self.project.note_edits, identity)):
                native['detach'] = True
                auto_detached = True
            ok = self._desktop_edit(identity, {'native': native})
            if ok and auto_detached:
                self._notify_auto_detach()
            return ok
        except (TypeError, ValueError) as error:
            self._error(error)
            return False

    @Slot(str, result=bool)
    def detachSharedGroup(self, identity):
        if not self.project:
            return False
        native = dict(self.project.note_patches.get(identity, {}).get('native', {}), detach=True)
        return self._desktop_edit(identity, {'native': native})

    def _desktop_edit(self, identity, changes):
        from vwa.tuning.desktop_score import apply_native
        previous = self.project
        if self._editing_blocked or self._editor_block() or identity not in previous.score_editor.targets:
            return False
        try:
            edits = previous.score_editor.update(previous.note_edits, identity, changes)
            if tuple(edits) == previous.note_edits:
                return False

            def work(stop, send):
                strokes = self._rebase_pitch_strokes(previous, edits)
                if 'native' not in changes and edits:
                    apply_native(previous.score_editor, previous.snapshot.data, edits, validate_core=identity)
                return previous.with_edits(edits, strokes)

            def finish(project):
                if previous is not self.project:
                    return
                rows = project.rebase_regions(previous, self._regions) if changes.keys() & {'onset', 'duration'} else self._regions
                self._record_edit()
                self._selected_notes = (identity,)
                self._start, self._end = self._note_bounds(project, self._selected_notes)
                self._replace_edits(project, rows, '已更新乐谱。')
                self.selectionChanged.emit()

            if previous.snapshot.size > 1000000 or 'splices' in changes.get('native', {}):
                return self._command('editing', '正在更新乐谱…', work, finish)
            finish(work(None, None))
            return True
        except (ValueError, KeyError, TypeError, ArithmeticError, IndexError) as error:
            self._error(error)
            return False

    @Slot(str, float, float, result='QVariantList')
    def sparseAnchors(self, identity, left, right):
        from vwa.tuning.desktop_score import local_knots, pitch_lane
        lane = pitch_lane(self.project, identity) if self.project and identity else None
        return local_knots(lane, left, right) if lane else []

    @Slot(str, int, result=bool)
    def beginCurveGesture(self, identity, index):
        from vwa.tuning.desktop_score import pitch_lane
        self._curve_drag = None
        lane = pitch_lane(self.project, identity) if self.project and not self._editing_blocked else None
        if not lane or index < -1 or index >= len(lane[3]) // 2:
            return False
        self._curve_drag = (self.project, identity, index, lane)
        return True

    @Slot(float, float, result='QVariantList')
    def updateCurveGesturePreview(self, seconds, cents):
        from vwa.ui.quick_tuning_canvas import local_anchor_preview
        drag = getattr(self, '_curve_drag', None)
        if not drag or drag[0] is not self.project:
            return []
        return local_anchor_preview(drag[3], drag[2], seconds, cents)

    @Slot(float, float, result=bool)
    def commitCurveGesture(self, seconds, cents):
        drag = getattr(self, '_curve_drag', None)
        self._curve_drag = None
        return bool(drag and drag[0] is self.project and self.setSparseAnchor(drag[1], drag[2], seconds, cents))

    @Slot(str, int, float, float, result=bool)
    def setSparseAnchor(self, identity, index, seconds, cents):
        return self._splice(identity, index, seconds, cents)

    @Slot(str, float, float, result=bool)
    def insertSparseAnchor(self, identity, seconds, cents):
        return self._splice(identity, -1, seconds, cents)

    @Slot(str, int, result=bool)
    def deleteSparseAnchor(self, identity, index):
        return self._splice(identity, index, None, None)

    def _splice(self, identity, index, seconds, cents):
        from vwa.tuning.desktop_score import pitch_lane
        lane = pitch_lane(self.project, identity) if self.project else None
        if not lane or index < -1 or index >= len(lane[3]) // 2:
            return False
        clock, offset, mode, raw = lane
        if seconds is None and index < 0:
            return False
        if seconds is not None and not (math.isfinite(seconds) and math.isfinite(cents)):
            return False
        tick = round(clock.to_position(seconds) - offset) if seconds is not None else raw[2*index]
        old = raw[2*index] if index >= 0 else tick
        if index >= 0 and ((index and tick <= raw[2*index-2]) or
                           (2*index+2 < len(raw) and tick >= raw[2*index+2])):
            return False
        points = [] if seconds is None else [[tick, max(-1200, min(1200, cents))]]
        native = deepcopy(self.project.note_patches.get(identity, {}).get('native', {}))
        native.setdefault('splices', []).append([min(tick, old), max(tick, old)+1, points])
        return self._desktop_edit(identity, {'native': native})

    def _brush(self, recipe=None):
        if recipe is None:
            return {key: deepcopy(self._options.get(value, engine.DEFAULTS[value]))
                    for key, value in _REGION_BRUSH_FIELDS.items()}
        return {key: deepcopy(recipe.get(key, engine.DEFAULTS[option]))
                for key, option in _REGION_BRUSH_FIELDS.items()}

    def _region(self, identity):
        return next((row for row in self._regions if row['id'] == identity), None) if identity else None

    @Slot(str, str, 'QVariant')
    def setBrushValue(self, identity, field, value):
        if not self._can_edit_regions() or identity != self._selected_region:
            return
        current = self._region(identity)
        if identity and not current:
            return
        recipe = current['recipe'] if current else None
        brush = self._brush(recipe)
        if field in DETAIL_DEFAULTS:
            field, value = 'detail', {**brush['detail'], field: value}
        if field not in _REGION_BRUSH_FIELDS or field == 'style_recipe':
            return
        if brush[field] == value and not (field == 'preset' and brush['style_recipe']):
            return
        changes = {field: value}
        if field == 'preset':
            changes.update(detail=None, style_recipe=None)
        elif field == 'technique':
            if not style_catalog.is_technique(value):
                return
            changes['technique_pitch'] = style_catalog.technique_pitch_default(value)
        if not current:
            self._set_options({_REGION_BRUSH_FIELDS[key]: item for key, item in changes.items()},
                              invalidate_brush=True)
            return
        brush.update(changes)
        if (brush['preset'] == style_catalog.DEFAULT_STYLE_ID
                and brush['technique'] == style_catalog.DEFAULT_TECHNIQUE_ID and not brush['style_recipe']):
            self.removeRegion(identity)
            return
        try:
            replacement = {**current, 'recipe': region_settings([{**recipe, **brush}])[0]}
            rows = [replacement if row['id'] == identity else row for row in self._regions]
            self._commit_regions(rows, '已保存片段参数，可撤销。')
        except (ValueError, OSError) as error:
            self._error(error)

    def _can_edit_regions(self):
        return bool(self.project and not self._editing_blocked)

    def _editor_block(self):
        if not self.project:
            return '请先载入调音工程。'
        if self._draft_conflict:
            return '请先处理草稿冲突。'
        return ''

    def _score_block(self):
        if reason := self._editor_block():
            return reason
        if self.project.project.get('format') not in SCORE_EDIT_FORMATS:
            return SCORE_EDIT_UNSUPPORTED
        active = self.project.tracks.get(self._active, {})
        if active.get('index') not in self.project.score_editor.editable_tracks:
            return active.get('reason') or '这条轨道没有可编辑的原生音符。'
        return ''

    def _pitch_block(self):
        if reason := self._editor_block():
            return reason
        if self.project.project.get('format') not in DRAW_FORMATS:
            return DRAW_UNSUPPORTED
        active = self.project.tracks.get(self._active, {})
        if active.get('index') not in self.project.pitch_layer.tracks:
            return '这条轨道没有可手绘的音高。'
        return ''

    @Slot(bool)
    def setNoteTool(self, enabled):
        if not self._editing_blocked:
            if enabled:
                self._ensure_preserve_for_edit()
            if not enabled or not self._score_block():
                self._set_score_tool('note' if enabled else 'style')

    @Slot(str)
    def setPitchTool(self, kind):
        if not self._editing_blocked:
            if kind in ('draw', 'erase'):
                self._ensure_preserve_for_edit()
            if kind == 'style' or (kind in ('draw', 'erase') and not self._pitch_block()):
                self._set_score_tool(kind)

    def _set_score_tool(self, kind):
        if kind != self._score_tool:
            self._score_tool = kind
            self.changed.emit()

    @Slot(str, str, 'QVariantList', result=bool)
    def paintExpression(self, channel, tool, points):
        if not self._can_edit_regions() or self._active not in self.project.tracks:
            return False
        try:
            track = self.project.tracks[self._active]['index']
            snapshot = workflow.read_source(self.project.project['path'])
            if snapshot.sha256 != self.project.sha256:
                raise ValueError('原工程已更改，请刷新同步。')
            gestures = workflow.normalize_expression_gestures([
                *self._expression_gestures, {'track': track, 'channel': channel, 'tool': tool, 'points': points},
            ])
            before = workflow.paint_studio_expression(snapshot.data, snapshot.format, self._expression_gestures)
            after = workflow.paint_studio_expression(snapshot.data, snapshot.format, gestures)
            if before == after:
                raise ValueError('这段没有可编辑的曲线，或没有可擦除的手绘。')
            self._record_edit()
            self._change_toast('表现力曲线', len(self._expression_gestures), len(gestures))
            self._expression_gestures = gestures
            try:
                self._studio_expression = workflow.studio_expression(after, snapshot.format, track)
                self.studioCurvesChanged.emit()
            except (OSError, ValueError):
                pass
            self._dirty_draft(keep_style=True)
            return True
        except (OSError, ValueError) as error:
            self._studio_notice = tr(str(error))
            self.changed.emit()
            return False

    @Slot(result=bool)
    @Slot(float, result=bool)
    @Slot(float, int, result=bool)
    def decimateActivePitchCurve(self, tolerance_cents=8.0, max_points_per_note=12):
        """Thin dense active-track pitch curves (manual strokes and/or native SVP pitchDelta) undoably."""
        if not self.project or self._editing_blocked or self._active not in self.project.tracks:
            return False
        tol = float(tolerance_cents)
        max_pts = int(max_points_per_note)
        if not math.isfinite(tol) or tol < 0 or max_pts < 2:
            self._error(ValueError('抽稀容差或每音符点数上限无效。'))
            return False
        from vwa.tuning.curve_fit import decimate_pairs

        project = self.project
        track_id = self._active
        track_index = project.tracks[track_id]['index']
        strokes_reduced = 0
        new_strokes = list(project.pitch_strokes)
        if new_strokes:
            updated_strokes = []
            for row in new_strokes:
                note = project.notes.get(row['note_id'])
                pts = row.get('points') or []
                if note and note.get('trackId') == track_id and len(pts) >= 3:
                    pairs = [(int(p[0]), float(p[1])) for p in pts]
                    kept, _ = decimate_pairs(
                        pairs,
                        pairs[0][0],
                        pairs[-1][0] + 1,
                        'linear',
                        {
                            'channel': 'pitchDelta',
                            'tolerance': tol,
                            'max_points_per_note': max_pts,
                            'enforce_budget': True,
                        },
                    )
                    if 2 <= len(kept) < len(pairs):
                        strokes_reduced += len(pairs) - len(kept)
                        row = {**row, 'points': [[int(x), int(round(y))] for x, y in kept]}
                updated_strokes.append(row)
            new_strokes = updated_strokes

        native_reduced = 0
        new_edits = project.note_edits
        native_preview = getattr(project, 'native_preview', None)
        fmt = str((project.project or {}).get('format') or '')
        editor = project.score_editor
        if fmt == 'svp' and editor is not None and not self._editor_block():
            from vwa.tuning.desktop_score import apply_native, pitch_lane
            anchor_id = next(
                (
                    nid for nid, note in project.notes.items()
                    if note.get('trackId') == track_id
                    and nid in editor.targets
                    and nid not in editor.shared_ids
                    and nid not in editor.locked_ids
                ),
                None,
            )
            if anchor_id is not None:
                lane = pitch_lane(project, anchor_id)
                if lane is not None and len(lane[3]) >= 6:
                    _clock, _offset, mode, raw = lane
                    pairs = [(int(raw[i]), float(raw[i + 1])) for i in range(0, len(raw), 2)]
                    target = editor.targets[anchor_id]
                    group_path = target.path[:-2]
                    note_spans = [
                        (t.old['onset'], t.old['onset'] + t.old['duration'])
                        for t in editor.targets.values()
                        if t.track == track_index and t.path[:-2] == group_path
                    ]
                    fit_mode = mode if mode in ('linear', 'cosine', 'cubic') else 'linear'
                    kept, _ = decimate_pairs(
                        pairs,
                        pairs[0][0],
                        pairs[-1][0] + 1,
                        fit_mode,
                        {
                            'channel': 'pitchDelta',
                            'tolerance': tol,
                            'max_points_per_note': max_pts,
                            'note_spans': note_spans,
                            'enforce_budget': True,
                        },
                    )
                    if len(kept) < len(pairs):
                        kept_times = {x for x, _ in kept}
                        splices = []
                        run_start = run_end = None
                        for x, _ in pairs:
                            if x not in kept_times:
                                if run_start is None:
                                    run_start = run_end = x
                                else:
                                    run_end = x
                            elif run_start is not None:
                                splices.append([run_start, run_end + 1, []])
                                run_start = run_end = None
                        if run_start is not None:
                            splices.append([run_start, run_end + 1, []])
                        if splices:
                            native = deepcopy(project.note_patches.get(anchor_id, {}).get('native', {}))
                            native.setdefault('splices', []).extend(splices)
                            try:
                                candidate_edits = editor.update(project.note_edits, anchor_id, {'native': native})
                                candidate_native = apply_native(editor, project.snapshot.data, candidate_edits, review=False)
                                new_edits = candidate_edits
                                native_preview = candidate_native
                                native_reduced = len(pairs) - len(kept)
                            except (ValueError, KeyError, TypeError, ArithmeticError, IndexError) as error:
                                if strokes_reduced == 0:
                                    self._error(error)
                                    return False

        total_reduced = strokes_reduced + native_reduced
        if total_reduced <= 0:
            self._studio_notice = tr('当前音高曲线已足够简洁，无需抽稀。')
            self.changed.emit()
            return False

        notice = tr('已稀疏化音高曲线（减少 {0} 个冗余控制点），可撤销。').replace('{0}', str(total_reduced))
        updated = project.with_edits(new_edits, tuple(new_strokes) if strokes_reduced else project.pitch_strokes)
        if native_reduced and native_preview is not None:
            updated.native_preview = native_preview
        self._record_edit()
        self._studio_notice = notice
        self._replace_edits(updated, self._regions, notice)
        self.studioCurvesChanged.emit()
        return True

    @Slot(str, str, 'QVariantList', result=bool)
    def editPitchStroke(self, identity, kind, samples):
        return self._apply_pitch(identity, lambda project, _note: project.pitch_layer.gesture(
            project.pitch_strokes, project.note_patches, identity, kind, samples, normalize=None),
            '已保存手绘音高，可撤销。' if kind == 'draw' else '已擦除手绘，原曲线和风格保留。')

    @Slot(str, str, 'QVariantList', result=bool)
    def brushPitchAbsolute(self, track, kind, samples):
        """Apply a continuous piano-roll pitch stroke across one or more notes in one undo step."""
        if self._editing_blocked or not track or track != self._active or not samples:
            return False
        self.deferInteractiveWork()
        try:
            self._ensure_preserve_for_edit()
            if reason := self._pitch_block():
                raise ValueError(reason)
            project = self.project
            visible = sorted((n for n in self._notes if n['trackId'] == track), key=lambda r: r['start'])
            if not visible:
                return False
            strokes = project.pitch_layer.brush_continuous(
                project.pitch_strokes, project.note_patches, visible, kind, samples, absolute_pitch=True)
            notice = '已保存跨音符手绘音高，可撤销。' if kind == 'draw' else '已擦除手绘，原曲线和风格保留。'
            self._commit_pitch(strokes, notice)
            return True
        except (ValueError, ArithmeticError) as error:
            self._error(error)
            return False

    @Slot(str, str, 'QVariantList', result=bool)
    def brushPitch(self, track, kind, samples):
        if self._editing_blocked or not track or track != self._active:
            return False
        self.deferInteractiveWork()
        try:
            self._ensure_preserve_for_edit()
            if reason := self._pitch_block():
                raise ValueError(reason)
            project = self.project
            visible = [note for note in self._notes if note['trackId'] == track]
            strokes = project.pitch_layer.brush(project.pitch_strokes, project.note_patches,
                                                visible, kind, samples, normalize=None)
            notice = '已保存音高曲线，可撤销。' if kind == 'draw' else '已擦除手绘，原曲线和风格保留。'
            self._commit_pitch(strokes, notice)
            return True
        except (ValueError, ArithmeticError) as error:
            self._error(error)
            return False

    def _apply_pitch(self, identity, operation, notice):
        if self._editing_blocked:
            return False
        self.deferInteractiveWork()
        try:
            self._ensure_preserve_for_edit()
            if reason := self._pitch_block():
                raise ValueError(reason)
            note = self.project.notes.get(identity)
            if not note or note['trackId'] != self._active:
                raise ValueError('请在当前轨道选择要修改的音符。')
            self._commit_pitch(operation(self.project, note), notice)
            return True
        except (ValueError, ArithmeticError) as error:
            self._remember_edit_issue(identity, error)
            self._error(error)
            return False

    def _commit_pitch(self, strokes, notice):
        touched_ids = [row['note_id'] for row in strokes if row.get('note_id')]
        note_edits, auto_detached = self._ensure_shared_detached(self.project.note_edits, touched_ids)
        project = self.project.with_edits(note_edits, strokes)
        if project is not self.project:
            had_issue = self._edit_issue is not None
            self._edit_issue = None
            if had_issue:
                self.editingIssuesChanged.emit()
            self._record_edit()
            self._replace_edits(project, self._regions, notice)
            if auto_detached:
                self._notify_auto_detach()

    @Slot(str, float, float, float, float, result=bool)
    def drawPitchLine(self, identity, first, first_cents, last, last_cents):
        def apply(project, note):
            if not all(math.isfinite(t) and note['start'] <= t <= note['end'] for t in (first, last)):
                raise ValueError('手绘直线需要留在同一个音符内。')
            return project.pitch_layer.gesture(project.pitch_strokes, project.note_patches, identity,
                                                'draw', [[first, first_cents], [last, last_cents]], normalize=None)

        return self._apply_pitch(identity, apply, '已保存音高直线，可撤销。')

    @Slot(str, float, int, float, float, result=bool)
    def editPitchNode(self, identity, span_start, index, seconds, cents):
        def apply(project, note):
            if not math.isfinite(seconds) or not note['start'] <= seconds <= note['end']:
                raise ValueError('音高节点需要留在原音符内。')
            return project.pitch_layer.edit_node(project.pitch_strokes, project.note_patches, identity,
                                                  span_start, index, seconds, cents, normalize=None)

        return self._apply_pitch(identity, apply, '已保存音高节点，可撤销。')

    @Slot(str, float, int, result=bool)
    def removePitchNode(self, identity, span_start, index):
        return self._apply_pitch(identity, lambda project, _note: project.pitch_layer.remove_node(
            project.pitch_strokes, identity, span_start, index, normalize=None), '已删除音高节点，可撤销。')

    def _editable_note(self, identity):
        if self._editing_blocked:
            return None
        self._ensure_preserve_for_edit()
        if reason := self._score_block():
            raise ValueError(reason)
        note = self.project.notes.get(identity)
        if not note or note['trackId'] != self._active:
            raise ValueError('请在当前轨道选择要修改的音符。')
        return note

    @Slot(str, str, float, result=bool)
    def editNoteDetail(self, identity, field, value):
        try:
            if not self._editable_note(identity) or self._selected_notes != (identity,):
                return False
            if field not in DETAILS:
                raise ValueError('所选音符没有此原生参数，或该参数受保护。')
            return self._commit_note(identity, {field: value}, '音符参数已更新，可撤销。')
        except ValueError as error:
            self._remember_edit_issue(identity, error)
            self._error(error)
            return False

    @Slot(str, str, result=bool)
    def editNotePronunciation(self, identity, value):
        try:
            if not self._editable_note(identity):
                return False
            target = self.project.score_editor.targets.get(identity)
            if not target or 'pronunciation' not in target.fields:
                raise ValueError('这个音符的发音只能查看。')
            return self._commit_note(identity, {'pronunciation': value}, '发音已更新，可撤销。')
        except ValueError as error:
            self._error(error)
            return False

    @Slot(str, str, result=bool)
    def editNoteLyric(self, identity, lyric):
        try:
            note = self._editable_note(identity)
            if not note:
                return False
            if note['lyricReason']:
                raise ValueError(note['lyricReason'])
            return self._commit_note(identity, {'lyric': lyric}, '歌词已更新，可撤销。')
        except ValueError as error:
            self._remember_edit_issue(identity, error)
            self._error(error)
            return False

    @Slot(result='QVariantMap')
    def editingIssues(self):
        if not self.project:
            return {'rows': [], 'truncated': False}
        rows, truncated = self.project.editing_issues(self._active)
        if self._edit_issue and self._edit_issue[0] is self.project:
            _, identity, reason = self._edit_issue
            note = self.project.notes.get(identity)
            if note and note['trackId'] == self._active:
                rows.insert(0, {**note, 'reason': reason})
        return {'rows': [{**row, 'reason': tr(row['reason'])} for row in rows], 'truncated': truncated}

    def _note_gesture(self, identity, action, seconds, pitch, horizontal, push_neighbors=False):
        if self._score_tool != 'note':
            return None
        note = self._editable_note(identity)
        if not note:
            return None
        if (horizontal or action in ('resize', 'resize_left')) and note['timingReason']:
            raise ValueError(note['timingReason'])
        if action == 'move' and pitch != note['pitch'] and note['pitchReason']:
            raise ValueError(note['pitchReason'])
        selected = self._selected_notes if identity in self._selected_notes else (identity,)
        return self.project.score_editor.gesture_selection(self.project.note_patches, selected, identity,
                                                           action, seconds, pitch, horizontal,
                                                           push_neighbors, edits=self.project.note_edits)

    @Slot(str, str, float, int, bool, result='QVariantMap')
    @Slot(str, str, float, int, bool, bool, result='QVariantMap')
    def previewNoteGeometry(self, identity, action, seconds, pitch, horizontal, push_neighbors=False):
        try:
            self.deferInteractiveWork()
            changes = self._note_gesture(identity, action, seconds, pitch, horizontal, push_neighbors)
            if changes is not None:
                notes = [{'id': note, **self.project.score_editor.geometry(note, self.project.note_patches.get(note, {}), change)}
                         for note, change in changes.items()]
                from vwa.tuning.curve_follow import follow_expression, follow_plot, note_transforms
                self._ghost_transforms = note_transforms(self.project.notes,
                                                        {**self.project.notes, **{n['id']: n for n in notes}})
                self._ghost_plot = follow_plot(self._studio_plot, self._ghost_transforms)
                active = {i: m for i, m in self._ghost_transforms.items()
                          if self.project.notes[i]['trackId'] == self._active}
                self._ghost_expression = follow_expression(self._studio_expression, active)
                self._bump_gpu_curves()
                return {'notes': notes}
        except (ValueError, ArithmeticError) as error:
            return {'reason': tr(str(error))}
        return {}

    @Slot()
    def clearNoteGhost(self):
        if self._ghost_transforms:
            self._ghost_transforms = {}
            self._ghost_plot = self._ghost_expression = None
            self._bump_gpu_curves()

    @Slot(str, str, float, int, bool, result=bool)
    @Slot(str, str, float, int, bool, bool, result=bool)
    def editNoteGeometry(self, identity, action, seconds, pitch, horizontal, push_neighbors=False):
        try:
            self._curve_interaction_end = 0.0
            changes = self._note_gesture(identity, action, seconds, pitch, horizontal, push_neighbors)
            return changes is not None and self._commit_notes(changes, '音符已更新，可撤销。')
        except (ValueError, ArithmeticError) as error:
            self._remember_edit_issue(identity, error)
            self._error(error)
            return False
        finally:
            self.clearNoteGhost()

    @Slot(str, int, result='QVariantMap')
    def nextEditableLyric(self, identity, direction):
        if not self._editing_blocked and not self._score_block():
            next_note = self.project.next_note(identity, direction)
            if next_note and next_note['trackId'] == self._active:
                return next_note
        return {}

    def _default_insert_lyric(self):
        if self.project:
            for note in self.project.notes.values():
                if note.get('trackId') == self._active:
                    lyric = str(note.get('lyric') or '').strip()
                    if any('\u4e00' <= ch <= '\u9fff' for ch in lyric):
                        return '啦'
        return 'a'

    def _rebase_pitch_strokes(self, previous, edits):
        """Clip or drop manual pitch strokes when their parent notes resize, split, or delete."""
        strokes = previous.pitch_strokes
        if not strokes:
            return strokes
        from vwa.tuning.tuning_pitch_layer import _clip_points
        projected = previous.with_edits(edits, ())
        layer = projected.pitch_layer
        rebased = []
        changed = False
        for row in strokes:
            identity = row['note_id']
            old_note = previous.notes.get(identity)
            new_note = projected.notes.get(identity)
            if old_note == new_note:
                rebased.append(row)
                continue
            changed = True
            candidates = ([new_note] if new_note else []) + [
                note for key, note in projected.notes.items() if key not in previous.notes
                and note['trackId'] == old_note['trackId'] and old_note['start'] < note['start'] < old_note['end']]
            old_basis = previous.pitch_layer._basis(identity, previous.note_patches.get(identity, {}))
            for note in candidates:
                key = note['id']
                try:
                    basis = layer._basis(key, projected.note_patches.get(key, {}))
                except (ValueError, KeyError, TypeError):
                    continue
                same_length = abs((note['end'] - note['start']) - (old_note['end'] - old_note['start'])) < 1e-9
                shift = 0 if key == identity and same_length else round((old_basis[2] - basis[2]) / basis[0].step)
                points = [[x + shift, y] for x, y in row['points']]
                left, right = max(points[0][0], basis[-2]), min(points[-1][0], basis[-1])
                clipped = _clip_points(points, left, right)
                if clipped and len(clipped) >= 2:
                    rebased.append({'note_id': key, 'points': clipped})
        return tuple(rebased) if changed else strokes

    def _commit_structural_edits(self, edits, notice, *, selected=None):
        previous = self.project
        touched_ids = [row['note_id'] for row in edits if 'note_id' in row]
        edits, auto_detached = self._ensure_shared_detached(edits, touched_ids)
        normalized = normalize_edits(edits)
        strokes = self._rebase_pitch_strokes(previous, normalized)
        project = self._review_project(previous, normalized, strokes=strokes)
        rows = project.rebase_regions(previous, self._regions)
        self._record_edit()
        if selected is None:
            self._selected_notes = tuple(i for i in self._selected_notes if i in project.notes)
        else:
            self._selected_notes = tuple(i for i in selected if i in project.notes)
        self._selected_region = ''
        if self._selected_notes:
            self._start, self._end = self._note_bounds(project, self._selected_notes)
        else:
            self._start = self._end = 0.0
        self._replace_edits(project, rows, notice)
        if auto_detached:
            self._notify_auto_detach()
        return True

    @Slot(result=bool)
    def deleteSelectedNotes(self):
        if not self.project or self._editing_blocked or not self._selected_notes:
            return False
        try:
            if reason := self._score_block():
                raise ValueError(reason)
            targets = {i for i in self._selected_notes if i in self.project.notes}
            if not targets:
                return False
            # Newly inserted notes are removed directly; native notes get a deleted tombstone.
            remaining_edits = [
                row for row in self.project.note_edits
                if row.get('note_id') not in targets and row.get('insert_id') not in targets
            ]
            inserted = {row['insert_id'] for row in self.project.note_edits if row.get('op') == 'insert'}
            if self.project.score_editor.allow_curve_edits:
                flattened = self.project.score_editor._flatten_splits(self.project.note_edits)
                inserted.update(row['insert_id'] for row in flattened if row.get('op') == 'insert')
                remaining_edits = [row for row in flattened
                                   if row.get('note_id', row.get('insert_id')) not in targets]
            native_targets = targets - inserted
            edits = remaining_edits + [{'note_id': i, 'deleted': True} for i in sorted(native_targets)]
            return self._commit_structural_edits(edits, '已删除所选音符，可撤销。', selected=())
        except (ValueError, KeyError, TypeError) as error:
            self._remember_edit_issue(self._selected_notes[0], error)
            self._error(error)
            return False

    @Slot(str, float, result=bool)
    def splitNoteAt(self, identity, seconds=-1.0):
        if not self.project or self._editing_blocked or identity not in self.project.notes:
            return False
        try:
            if reason := self._score_block():
                raise ValueError(reason)
            editor = self.project.score_editor
            note = self.project.notes[identity]
            target = editor.targets.get(identity)
            if target is None:
                raise ValueError('所选音符不能拆分。')
            if not editor.allow_curve_edits and self.project.note_patches.get(identity, {}).get('split'):
                raise ValueError('请先撤销此音符已有的拆分。')
            split_sec = float(seconds) if (math.isfinite(seconds) and note['start'] < seconds < note['end']) else (
                (note['start'] + note['end']) * 0.5
            )
            onset = round((editor.clock.to_position(split_sec) - target.offset) / target.step)
            edits = editor.update(self.project.note_edits, identity, {'split': {'onset': onset, 'pitch': self._phrases.target_pitch(split_sec, note['end'], note['pitch'])}})
            return self._commit_structural_edits(edits, '已拆分音符，可撤销。', selected=(identity,))
        except (ValueError, KeyError, TypeError) as error:
            self._remember_edit_issue(identity, error)
            self._error(error)
            return False

    @Slot(result=bool)
    def mergeSelectedNotes(self):
        if not self.project or self._editing_blocked or len(self._selected_notes) < 2:
            return False
        try:
            if reason := self._score_block():
                raise ValueError(reason)
            ordered = sorted(
                (self.project.notes[i] for i in self._selected_notes if i in self.project.notes),
                key=lambda row: (row['start'], row['end']),
            )
            if len(ordered) < 2:
                return False
            head = ordered[0]['id']
            edits = list(self.project.note_edits)
            editor = self.project.score_editor
            for partner in ordered[1:]:
                edits = plan_merge_notes(editor, head, partner['id'], edits)
            return self._commit_structural_edits(edits, '已合并所选音符，可撤销。', selected=(head,))
        except (ValueError, KeyError, TypeError) as error:
            self._remember_edit_issue(self._selected_notes[0], error)
            self._error(error)
            return False

    @Slot(float, float, int, result=bool)
    def insertNoteAt(self, start_sec, end_sec, pitch):
        if not self.project or self._editing_blocked or not self._active:
            return False
        try:
            if reason := self._score_block():
                raise ValueError(reason)
            editor = self.project.score_editor
            track_index = self.project.tracks[self._active]['index']
            parts = [(part_key, part) for (trk, part_key), part in editor.parts.items() if trk == track_index]
            if not parts:
                raise ValueError('当前轨道没有可写入的片段。')
            start_pos = editor.clock.to_position(float(start_sec))
            end_pos = editor.clock.to_position(max(float(end_sec), float(start_sec) + 0.05))
            # Pick the part containing start_pos, or fallback to the first part.
            chosen_key, chosen_part = parts[0]
            for pk, part in parts:
                place, _, step, minimum, _, _ = part
                if start_pos >= place.offset + minimum * step:
                    chosen_key, chosen_part = pk, part
            place, _, step, minimum, maximum, _ = chosen_part
            min_global = (place.offset + minimum * step + step - 1) // step
            onset = max(min_global, round(start_pos / step))
            duration = max(1, round((end_pos - start_pos) / step))
            # Fit a double-click's default length into the actual free gap.
            next_start = min((round(editor.clock.to_position(n['start']) / step)
                              for n in self.project.notes.values()
                              if n['trackId'] == self._active and n['start'] >= float(start_sec)),
                             default=(place.offset + maximum * step) // step)
            duration = min(duration, next_start - onset)
            if duration <= 0:
                raise ValueError(tr('这里没有足够的空隙。'))
            pitch = self._phrases.target_pitch(start_sec, min(end_sec, editor.clock.to_seconds((onset + duration) * step)), pitch)
            insert_id = 'ins_' + uuid4().hex[:16]
            row = {
                'op': 'insert',
                'insert_id': insert_id,
                'track_index': track_index,
                'onset': onset,
                'duration': duration,
                'pitch': max(0, min(127, int(pitch))),
                'lyric': self._default_insert_lyric(),
            }
            if chosen_key != 'main':
                row['part_key'] = str(chosen_key)
            edits = [*self.project.note_edits, row]
            ok = self._commit_structural_edits(edits, '已新建音符，可撤销。', selected=(insert_id,))
            if ok:
                self.playPianoNote(row['pitch'], True)
            return ok
        except (ValueError, KeyError, TypeError, StopIteration) as error:
            self._error(error)
            return False

    @Slot(result=bool)
    def selectAllNotes(self):
        if not self.project or self.worker.kind or not self._active:
            return False
        ids = [n['id'] for n in self.project.notes.values() if n.get('trackId') == self._active]
        if not ids:
            return False
        self.selectNotes(ids)
        return True

    @Slot(int, result=bool)
    def transposeSelectedNotes(self, semitones):
        if not self.project or self._editing_blocked or not self._selected_notes or not semitones:
            return False
        delta = int(semitones)
        try:
            self._ensure_preserve_for_edit()
            if reason := self._score_block():
                raise ValueError(reason)
            editor = self.project.score_editor
            changes = {}
            skipped_locked = 0
            audition_pitch = None
            for nid in self._selected_notes:
                note = self.project.notes.get(nid)
                if not note or note.get('trackId') != self._active:
                    continue
                if (nid in editor.locked_ids
                        or 'pitch' in editor.field_locks.get(nid, ())
                        or note.get('pitchReason')):
                    skipped_locked += 1
                    continue
                old_pitch = int(note['pitch'])
                new_pitch = max(0, min(127, old_pitch + delta))
                if new_pitch != old_pitch:
                    changes[nid] = {'pitch': new_pitch}
                    audition_pitch = new_pitch
            if not changes:
                if skipped_locked:
                    self._studio_notice = tr('所选音符已锁定或受保护，未执行移调。')
                    self.changed.emit()
                return False
            notice = (
                tr('已移调 {0} 个音符（{1} 半音），可撤销。').replace('{0}', str(len(changes))).replace(
                    '{1}', f'+{delta}' if delta > 0 else str(delta)
                )
                if len(changes) > 1 else '音符已更新，可撤销。'
            )
            ok = self._commit_notes(changes, notice, preserve_selection=True)
            if ok and audition_pitch is not None:
                self.playPianoNote(audition_pitch, True)
            return ok
        except (ValueError, KeyError, TypeError, ArithmeticError) as error:
            self._remember_edit_issue(self._selected_notes[-1], error)
            self._error(error)
            return False

    @Slot(result=bool)
    def duplicateSelectedNotes(self):
        """Duplicate selected note(s) immediately after the selection end without overlap (undoable)."""
        if not self.project or self._editing_blocked or not self._selected_notes:
            return False
        try:
            self._ensure_preserve_for_edit()
            if reason := self._score_block():
                raise ValueError(reason)
            editor = self.project.score_editor
            track_id = self._active
            track_index = self.project.tracks[track_id]['index']
            selected = sorted(
                (self.project.notes[i] for i in self._selected_notes
                 if i in self.project.notes and self.project.notes[i].get('trackId') == track_id),
                key=lambda row: (row['start'], row['end'], row['id']),
            )
            if not selected:
                return False
            parts = [(pk, part) for (trk, pk), part in editor.parts.items() if trk == track_index]
            if not parts:
                raise ValueError('当前轨道没有可写入的片段。')
            projected = editor.projected(list(self.project.note_edits))
            row_by_id = {row['note_id']: row for row in projected.get('notes', ())}
            first_row = row_by_id.get(selected[0]['id'])
            chosen_key, chosen_part = parts[0]
            if first_row:
                pref_key = first_row.get('group_placement', 'main')
                for pk, part in parts:
                    if pk == pref_key:
                        chosen_key, chosen_part = pk, part
                        break
            place, _, step, minimum, maximum, _ = chosen_part
            min_global = (place.offset + minimum * step + step - 1) // step
            max_global = (place.offset + maximum * step) // step

            sel_spans = []
            for note in selected:
                r = row_by_id.get(note['id'])
                if r is not None:
                    onset_u = int(r['project_onset_tick']) // step
                    dur_u = max(1, int(r['duration_tick']) // step)
                else:
                    onset_u = max(min_global, round(editor.clock.to_position(note['start']) / step))
                    dur_u = max(1, round((editor.clock.to_position(note['end']) - editor.clock.to_position(note['start'])) / step))
                sel_spans.append((note, onset_u, dur_u))

            sel_start_u = min(onset_u for _, onset_u, _ in sel_spans)
            sel_end_u = max(onset_u + dur_u for _, onset_u, dur_u in sel_spans)
            block_len_u = max(1, sel_end_u - sel_start_u)

            # Collect existing occupied intervals on this track after sel_end_u to avoid overlap.
            occupied = sorted(
                (int(r['project_onset_tick']) // step,
                 (int(r['project_onset_tick']) + int(r['duration_tick'])) // step)
                for r in projected.get('notes', ())
                if r.get('track_index') == track_index
            )
            candidate_start = sel_end_u
            for occ_start, occ_end in occupied:
                if occ_end <= candidate_start:
                    continue
                if candidate_start + block_len_u <= occ_start:
                    break
                candidate_start = max(candidate_start, occ_end)

            shift_u = candidate_start - sel_start_u
            if candidate_start + block_len_u > max_global and editor.format not in ('ustx', 'vpr'):
                raise ValueError('当前片段末尾没有足够空间复制音符。')

            new_rows = []
            new_ids = []
            for note, onset_u, dur_u in sel_spans:
                insert_id = 'ins_' + uuid4().hex[:16]
                lyric = str(note.get('lyric') or '').strip() or self._default_insert_lyric()
                row = {
                    'op': 'insert',
                    'insert_id': insert_id,
                    'track_index': track_index,
                    'onset': onset_u + shift_u,
                    'duration': dur_u,
                    'pitch': max(0, min(127, int(note['pitch']))),
                    'lyric': lyric,
                }
                if chosen_key != 'main':
                    row['part_key'] = str(chosen_key)
                new_rows.append(row)
                new_ids.append(insert_id)

            edits = [*self.project.note_edits, *new_rows]
            notice = (
                tr('已复制 {0} 个音符副本，可撤销。').replace('{0}', str(len(new_ids)))
                if len(new_ids) > 1 else '已复制音符副本，可撤销。'
            )
            return self._commit_structural_edits(edits, notice, selected=tuple(new_ids))
        except (ValueError, KeyError, TypeError, StopIteration) as error:
            self._error(error)
            return False

    def _effective_locked_notes(self):
        native = getattr(self, '_native_locked_notes', frozenset())
        locked = getattr(self, '_user_locked_notes', frozenset())
        unlocked = getattr(self, '_user_unlocked_notes', frozenset())
        return (native - unlocked) | locked

    def _sync_note_locks(self):
        if not self.project or not self.project.score_editor:
            return
        from vwa.tuning.tuning_score_edits import TIMING
        editor = self.project.score_editor
        effective = self._effective_locked_notes()
        editor.locked_ids.clear()
        editor.locked_ids.update(effective)
        for nid, note in self.project.notes.items():
            is_locked = nid in effective
            note['locked'] = is_locked
            if is_locked:
                note['timingReason'] = TIMING
                note['pitchReason'] = TIMING
                note['lyricReason'] = TIMING
            else:
                caps = editor.capabilities(nid)
                # If unlocked from a native lock, clear the lock reason cleanly.
                if nid in getattr(self, '_user_unlocked_notes', frozenset()):
                    note['timingReason'] = ''
                    note['pitchReason'] = ''
                    note['lyricReason'] = ''
                else:
                    note['timingReason'] = caps['timingReason']
                    note['pitchReason'] = caps['pitchReason']
                    note['lyricReason'] = caps['lyricReason']

    @Slot(result=bool)
    def toggleLockSelectedNotes(self):
        """Toggle explicit lock on selected notes for SVP/USTX/ACEP (verified with ScoreEditEngine, undoable)."""
        if not self.project or self._editing_blocked or not self._selected_notes:
            return False
        fmt = str((self.project.project or {}).get('format') or '')
        if fmt not in ('svp', 'ustx', 'acep'):
            self._studio_notice = tr('当前工程格式暂不支持音符锁定。')
            self.changed.emit()
            return False
        if reason := self._editor_block():
            self._error(ValueError(reason))
            return False

        target_ids = tuple(
            nid for nid in self._selected_notes
            if nid in self.project.notes and self.project.notes[nid].get('trackId') == self._active
        )
        if not target_ids:
            return False

        effective = self._effective_locked_notes()
        target_locked = not all(nid in effective for nid in target_ids)

        # Verify native set_lock support through ScoreEditEngine on native targets.
        editor = self.project.score_editor
        native_targets = [nid for nid in target_ids if nid in editor.targets and not nid.startswith('ins_')]
        if native_targets:
            from vwa.formats.edit_bindings import extract_editable_score
            from vwa.tuning.edit_plan import EditOperation, EditPlan
            from vwa.tuning.score_edit_engine import ScoreEditEngine
            base_data = getattr(self.project, 'native_preview', self.project.snapshot.data)
            score_ir = extract_editable_score(base_data, fmt)
            by_path = {}
            for ir_note in score_ir.notes.values():
                p = ir_note.binding.native_path
                by_path.setdefault(p[1:] if p[:1] == ('xml',) else p, []).append(ir_note)
            ir_ids = []
            for nid in native_targets:
                choices = by_path.get(editor.targets[nid].path, [])
                if len(choices) == 1:
                    ir_ids.append(choices[0].note_id)
            if ir_ids:
                receipt = ScoreEditEngine.apply(
                    base_data,
                    fmt,
                    EditPlan((EditOperation('set_lock', {'note_ids': ir_ids, 'locked': target_locked}),)),
                )
                if not receipt.ok:
                    self._error(ValueError(tr('无法切换音符锁定状态。')))
                    return False

        self._record_edit()
        target_set = frozenset(target_ids)
        if target_locked:
            self._user_locked_notes = self._user_locked_notes | target_set
            self._user_unlocked_notes = self._user_unlocked_notes - target_set
        else:
            self._user_locked_notes = self._user_locked_notes - target_set
            self._user_unlocked_notes = self._user_unlocked_notes | target_set
        self._sync_note_locks()
        notice = (
            tr('已锁定 {0} 个音符，可撤销。').replace('{0}', str(len(target_ids)))
            if target_locked else
            tr('已解锁 {0} 个音符，可撤销。').replace('{0}', str(len(target_ids)))
        )
        self.state, self.message = 'ready', notice
        self._studio_notice = notice
        self._update_notes(schedule_curves=False)
        self.editingIssuesChanged.emit()
        self.selectionChanged.emit()
        self.changed.emit()
        return True

    @Slot(int, result=bool)
    def nudgeSelectedNotes(self, direction):
        if not self.project or self._editing_blocked or not self._selected_notes or not direction:
            return False
        primary = self._selected_notes[-1]
        note = self.project.notes.get(primary)
        if not note:
            return False
        clock = self.project.score_editor.clock
        division = self._view_preferences.get('beat_division') or 16
        step_sec = 0.05
        if self._view_preferences.get('snap') and division > 0 and clock is not None:
            pos = clock.to_position(note['start'])
            grid = max(1, round(clock.quarter * 4 / division)) if hasattr(clock, 'quarter') else None
            if grid:
                step_sec = max(0.01, abs(clock.to_seconds(pos + grid) - note['start']))
            else:
                step_sec = 0.0625
        next_start = max(self.project.minimum, note['start'] + int(direction) * step_sec)
        return self.editNoteGeometry(primary, 'move', next_start, note['pitch'], True)

    @Slot(result='QVariantMap')
    def selectedNoteSummary(self):
        if not self.project or not self._selected_notes:
            return {'count': 0}
        notes = [self.project.notes[i] for i in self._selected_notes if i in self.project.notes]
        if not notes:
            return {'count': 0}
        pitches = [int(n['pitch']) for n in notes]
        selected_set = {n['id'] for n in notes}
        has_curve = any(row['note_id'] in selected_set for row in self.project.pitch_strokes)
        locked_set = self._effective_locked_notes()
        fmt = str((self.project.project or {}).get('format') or '')
        return {
            'count': len(notes),
            'minPitch': min(pitches),
            'maxPitch': max(pitches),
            'canMerge': len(notes) >= 2 and not self._score_block(),
            'canDelete': not self._score_block(),
            'hasCurve': has_curve,
            'anyLocked': any(i in locked_set for i in selected_set),
            'allLocked': all(i in locked_set for i in selected_set),
            'canToggleLock': fmt in ('svp', 'ustx', 'acep') and not self._editor_block(),
        }

    @Slot(int, float, str, bool, result=bool)
    @Slot(int, float, str, bool, float, result=bool)
    def quantizeNotes(self, division=16, strength=1.0, target='onset', whole_track=False, swing=0.0):
        if not self.project or self._editing_blocked:
            return False
        if reason := self._score_block():
            self._error(ValueError(reason))
            return False
        try:
            use_track = bool(whole_track) or not self._selected_notes
            if use_track:
                if not self._active:
                    return False
                targets = tuple(
                    n['id'] for n in self.project.notes.values()
                    if n.get('trackId') == self._active
                )
            else:
                targets = tuple(self._selected_notes)
            if not targets:
                raise ValueError('当前轨道没有可量化的音符。')
            changes, stats = self.project.score_editor.quantize_selection(
                self.project.note_patches,
                targets,
                division=int(division),
                strength=float(strength),
                target=str(target or 'onset'),
                swing=float(swing),
                edits=self.project.note_edits,
            )
            grid_labels = {4: '1/4', 8: '1/8', 12: '1/8T', 16: '1/16', 24: '1/16T', 32: '1/32', 64: '1/64'}
            grid_text = grid_labels.get(int(division), f'1/{int(division)}')
            pct = round(float(strength) * 100)
            if not changes:
                self._studio_notice = tr('音符已在 {0} 网格上，无需调整。').replace('{0}', grid_text)
                self.changed.emit()
                return True
            scope_text = tr('整轨') if use_track else tr('已选')
            notice = tr('已量化{0} {1} 个音符（{2} · {3}%），可撤销。').replace(
                '{0}', scope_text
            ).replace('{1}', str(stats['affected'])).replace('{2}', grid_text).replace('{3}', str(pct))
            return self._commit_notes(changes, notice, preserve_selection=True)
        except (ValueError, KeyError, TypeError, ArithmeticError) as error:
            self._error(error)
            return False

    def _commit_note(self, identity, changes, notice):
        return self._commit_notes({identity: changes}, notice)

    def _commit_notes(self, changes, notice, *, preserve_selection=False):
        previous = self.project
        edits = previous.score_editor.update_many(previous.note_edits, changes)
        edits, auto_detached = self._ensure_shared_detached(edits, changes.keys())
        if tuple(edits) == previous.note_edits:
            return True
        strokes = self._rebase_pitch_strokes(previous, edits)
        project = self._review_project(previous, edits, strokes=strokes)
        timing = any((previous.notes[key]['start'], previous.notes[key]['end'])
                     != (project.notes[key]['start'], project.notes[key]['end']) for key in changes)
        rows = project.rebase_regions(previous, self._regions) if timing else self._regions
        self._record_edit()
        if preserve_selection:
            selected = tuple(i for i in self._selected_notes if i in project.notes)
            self._selected_region, self._selected_notes = '', selected
            if selected:
                self._start, self._end = self._note_bounds(project, selected)
        else:
            selected = tuple(i for i in self._selected_notes if i in changes) or tuple(changes)
            self._selected_region, self._selected_notes = '', selected
            self._start, self._end = self._note_bounds(project, self._selected_notes)
        self._replace_edits(project, rows, notice)
        if auto_detached:
            self._notify_auto_detach()
        return True

    def _edit_state(self):
        return (self.project, self._regions, frozenset(self._muted_regions),
                self._expression_gestures, self._review_resolved,
                getattr(self, '_user_locked_notes', frozenset()),
                getattr(self, '_user_unlocked_notes', frozenset()))

    def _invalidate_undo_action(self):
        self._undo_action = ''

    @Slot()
    def undo(self):
        self.undoRegions()

    def _change_toast(self, text, before, after):
        signal = getattr(self.parent(), 'toastActionRequested', None)
        if signal is not None:
            self._undo_action = uuid4().hex
            signal.emit(f'{tr(text)}  {before} → {after}', 'success', tr('撤销'), self._undo_action)

    def _record_edit(self):
        self._history.record(self._edit_state())

    def _replace_edits(self, project, rows, notice, *, muted=None, notify=True):
        old = self.project
        previous_regions = self._regions
        changed_score = self.project.note_edits != project.note_edits
        changed_pitch = self.project.pitch_strokes != project.pitch_strokes
        changed_regions = rows != self._regions or (muted is not None and muted != self._muted_regions)
        keep_style = changed_pitch and not changed_score and not changed_regions
        if changed_score:
            from vwa.app.vwa_io import fingerprint
            from vwa.tuning.curve_follow import follow_expression, follow_plot, note_transforms
            transforms = note_transforms(self.project.notes, project.notes)
            def visual_key(projection, regions):
                return fingerprint((projection.sha256, projection.note_edits, regions, self._options,
                                    self._studio_amounts, self._expression_gestures, self._active))
            self._visual_note_cache[visual_key(self.project, self._regions)] = self._studio_plot, self._studio_expression
            cached = self._visual_note_cache.get(visual_key(project, rows))
            if cached is not None:
                self._studio_plot, self._studio_expression = cached
            else:
                self._studio_plot = follow_plot(self._studio_plot, transforms)
                active = {i: m for i, m in transforms.items() if self.project.notes[i]['trackId'] == self._active}
                self._studio_expression = follow_expression(self._studio_expression, active)
            if len(self._visual_note_cache) > 32:
                self._visual_note_cache.pop(next(iter(self._visual_note_cache)))
            self._ghost_transforms = {}
            self._ghost_plot = self._ghost_expression = None
            self._bump_gpu_curves()
            self.studioCurvesChanged.emit()
            pitch_only = (not changed_regions and not self._regions and not self._prepared_reference
                          and self._options.get('expression_mode', 'preserve') == 'preserve'
                          and bool(transforms) and all(not m.deleted and m.old_start == m.new_start
                                                      and m.old_end == m.new_end for m in transforms.values()))
            if pitch_only:
                keep_style = True
                self._studio_prepared = None
                self._studio_stamp += 1
                self._studio_content_stamp += 1
        if muted is not None:
            self._muted_regions = set(muted)
        self.project = project
        self._sync_note_locks()
        self._regions = rows
        if self._selected_region and self._region(self._selected_region) is None:
            self._selected_region = ''
        self._preset = None
        self._preset_review = None
        if changed_score:
            self._edit_issue = None
            viewport = self._left, self._span
            maximum = max(project.maximum, self._review_end)
            span = min(self._span, max(1., maximum - project.minimum))
            self._left, self._span = max(project.minimum, min(self._left, maximum - span)), span
            self._matches = self.project.matches(self._query)
            self._lyric_match_index = -1
            self._update_notes(schedule_curves=False)
            self.matchesChanged.emit()
            self.editingIssuesChanged.emit()
            self.reviewChanged.emit()
            if viewport != (self._left, self._span):
                self.viewportChanged.emit()
                self.beatMarksChanged.emit()
        elif changed_pitch:
            self.pitchCurvesChanged.emit()
        self.state, self.message = 'ready', tr(notice)
        if changed_regions:
            self.regionsChanged.emit()
        self._dirty_draft(keep_style=keep_style, schedule_curves=not keep_style, notify=False)
        if changed_score and self._studio_active and not keep_style:
            self._curve_timer.stop()
            QTimer.singleShot(0, self._render_studio_curves)
        if changed_score:
            self.parameterPlotChanged.emit()
        if notify:
            self._notify_edit(keep_style)
            if changed_score:
                before, after = len(old.note_edits), len(project.note_edits)
                for identity in self._selected_notes:
                    a, b = old.notes.get(identity, {}), project.notes.get(identity, {})
                    key = next((k for k in ('lyric', 'pitch', 'start', 'end') if a.get(k) != b.get(k)), None)
                    if key:
                        before, after = a.get(key, '–'), b.get(key, '–')
                        break
                    left = old.note_patches.get(identity, {}).get('native', {})
                    right = project.note_patches.get(identity, {}).get('native', {})
                    if right.get('splices') != left.get('splices'):
                        from vwa.tuning.desktop_score import pitch_lane
                        lane = pitch_lane(old, identity)
                        start, end, points = right['splices'][-1]
                        from bisect import bisect_left
                        raw = lane[3]
                        i = 2 * bisect_left(range(0, len(raw), 2), start, key=raw.__getitem__)
                        before = raw[i+1] if i < len(raw) and raw[i] < end else '–'
                        after = points[0][1] if points else '–'
                        notice = tr('控制点')
                        break
                    if right.get('patch') != left.get('patch'):
                        from vwa.tuning.desktop_score import note_fields
                        fields = {r['key']: r['value'] for r in note_fields(old, identity)}
                        for name, value in right.get('patch', {}).items():
                            if value != left.get('patch', {}).get(name):
                                before, after = fields.get(name) or 0, value
                                break
            elif changed_pitch:
                before, after = len(old.pitch_strokes), len(project.pitch_strokes)
            else:
                before, after = len(previous_regions), len(rows)
            self._change_toast(notice, before, after)
        return keep_style

    def _notify_edit(self, pitch_only):
        if pitch_only:
            self.editStatusChanged.emit()
            if self._lyric_batch is not None:
                self.lyricBatchChanged.emit()
        else:
            self.changed.emit()

    def _commit_regions(self, rows, notice):
        if rows == self._regions:
            return False
        self.project.verify_regions(rows)
        self._record_edit()
        self._replace_edits(self.project, rows, notice)
        return True

    @Slot(str, str, result=bool)
    def applyStyleToRegion(self, identity, style_id):
        """Change a selected region's style to either a built-in style or a user Style Workshop recipe."""
        if not self._can_edit_regions():
            return False
        current = self._region(identity)
        if current is None:
            return False
        recipe = dict(current['recipe'])
        if style_id in style_catalog.VISIBLE_STYLES:
            if style_id == style_catalog.DEFAULT_STYLE_ID and recipe['technique'] == style_catalog.DEFAULT_TECHNIQUE_ID:
                self.removeRegion(identity)
                return True
            recipe.update(preset=style_id, detail=None, style_recipe=None,
                          pitch=style_catalog.style_pitch_default(style_id))
        else:
            try:
                row = self._presets[style_id]
                saved = self._library.get_snapshot(row['id'], row['version'])
                frozen = freeze_recipe(saved['raw'])
            except (KeyError, OSError, ValueError) as exc:
                self._error(exc)
                return False
            recipe.update(preset=style_catalog.DEFAULT_STYLE_ID, detail=None, style_recipe=frozen,
                          pitch=recipe_has_pitch(frozen))
        try:
            replacement = {**current, 'recipe': region_settings([recipe])[0]}
            rows = [replacement if r['id'] == identity else r for r in self._regions]
            self._commit_regions(rows, '已更新片段唱腔风格，可撤销。')
            return True
        except (ValueError, OSError) as error:
            self._error(error)
            return False

    @Slot(result=bool)
    def applyStyleToSong(self):
        """Apply the currently selected style brush across the entire song as an editable region."""
        if not self._can_edit_regions():
            return False
        brush = self._brush()
        targets = self._targets or ([self._active] if self._active in self.project.editable else [])
        if (brush['preset'] == style_catalog.DEFAULT_STYLE_ID
                and brush['technique'] == style_catalog.DEFAULT_TECHNIQUE_ID
                and not brush['style_recipe']):
            rows = [row for row in self._regions if row['track_id'] not in targets]
            if self._commit_regions(rows, '已清除所选演唱轨的风格片段，可撤销。'):
                self._selected_region, self._selected_notes = '', ()
                self._studio_notice = self.message
                self.changed.emit()
                return True
            self._studio_notice = tr('请先选择风格或唱腔。')
            self.changed.emit()
            return False
        try:
            rows = [self.project.region(track, self.project.minimum, self.project.maximum, brush) for track in targets]
            applied = [row for row in rows if row is not None]
            if not applied:
                raise ValueError('当前演唱轨没有可应用风格的音符。')
            updated = self.project.overlay_regions(self._regions, applied)
            if self._commit_regions(updated, '已将当前唱腔风格应用到全曲；随时可框选局部片段覆盖或撤销。'):
                self._selected_region, self._selected_notes = '', ()
                self._studio_notice = tr('已将当前唱腔风格应用到全曲（共 {0} 条演唱轨）；可继续框选局部片段覆盖。').format(len(applied))
                self.state = 'ready'
                self.changed.emit()
                return True
        except (ValueError, OSError) as error:
            self._error(error)
        return False

    @Slot()
    def addRegion(self):
        if not self._can_edit_regions():
            return
        try:
            time_range_settings((self._start, self._end))
            rows = [self.project.region(track, self._start, self._end, self._brush()) for track in self._targets]
            applied = [row for row in rows if row is not None]
            if not applied:
                raise ValueError('选区内没有所选演唱轨的音符。')
            updated = self.project.overlay_regions(self._regions, applied)
            if self._commit_regions(updated, '已添加逐轨片段；同轨重叠部分以新风格为准。'):
                self._selected_region, self._selected_notes = applied[-1]['id'], ()
                self._start = min(float(row['recipe']['start']) for row in applied)
                self._end = max(float(row['recipe']['end']) for row in applied)
                self.message = tr('已添加 {count} 个逐轨片段；同轨重叠部分已按新风格整理。').format(count=len(applied))
                self.state = 'ready'
                self.changed.emit()
        except (ValueError, OSError) as error:
            self._error(error)

    @Slot(str)
    def updateRegion(self, identity):
        self._edit_region(identity, self._start, self._end, use_current_brush=True)

    @Slot(str, float, float)
    def moveRegion(self, identity, start, end):
        self._edit_region(identity, start, end, use_current_brush=False)

    def _edit_region(self, identity, start, end, *, use_current_brush):
        if not self._can_edit_regions():
            return
        try:
            current = self._region(identity)
            if current is None:
                raise ValueError('该片段已不存在。')
            track = current['track_id']
            time_range_settings((start, end))
            brush = self._brush() if use_current_brush else self._brush(current['recipe'])
            replacement = self.project.region(track, start, end, brush, identity=identity)
            if replacement is None:
                raise ValueError('当前选区内没有此片段轨道可应用的音符。')
            base = [row for row in self._regions if row['id'] != identity]
            updated = self.project.overlay_regions(base, [replacement])
            if self._commit_regions(updated, '已更新片段；同轨重叠部分以当前整组风格为准。'
                                    if use_current_brush else '已将片段移动到完整音符范围；重叠部分以此片段为准。'):
                self._set_selection(replacement['recipe']['start'], replacement['recipe']['end'], region=identity)
        except (ValueError, OSError) as error:
            self._error(error)

    @Slot(str)
    def removeRegion(self, identity):
        if self._can_edit_regions():
            if self._selected_region == identity:
                self._selected_region = ''
            self._commit_regions([row for row in self._regions if row['id'] != identity], '已移除片段。')

    @Slot()
    def removeSelectedRegion(self):
        if self._selected_region:
            self.removeRegion(self._selected_region)

    @Slot()
    def clearRegions(self):
        if self._can_edit_regions():
            self._commit_regions([], '已清空片段；可用撤销恢复。')

    @Slot()
    def undoRegions(self):
        self._step_edit(self._history.undo, '已撤销编辑。')

    @Slot()
    def redoRegions(self):
        self._step_edit(self._history.redo, '已重做编辑。')

    def _step_edit(self, operation, notice):
        if not self._can_edit_regions():
            return

        self.deferInteractiveWork()
        restored = []
        pitch_only = False

        def restore(state):
            nonlocal pitch_only
            project, rows, muted, gestures, resolved, user_locked, user_unlocked = state
            if self._preset:
                self._preset = None
                self._preset_review = None
            if project.sha256 != self.project.sha256:
                raise ValueError('原工程已更改，请刷新同步。')
            restored_review = self._review_resolved - resolved
            review_changed = self._review_resolved != resolved
            locks_changed = (
                user_locked != getattr(self, '_user_locked_notes', frozenset())
                or user_unlocked != getattr(self, '_user_unlocked_notes', frozenset())
            )
            self._review_resolved = resolved
            self._user_locked_notes = user_locked
            self._user_unlocked_notes = user_unlocked
            if (project is self.project and rows == self._regions and muted == self._muted_regions
                    and gestures == self._expression_gestures):
                if locks_changed:
                    self._sync_note_locks()
                    self._update_notes(schedule_curves=False)
                    self.editingIssuesChanged.emit()
                    self.changed.emit()
                if review_changed:
                    self._restore_review_focus(restored_review)
                return
            if self.project.note_edits != project.note_edits and self._selected_notes:
                self._selected_notes = tuple(key for key in self._selected_notes if key in project.notes)
                self._start, self._end = (self._note_bounds(project, self._selected_notes)
                                          if self._selected_notes else (0., 0.))
            previous = {row['id']: row for row in self._regions}
            restored.extend(row for row in rows if previous.get(row['id']) != row
                            or (row['id'] in muted) != (row['id'] in self._muted_regions))
            self._expression_gestures = gestures
            pitch_only = self._replace_edits(project, rows, notice, muted=muted, notify=False)
            if review_changed:
                self._restore_review_focus(restored_review)

        try:
            if operation(self._edit_state(), restore):
                self._notify_edit(pitch_only)
                self.selectionChanged.emit()
            if restored:
                region = next((row for row in restored if row['track_id'] == self._active), restored[0])
                self.focusTrack(region['track_id'])
                first = region['recipe']['start']
                if not self._left <= first <= self._left + self._span:
                    self.setViewport(first - self._span * .15, self._span)
        except ValueError as error:
            self._error(error)

    @Slot(str)
    def editRegion(self, identity):
        if not self._can_edit_regions():
            return
        row = self._region(identity)
        if row is None:
            return
        recipe = row['recipe']
        self.focusTrack(row['track_id'])
        self._set_selection(recipe['start'], recipe['end'], region=identity)
        self.setViewport(recipe['start'] - self._span * .15, self._span)
