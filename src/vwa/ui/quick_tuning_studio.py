"""Quick tuning studio panel, reference voice bindings, external editor sync, and GPU curve rendering."""

import logging
import math
from pathlib import Path
from time import monotonic
from PySide6.QtCore import QTimer, QUrl, Slot
from vwa.app.common import file_hash
from vwa.app.i18n import tr
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.tuning import style_catalog
from vwa.state.project_state import song_writes
from vwa.tuning.preset_documents import freeze_recipe
from vwa.tuning import tuning_engine as engine
from vwa.tuning.tuning_execution import editor_options
from vwa.tuning.tuning_timeline import (
    ProjectNotes,
    read_json_file as _read_json_file,
    rebind_draft_for_project,
    stop_check as _stop_check,
)
from vwa.tuning import tuning_workflow as workflow
_REFERENCE_FLAGS = tuple('reference_' + name for name in engine.REFERENCE)
_LOG = logging.getLogger(__name__)


class QuickTuningStudioMixin:
    """Vertical controller slice extracted from quick_tuning.py."""

    curve_worker = property(lambda self: self._curve_worker)
    def studio_options(self, *, preview=False): return self._studio_options(preview=preview)
    def has_unsaved_local_edits(self): return self._has_unsaved_local_edits()
    def reference_pitch_series(self): return getattr(self, '_reference_step', None), self._reference_points
    def curve_preview_status(self):
        plot, expr = self._studio_plot or {}, self._studio_expression or {}
        return {
            'busy': bool(self._curve_worker.kind), 'hasStylePitch': bool(plot.get('style')),
            'hasOriginalPitch': bool(plot.get('original')), 'hasLoudness': bool(expr.get('loudness')),
            'hasTension': bool(expr.get('tension')), 'hasBreathiness': bool(expr.get('breathiness')),
        }
    def studio_export_state(self):
        need = bool(self.project and (self.project.has_score_changes or self._regions or self._expression_gestures))
        return (self._studio_options() if need else None), dict(self._studio_amounts), self._expression_gestures
    def style_board_target(self):
        picked, first, last = self.project, self._start, self._end
        return {
            'canApply': bool(picked and self._targets and not self._editing_blocked and not self._legacy),
            'targetTitle': Path(self._display_source).name if picked else '',
            'targetTracks': len(self._targets) if picked else 0,
            'targetRange': f'{first:.2f}–{last:.2f} s' if picked and last > first else '',
            'hasTargets': bool(self._targets),
        }

    def has_prepared_style(self, identity):
        return bool(identity and any(row['id'] == identity for row in self._presets.values()))

    def open_prepared_workshop(self, job, profile):
        source = str(Path(job) / profile['project_path'])
        if self.project and self.job == job and not self.worker.kind:
            self._show_prepared_workshop(job, profile)
            return True
        return self._load(source, job, None, profile)

    def _show_prepared_workshop(self, job, profile):
        from vwa.ui.quick_results import prepared_style_view

        self.styleBoard.add_prepared_source(job, profile, prepared_style_view(job, profile)['suggestedTags'])
        self.parent().setTuningTab(1)

    @Slot()
    def activateStudio(self):
        self._studio_active = True
        self._mode = 'single'
        if self._studio_reference:
            self._measure_reference(self._studio_reference)
        self._schedule_studio_curves()

    @Slot(str)
    def setStudioPanelMode(self, mode):
        if mode in ('reference', 'style') and mode != self._studio_panel_mode:
            self._studio_panel_mode = mode
            self.studioPanelModeChanged.emit()

    def _prepared_lead(self):
        return next((row for row in self._prepared_reference.get('sources', {}).values()
                     if row['voice'] in ('lead', 'vocals')), None)

    @Slot()
    def useStudioPreparedLead(self):
        if row := self._prepared_lead():
            self.setStudioReference(QUrl.fromLocalFile(strip_extended_prefix(row['path'])))

    @Slot('QVariantList', result=bool)
    def canDropStudioReference(self, urls):
        return (len(urls) == 1 and (url := QUrl(urls[0])).isLocalFile()
                and Path(url.toLocalFile()).suffix.casefold() in ('.wav', '.mp3', '.flac'))

    def _studio_amount_defaults(self):
        return {'loudness': self._prepared_reference.get('strength', .6),
                'tension': 1., 'breathiness': 1., 'voicing': 1.}

    @Slot(str, result=bool)
    def applyStudioStyle(self, identity):
        if not self.project or self._editing_blocked:
            return False
        previous = self._options, self._preset
        if not self._choose_studio_style(identity):
            return False
        current = self._options, self._preset
        if previous != current:
            def restore(state):
                self._options, self._preset = state
                self._dirty_draft()

            def label(state):
                options = state[0]
                recipe = options.get('style_recipe') or {}
                return recipe.get('name') or tr(style_catalog.style_label(options['performance_style']))

            notice = tr('唱腔风格')
            self._history.push_command(notice, lambda: restore(previous), lambda: restore(current),
                                       skip_initial_redo=True)
            self._change_toast(notice, label(previous), label(current))
            self.editStatusChanged.emit()
        return True

    def _choose_studio_style(self, identity):
        if identity in style_catalog.VISIBLE_STYLES:
            self.setExpressionMode('preserve')
            self._set_options({'expression_mode': 'preserve', 'performance_style': identity,
                               'style_pitch': style_catalog.style_pitch_default(identity),
                               'style_detail': None, 'style_recipe': None})
            self.setStudioPanelMode('style')
            return True
        try:
            row = self._presets[identity]
            saved = self._library.get_snapshot(row['id'], row['version'])
            recipe = freeze_recipe(saved['raw'])
            self.setExpressionMode('preserve')
            self._set_options({'expression_mode': 'preserve', 'reference_sources': [],
                               'reference_calibration': None, 'retained_sources': [], 'retained_project': None})
            self.use_workshop_style(recipe)
            self.setStudioPanelMode('style')
        except (KeyError, OSError, ValueError):
            self._studio_notice = tr('没有找到这套唱腔风格，请从风格库重新选择。')
            self.changed.emit()
            return False
        return True

    @Slot(str, float)
    def setStudioReferenceAmount(self, channel, amount):
        control = 'dynamics' if channel == 'loudness' else channel
        if (self._editing_blocked or not math.isfinite(amount) or not 0 <= amount <= 1
                or control not in self.studioReferenceControls or not self._studio_reference):
            return
        if self.studioModeKey != 'reference':
            self._bind_studio_reference()
        if not self._options['reference_' + control]:
            self._set_options({'reference_' + control: True})
        self.setStudioAmount(channel, amount)

    @Slot()
    def resetStudioReferenceAmounts(self):
        if self._editing_blocked or not self._studio_reference or self._studio_reference_reason():
            return
        if self.studioModeKey != 'reference':
            self._bind_studio_reference()
        self._set_options(self._reference_defaults(studio=True))
        self._studio_amounts.update(self._studio_amount_defaults())
        self._dirty_draft()

    @Slot()
    def clearStudioReferenceEffect(self):
        self.setExpressionMode('preserve')

    @Slot(str, float)
    def setStudioAmount(self, channel, amount):
        if self._editing_blocked or not math.isfinite(amount) or not 0 <= amount <= 1:
            return
        if channel == 'strength':
            self._set_style_strength(amount, invalidate_brush=True)
        elif channel in self._studio_amounts and self._studio_amounts[channel] != amount:
            self._studio_amounts[channel] = amount
            self._dirty_draft()

    def _studio_indices(self):
        edits = self.project.edit_track_indices() if self.project else set()
        return sorted(set(self._indices()) | edits)

    def _studio_reference_reason(self, indices=None):
        indices = self._studio_indices() if indices is None else indices
        if not indices:
            return '请选择至少一条可编辑的演唱轨。'
        return self._source_mode_reason('reference', indices)

    @Slot(str, bool)
    def setStudioReferenceDetail(self, key, enabled):
        if key not in self.studioReferenceDetails or self._editing_blocked or not self._studio_reference:
            return
        if self.studioModeKey != 'reference':
            self._bind_studio_reference()
        self._set_options({key: enabled})

    @Slot(str)
    def setStudioModeKey(self, mode):
        if self._editing_blocked or mode not in ('preserve', 'style', 'reference'):
            return
        self._studio_notice = ''
        self.setStudioPanelMode(mode)
        if mode == 'reference':
            if reason := self._studio_reference_reason():
                self._studio_notice = tr(reason)
            else:
                self._bind_studio_reference()
        elif mode == 'preserve':
            self.setExpressionMode('preserve')
            self._set_options({'performance_style': style_catalog.DEFAULT_STYLE_ID,
                               'style_pitch': False, 'style_detail': None, 'style_recipe': None,
                               'style_technique': style_catalog.DEFAULT_TECHNIQUE_ID, 'technique_pitch': False},
                              invalidate_brush=True)
        else:
            self.setExpressionMode('preserve')
            if self.studioModeKey == 'preserve':
                self._set_options({'performance_style': style_catalog.DEFAULT_NEW_STYLE_ID, 'style_pitch': True},
                                  invalidate_brush=True)
        self.changed.emit()

    def _ensure_preserve_for_edit(self):
        """Editing is always available in every mode (preserve, style, and reference)."""
        return False

    @Slot(QUrl)
    def setStudioReference(self, url):
        if self._editing_blocked or not (url.isLocalFile() or url.isEmpty()):
            return
        path = url.toLocalFile()
        if path and (reason := self._studio_reference_reason()):
            self._studio_notice = tr(reason)
            self.changed.emit()
            return
        if path:
            self.setStudioPanelMode('reference')
            self._bind_studio_reference(str(Path(path)))
        else:
            self.setExpressionMode('preserve')
            if self.project and self._active in self.project.tracks:
                index = self.project.tracks[self._active]['index']
                self._unbound_prepared_references.add(index)
                if self._prepared_reference:
                    self._parked_studio_references.pop(index, None)
            if not self._prepared_reference:
                self._parked_studio_references.clear()
            self._studio_notice = ''
        self._refresh_studio_reference()
        self.reviewAudioChanged.emit()
        self.changed.emit()

    def _reference_defaults(self, *, studio=False):
        prepared = self._prepared_reference.get('tier') == 'full_reference'
        controls = set(self.project.reference_controls(self._studio_indices())) if self.project else set()
        return {key: key.removeprefix('reference_') in controls
                and (prepared or studio or key == 'reference_dynamics')
                for key in _REFERENCE_FLAGS}

    def _reference_bindings(self):
        bindings = {index: row for index, row in self._prepared_reference.get('sources', {}).items()
                    if index not in self._unbound_prepared_references}
        bindings.update(self._parked_studio_references)
        bindings.update({row['track_index']: row for row in self._options['reference_sources']})
        return bindings

    def _refresh_studio_reference(self):
        bindings = self._reference_bindings()
        index = self.project.tracks.get(self._active, {}).get('index') if self.project else None
        row = bindings.get(index)
        # Standalone studio selection uses a single manually selected recording.
        if not self._prepared_reference and not row:
            row = next(iter(bindings.values()), None)
        path = row['path'] if row else ''
        if path != self._studio_reference:
            self._studio_reference, self._reference_points = path, []
            self.studioReferencePitchChanged.emit()
            if path and self._studio_active:
                self._measure_reference(path)

    def _bind_studio_reference(self, path=None):
        bindings = self._reference_bindings()
        if path:
            if self._prepared_reference:
                index = self.project.tracks[self._active]['index']
                voice = bindings.get(index, {}).get('voice', 'vocals')
                bindings[index] = {'track_index': index, 'path': path, 'voice': voice}
            else:
                bindings = {index: {'track_index': index, 'path': path, 'voice': 'vocals'}
                            for index in self._studio_indices()}
        rows = list(bindings.values())
        if self._options['expression_mode'] == 'reference':
            self._set_options({'reference_sources': rows}, detach=False)
        else:
            self._set_options({'expression_mode': 'reference', 'reference_sources': rows,
                               'retained_sources': [], 'reference_calibration': None, 'retained_project': None,
                               **self._reference_defaults(studio=True)})
        self._refresh_studio_reference()

    def _measure_reference(self, path):
        from vwa.ui.quick_work import WorkerLane

        if not getattr(self, '_reference_worker', None):
            self._reference_worker = WorkerLane(self, 'tuning-reference', needs_scipy=True)
        if self._reference_worker.kind:
            self._reference_worker.cancel()
            return
        self._studio_notice = tr('正在读取参考原唱的音高…')

        prepared = self._prepared_reference
        binding = next((row for row in prepared.get('sources', {}).values() if row['path'] == path), None)
        job = self.job

        def work(stop, send):
            from vwa.analysis.vocal_analyzer import cached_rmvpe_pitch, reference_analysis, reference_pitch

            cancel = lambda: _stop_check(stop)
            result = cached_rmvpe_pitch(path, cancel) if binding else None
            if result is None and binding:
                from vwa.analysis.pitch_accuracy import load_pitch
                voice = binding['voice']
                folder = Path(job) / 'midi' / ('' if voice == 'vocals' else voice)
                try:
                    metadata = _read_json_file(folder / 'report.json')
                    pitch = load_pitch(folder / (voice + '.pitch.npz'))
                    if pitch.source_sha256 == metadata.get('output_sha256', {}).get('pitch.npz'):
                        result = pitch
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            if result is None:
                if binding and prepared.get('tier') == 'full_reference':
                    return None, []
                with reference_analysis(job):
                    result = reference_pitch(path, cancel, send)
            return result.time_step_seconds, [(i * result.time_step_seconds, float(pitch)) if valid and math.isfinite(pitch) else None
                    for i, (pitch, valid) in enumerate(zip(result.midi_pitch, result.voiced_mask))]

        def finish(value, error):
            if self._studio_reference != path:
                if self._studio_reference:
                    self._measure_reference(self._studio_reference)
                return
            self._reference_step, self._reference_points = value if error is None else (None, [])
            if error is None:
                self._studio_notice = ''
            elif isinstance(error, FileNotFoundError) and any(
                tok in str(error) for tok in ('音高分析模型', 'RMVPE', 'rmvpe')
            ):
                self._studio_notice = tr('缺少音高分析模型（RMVPE），请前往「模型与组件」一键安装后重试。')
            else:
                self._studio_notice = tr('未能读取参考音高。请选择清晰的人声文件并重试。')
            self.studioReferencePitchChanged.emit()
            self.changed.emit()

        self._reference_worker.start('reference', work, finish)

    @Slot(str, bool)
    def enableRegion(self, identity, enabled):
        if self._region(identity) is None or self._editing_blocked or enabled == (identity not in self._muted_regions):
            return
        self._record_edit()
        if enabled:
            self._muted_regions.discard(identity)
        else:
            self._muted_regions.add(identity)
        self.regionsChanged.emit()
        self._dirty_draft()

    @Slot(int, bool)
    def playPianoNote(self, midi, soft=False):
        if self._review_preview.playing or self._transport_active:
            self.stopReviewAudio()
        self._piano_tone.play(midi, soft=bool(soft))

    @Slot(str)
    def restoreNoteCurve(self, identity):
        if self.project and not self._editing_blocked:
            strokes = [row for row in self.project.pitch_strokes if row['note_id'] != identity]
            self._commit_pitch(strokes, '已恢复此音符的原始曲线。')

    @Slot(result=bool)
    def restoreSelectedNotesCurve(self):
        if not self.project or self._editing_blocked or not self._selected_notes:
            return False
        selected = set(self._selected_notes)
        strokes = [row for row in self.project.pitch_strokes if row['note_id'] not in selected]
        if len(strokes) == len(self.project.pitch_strokes):
            return False
        self._commit_pitch(strokes, '已恢复所选音符的原始曲线。')
        return True

    def _watch_editor(self):
        self._editor_retry.stop()
        if hasattr(self, '_editor_debounce'):
            self._editor_debounce.stop()
        for path in self._editor_watch.files() + self._editor_watch.directories():
            self._editor_watch.removePath(path)
        if not self._display_source or not Path(self._display_source).is_file():
            self._editor_stamp = None
            return
        source = Path(self._display_source)
        self._editor_stamp = song_writes.stamp(source)
        self._editor_watch.addPaths([str(source), str(source.parent)])

    def _has_unsaved_local_edits(self):
        return bool(
            (self.project and self.project.has_score_changes)
            or self._expression_gestures
            or self._dirty
        )

    def _editor_saved(self, path):
        if not self._display_source or getattr(self, '_closed', False):
            return
        source = Path(self._display_source)
        stamp = song_writes.stamp(source)
        if stamp is not None and str(source) not in self._editor_watch.files():
            self._editor_watch.addPath(str(source))
        if stamp == self._editor_stamp:
            return
        internal = song_writes.internal_change(source, stamp)
        if internal is None or (stamp is None and path):
            self._editor_retry.start()
        elif internal:
            self._editor_stamp = stamp
        else:
            self._editor_debounce.start()

    def _handle_external_editor_change(self):
        if not self._display_source or getattr(self, '_closed', False):
            return
        source = Path(self._display_source)
        stamp = song_writes.stamp(source)
        if stamp is None or stamp == self._editor_stamp:
            return
        internal = song_writes.internal_change(source, stamp)
        if internal is None:
            self._editor_retry.start()
            return
        if internal:
            self._editor_stamp = stamp
            return
        if (self.project and not self.worker.kind and not self._editing_blocked
                and not self._has_unsaved_local_edits()):
            prev_left, prev_span, prev_active = self._left, self._span, self._active

            def _after_auto_reload():
                if self.project:
                    if prev_active in self.project.tracks:
                        self._active = prev_active
                    span = min(prev_span, max(1.0, self.project.maximum - self.project.minimum))
                    upper = max(self.project.minimum, self.project.maximum - span)
                    self._left = max(self.project.minimum, min(upper, prev_left))
                    self._span = span
                    self._update_notes()
                    self.viewportChanged.emit()
                msg = tr('已自动同步外部编辑器改动')
                self._studio_notice = msg
                self._export_toast(msg, 'info')
                self.changed.emit()

            self._load(self._display_source, self.job, after_load=_after_auto_reload)
            return
        if not self._external_changed:
            self._external_changed = True
            self.externalChangeChanged.emit()

    @Slot()
    def syncExternal(self):
        if self.project and not self.worker.kind and self._flush_draft():
            self._load(self._display_source, self.job)

    @Slot(result=QUrl)
    def suggestedProjectExport(self):
        if not self.project:
            return QUrl()
        source = Path(self._display_source)
        return QUrl.fromLocalFile(strip_extended_prefix(source.with_stem(source.stem + '_已调音')))

    @Slot(result=QUrl)
    def suggestedProjectExportFolder(self):
        if not self.project:
            return QUrl()
        source = Path(self._display_source)
        return QUrl.fromLocalFile(strip_extended_prefix(source.parent))

    @staticmethod
    def _format_host_readiness(report, *, last_export_path='', manifest_path=''):
        blockers = list(report.get('blockers') or ())
        warnings = list(report.get('warnings') or ())
        voicebanks = list(report.get('voicebanks') or ())
        missing_bindings = list(report.get('missing_bindings') or ())
        broken_audio_refs = list(report.get('broken_audio_refs') or ())
        curve_density = list(report.get('curve_density') or ())
        dense_curves = [row for row in curve_density if row.get('dense_warning')]
        return {
            'available': True,
            'checked': True,
            'host_ready': bool(report.get('host_ready')),
            'target_host': str(report.get('target_host') or ''),
            'source': str(report.get('source') or ''),
            'total_vocal_notes': int(report.get('total_vocal_notes') or 0),
            'voicebanks': voicebanks,
            'missing_bindings': missing_bindings,
            'broken_audio_refs': broken_audio_refs,
            'stripped_tracks': list(report.get('stripped_tracks') or ()),
            'unresolved_high_reviews': int(report.get('unresolved_high_reviews') or 0),
            'curve_density_ok': bool(report.get('curve_density_ok', True)),
            'curve_density': curve_density,
            'dense_curve_count': len(dense_curves),
            'blockers': blockers,
            'blocker_count': len(blockers),
            'warnings': warnings,
            'warning_count': len(warnings),
            'lastExportPath': str(last_export_path or report.get('file') or ''),
            'manifestPath': str(manifest_path or report.get('manifest_path') or ''),
            'error': '',
        }

    def _run_host_finalizer(self, *, dry_run: bool, package_dir=None, voicebank_name=None,
                            drop_empty_tracks=False, source_override=None, output_name=None):
        import tempfile
        from vwa.state.host_finalizer import SUPPORTED_HOSTS, finalize_host_project

        source_path = Path(source_override or self._display_source or self.project.project['path'])
        fmt = str(self.project.project.get('format') or source_path.suffix.lstrip('.')).lower()
        if fmt not in SUPPORTED_HOSTS:
            raise ValueError(tr('当前工程格式（{0}）暂不支持宿主体检打包。').format(fmt.upper()))
        has_job = bool(self.job and Path(self.job).is_dir())
        vb = voicebank_name.strip() if isinstance(voicebank_name, str) and voicebank_name.strip() else None
        if has_job:
            return finalize_host_project(
                self.job,
                source=str(source_path),
                voicebank_name=vb,
                package_dir=str(package_dir) if package_dir else None,
                output=output_name,
                strip_empty_vocal_tracks=bool(drop_empty_tracks),
                dry_run=dry_run,
                actor='human',
            )
        with tempfile.TemporaryDirectory(prefix='vwa-host-finalize-', ignore_cleanup_errors=True) as tmp_job:
            return finalize_host_project(
                tmp_job,
                source=str(source_path),
                voicebank_name=vb,
                package_dir=str(package_dir) if package_dir else None,
                output=output_name,
                strip_empty_vocal_tracks=bool(drop_empty_tracks),
                dry_run=dry_run,
                actor='human',
            )

    @Slot(result='QVariantMap')
    def inspectHostReadiness(self):
        """Run dry-run host readiness validation via finalize_host_project."""
        if not self.project:
            self._host_readiness = {'available': False, 'checked': False, 'host_ready': False,
                                    'blockers': [], 'warnings': [], 'error': tr('请先载入调音工程。')}
            self.hostReadinessChanged.emit()
            return self.hostReadiness
        try:
            report = self._run_host_finalizer(dry_run=True)
            self._host_readiness = self._format_host_readiness(report)
        except (OSError, ValueError, RuntimeError) as error:
            self._host_readiness = {
                'available': False, 'checked': True, 'host_ready': False,
                'blockers': [], 'warnings': [], 'error': tr(str(error)),
            }
        self.hostReadinessChanged.emit()
        return self.hostReadiness

    @Slot(QUrl, result=bool)
    @Slot(QUrl, str, result=bool)
    @Slot(QUrl, str, bool, result=bool)
    def exportHostPortablePack(self, folder_url, voicebank_name='', drop_empty_tracks=False):
        """Export a verified portable host package with relative audio & .host_manifest.json."""
        if not self.project:
            self._export_fail(tr('请先载入调音工程。'))
            return False
        if not isinstance(folder_url, QUrl) or not folder_url.isLocalFile():
            self._export_fail(tr('请选择本机导出目录。'))
            return False
        if self.worker.kind:
            self._export_fail(tr('当前有任务正在进行，请等待完成后再打包。'))
            return False
        if not self._flush_draft():
            _LOG.warning('Draft cache flush failed before portable pack export; continuing with live in-memory state')

        import tempfile
        dest_dir = Path(folder_url.toLocalFile()).resolve()
        source_path = Path(self._display_source or self.project.project['path']).resolve()
        fmt = str(self.project.project.get('format') or source_path.suffix.lstrip('.')).lower()

        # Choose a non-colliding final filename inside dest_dir.
        base_stem = f'{source_path.stem}-final'
        output_name = f'{base_stem}.{fmt}'
        suffix_idx = 2
        while (dest_dir / output_name).exists() or (dest_dir / f'{Path(output_name).stem}.host_manifest.json').exists():
            output_name = f'{base_stem}-{suffix_idx}.{fmt}'
            suffix_idx += 1

        staged_dir = None
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            has_pending_edits = bool(
                self.project.has_score_changes or self._regions or self._expression_gestures
            )
            effective_source = source_path
            if has_pending_edits and fmt != 'acep':
                options = self._studio_options()
                if options is not None:
                    staged_dir = tempfile.TemporaryDirectory(prefix='vwa-host-stage-', ignore_cleanup_errors=True)
                    staged_file = Path(staged_dir.name) / f'{source_path.stem}.{fmt}'
                    workflow.export_current_project(
                        str(source_path),
                        self.project.sha256,
                        options,
                        str(staged_file),
                        dict(self._studio_amounts),
                        expression_gestures=self._expression_gestures,
                        job=self.job or None,
                        snapshot_override=self.project.snapshot,
                    )
                    effective_source = staged_file

            result = self._run_host_finalizer(
                dry_run=False,
                package_dir=dest_dir,
                voicebank_name=voicebank_name,
                drop_empty_tracks=bool(drop_empty_tracks),
                source_override=effective_source,
                output_name=output_name,
            )
            payload = result.get('result') if isinstance(result.get('result'), dict) else result
            exported_file = str(payload.get('file') or (dest_dir / output_name))
            manifest_path = str(payload.get('manifest_path') or Path(exported_file).with_suffix('.host_manifest.json'))
            self._saved_copy = exported_file
            self._host_readiness = self._format_host_readiness(
                payload, last_export_path=exported_file, manifest_path=manifest_path
            )
            ready = bool(payload.get('host_ready'))
            msg = (
                tr('已导出便携宿主包：{0}').format(Path(exported_file).name)
                if ready else
                tr('已导出便携宿主包：{0}（仍含 {1} 处待补齐项）').format(
                    Path(exported_file).name, len(payload.get('blockers') or ())
                )
            )
            self._studio_notice = msg
            self._export_toast(msg, 'success' if ready else 'info')
            self.hostReadinessChanged.emit()
            self.changed.emit()
            return True
        except (OSError, ValueError, RuntimeError, FileExistsError) as error:
            msg = tr('导出便携宿主包失败：{0}').format(error)
            self._host_readiness = {**self._host_readiness, 'error': msg}
            self.hostReadinessChanged.emit()
            self._export_fail(msg)
            return False
        finally:
            if staged_dir is not None:
                staged_dir.cleanup()

    def _studio_options(self, *, preview=False):
        has_edits = self.project.note_edits if preview else self.project.has_score_changes
        if not self._targets and not has_edits:
            return None
        indices = self._studio_indices()
        options = self._draft_options()
        if preview:
            # Manual pitch has its own overlay and does not affect expression channels.
            options.pop('pitch_strokes', None)
        options['track_indices'] = indices
        active_regions = [row for row in self._regions if row['id'] not in self._muted_regions
                          and row['track_id'] in self._targets]
        preserve = options['expression_mode'] == 'preserve'
        self._apply_review_reference_options(options, indices)
        if options['expression_mode'] == 'reference':
            bindings = {**self._reference_bindings(), **{row['track_index']: row for row in options['reference_sources']}}
            bound_indices = [index for index in indices if index in bindings]
            if not bound_indices:
                options.update(expression_mode='preserve', **dict.fromkeys(_REFERENCE_FLAGS, False))
                options['reference_sources'] = []
            else:
                if reason := self._studio_reference_reason(bound_indices):
                    raise ValueError(reason)
                controls = set(self.project.reference_controls(bound_indices))
                for name in engine.REFERENCE:
                    key = 'reference_' + name
                    options[key] = name in controls and options[key]
                options['track_indices'] = bound_indices
                options['reference_sources'] = [bindings[index] for index in bound_indices]
        brush = {**self._brush(), 'preset': style_catalog.merged_style(self._brush()['preset'])}
        if (preserve and not any('source' in row['recipe'] for row in active_regions) and (
                brush['preset'] != style_catalog.DEFAULT_STYLE_ID
                or brush['technique'] != style_catalog.DEFAULT_TECHNIQUE_ID
                or brush['style_recipe'])):
            base_rows = [row for key in self._targets
                         if (row := self.project.region(key, self.project.minimum, self.project.maximum, brush))]
            active_regions = self.project.overlay_regions(base_rows, active_regions) if base_rows else active_regions
        options['style_regions'] = self.project.verify_regions(active_regions)
        options['dynamics_strength'] = self._studio_amounts['loudness']
        return editor_options(options)

    def _apply_review_reference_options(self, options, indices):
        if not options.get('note_edits') or options['expression_mode'] != 'preserve':
            return
        tracks = self.project.project.get('review_reference_tracks', ())
        if not self.project.edit_track_indices().intersection(tracks):
            return
        # Edits validated against the verified notes baseline require Round 2 to
        # rebuild preparation-owned curves against the new note boundaries.
        handoff = self._prepared_reference
        bindings = {**handoff.get('sources', {}), **self._reference_bindings()}
        applied = {control for index in indices for control in handoff.get('applied', {}).get(index, ())}
        controls = set(self.project.reference_controls(indices))
        native_names = {'dynamics': 'loudness', 'mouth_opening': 'mouthOpening'}
        if 'mouthOpening' in applied:
            controls.add('mouth_opening')
        flags = {'reference_' + name: native_names.get(name, name) in applied for name in controls}
        bound_indices = [index for index in indices if index in bindings]
        if any(flags.values()) and bound_indices:
            options.update(expression_mode='reference', **flags,
                           track_indices=bound_indices,
                           reference_sources=[bindings[index] for index in bound_indices])

    def _export_toast(self, text, kind='info'):
        if text and hasattr(self.parent(), 'pushToast'):
            self.parent().pushToast(text, kind)

    def _export_fail(self, text):
        self._studio_notice = text
        self.changed.emit()
        self._export_toast(text, 'warning')

    @Slot(result=bool)
    def saveStudioProjectInPlace(self, *, after_save=None):
        """Save current edits directly back to the opened project with a rolling backup."""
        if not self.project:
            self._export_fail(tr('请先载入调音工程。'))
            return False
        if self.worker.kind:
            _LOG.info('In-place save deferred because worker is busy: %s', self.worker.kind)
            self._export_fail(tr('当前有任务正在进行，请等待完成后再保存。'))
            return False
        if not self._flush_draft():
            _LOG.warning('Draft cache flush failed before in-place save; continuing with live in-memory state')
        try:
            project = self.project
            source = str(self._display_source or project.project['path'])
            source_path = Path(source).resolve()
            if (self._external_changed or not source_path.is_file()
                    or file_hash(source_path) != project.sha256):
                if not self._external_changed:
                    self._external_changed = True
                    self.externalChangeChanged.emit()
                self._export_fail(tr('原工程已在外部软件修改，未覆盖原文件。请先刷新同步，或点击「导出工程」另存副本。'))
                return False
            options = self._studio_options()
        except (OSError, ValueError) as error:
            self._export_fail(tr(str(error)))
            return False

        self._studio_notice = tr('正在保存虚拟歌手工程…')
        self.changed.emit()
        amounts = dict(self._studio_amounts)
        gestures, job = list(self._expression_gestures), self.job
        prior_draft = self._draft()
        has_review = bool(self._review_items)

        def work(stop, send):
            cancel = lambda: _stop_check(stop)
            with song_writes.writing(source_path):
                saved_path = workflow.export_current_project(
                    str(source_path), project.sha256, options, str(source_path), amounts,
                    expression_gestures=gestures, job=job or None,
                    cancel=cancel, progress=send, allow_inplace=True,
                )
            fresh = ProjectNotes.load(
                saved_path, review_job=job if has_review else '',
                stop_check=stop.is_set, allow_curve_edits=True,
            )
            fresh.negotiation_receipt = getattr(project, 'negotiation_receipt', None)
            indices = [fresh.tracks[key]['index'] for key in fresh.editable]
            handoff = workflow.prepared_reference_handoff(job, saved_path, indices)
            return Path(saved_path).resolve(), fresh, handoff

        def finish(value, error):
            if error:
                _LOG.warning('In-place project save failed: %s', error)
                if isinstance(error, ValueError) and str(error).strip():
                    msg = tr(str(error))
                else:
                    msg = tr('未能保存虚拟歌手工程。请确认文件未被独占锁定，或使用「导出工程」另存副本。')
                self._export_fail(msg)
                return
            saved_path, fresh, handoff = value
            self.project = fresh
            self._prepared_reference = handoff or {}
            self._display_source = str(saved_path)
            self._saved_copy = str(saved_path)
            self._expression_gestures = []
            rebound = rebind_draft_for_project(fresh, prior_draft)
            if rebound is not None:
                self._regions = list(rebound['regions'])
                muted = (rebound.get('studio') or {}).get('muted_regions', ())
                self._muted_regions = set(muted)
            else:
                self._regions = []
                self._muted_regions = set()
            if self._active not in fresh.tracks:
                self._active = next(iter(fresh.editable), next(iter(fresh.tracks)))
            self._selected = [key for key in self._selected if key in fresh.editable] or list(fresh.editable[:1])
            self._selected_notes = ()
            self._selected_region = ''
            self._native_locked_notes = (
                frozenset(fresh.score_editor.locked_ids) if fresh.score_editor else frozenset()
            )
            self._history.clear()
            self._autosave.cancel()
            self._dirty = False
            self._draft_conflict = None
            self._draft_review = None
            self._clear_recovery_marker(self._owned_recovery_marker)
            self._plan, self._summary = None, ''
            self._visual_note_cache.clear()
            self.clearNoteGhost()
            self._studio_prepared = None
            self._plot_cache = (None, {})
            self._external_changed = False
            self.externalChangeChanged.emit()
            self._editor_stamp = song_writes.stamp(saved_path)
            if str(saved_path) not in self._editor_watch.files() and saved_path.is_file():
                self._editor_watch.addPath(str(saved_path))
            try:
                saved_draft = self._drafts.write(fresh, self._draft(), self.job, source=str(saved_path))
                self._draft_revision = saved_draft.get('revision')
            except (OSError, ValueError):
                _LOG.warning('Could not update draft metadata after in-place save', exc_info=True)
            songs = getattr(self.parent(), 'songs', None)
            if songs is not None and hasattr(songs, 'record_stage_output'):
                songs.record_stage_output(
                    'tuning',
                    {'last_export_path': str(saved_path), 'active_project_path': str(saved_path)},
                    job=self.job or None,
                    source=str(saved_path),
                )
            msg = tr('已保存工程') + ' · ' + saved_path.name
            self._studio_notice = msg
            self._export_toast(msg, 'success')
            self.tracksChanged.emit()
            self.regionsChanged.emit()
            self._update_notes()
            self._refresh_studio_reference()
            self.editingIssuesChanged.emit()
            self._refresh_review_from_draft()
            self.editStatusChanged.emit()
            self.changed.emit()
            if after_save:
                after_save(saved_path)

        if not self.worker.start('tuning-saving', work, finish):
            self._studio_notice = tr('当前有其他调音操作正在进行，请稍后再保存。')
            self.changed.emit()
            return False
        return True

    @Slot(str)
    def exportStudioProjectPath(self, path):
        if not path:
            self._export_fail(tr('请选择本机保存路径。'))
            return
        self.exportStudioProject(QUrl.fromLocalFile(str(path)))

    @Slot(QUrl)
    def exportStudioProject(self, url, *, after_export=None):
        if not self.project:
            self._export_fail(tr('请先载入调音工程。'))
            return
        if not url.isLocalFile():
            self._export_fail(tr('请选择本机保存路径。'))
            return
        if self.worker.kind:
            _LOG.info('Project export deferred because worker is busy: %s', self.worker.kind)
            self._export_fail(tr('当前有任务正在进行，请等待完成后再导出。'))
            return
        if not self._flush_draft():
            _LOG.warning('Draft cache flush failed before export; continuing with live in-memory state')
        try:
            project, source = self.project, self._display_source
            options = self._studio_options()
            destination = url.toLocalFile()
            source_path, dest_path = Path(source).resolve(), Path(destination).absolute()
            if source_path == dest_path.resolve():
                raise ValueError('请选择新文件名，原来的工程会保留。')
            acep_cross_dir = (
                project.project.get('format') == 'acep'
                and dest_path.parent.resolve() != source_path.parent
            )
        except (OSError, ValueError) as error:
            self._export_fail(tr(str(error)))
            return

        self._studio_notice = tr('正在导出虚拟歌手工程…')
        self.changed.emit()
        amounts = dict(self._studio_amounts)
        gestures, job = self._expression_gestures, self.job
        live_snapshot = project.snapshot

        def work(stop, send):
            return workflow.export_current_project(source, project.sha256, options, destination, amounts,
                                                   expression_gestures=gestures, job=job,
                                                   cancel=lambda: _stop_check(stop), progress=send,
                                                   snapshot_override=live_snapshot)

        def finish(value, error):
            if error:
                _LOG.warning('Project export failed: %s', error)
                if isinstance(error, ValueError) and str(error).strip():
                    msg = tr(str(error))
                else:
                    msg = tr('未能导出虚拟歌手工程。请确认文件名和保存目录，或重新打开工程。')
                self._export_fail(msg)
            else:
                exported = str(Path(value).resolve())
                self._saved_copy = exported
                msg = tr('已导出虚拟歌手工程') + ' · ' + Path(exported).name
                if acep_cross_dir:
                    msg += ' · ' + tr('已重定向相对音频路径；如工程包含原目录素材，请一并保留。')
                self._studio_notice = msg
                songs = getattr(self.parent(), 'songs', None)
                if songs is not None and hasattr(songs, 'record_stage_output'):
                    songs.record_stage_output(
                        'tuning',
                        {'last_export_path': exported, 'active_project_path': source},
                        job=self.job or None,
                        source=source,
                    )
                self._export_toast(msg, 'info' if acep_cross_dir else 'success')
                if after_export:
                    after_export(Path(exported))
                self.changed.emit()

        if not self.worker.start('tuning-exporting', work, finish):
            self._studio_notice = tr('当前有其他调音操作正在进行，请稍后再导出。')
            self.changed.emit()

    def _bump_gpu_curves(self):
        self._gpu_curve_revision += 1
        self._gpu_segment_cache.clear()
        self.gpuCurveRevisionChanged.emit()

    def _cached_gpu_segments(self, cache_key, builder):
        hit = self._gpu_segment_cache.get(cache_key)
        if hit is not None:
            return hit
        value = builder()
        if len(self._gpu_segment_cache) >= 24:
            self._gpu_segment_cache.pop(next(iter(self._gpu_segment_cache)))
        self._gpu_segment_cache[cache_key] = value
        return value

    def gpu_curve_layers(self, channel: str, style: dict) -> list[dict]:
        """Return pre-split NumPy GPU curve layers directly in Python (zero QJSValue round-trip)."""
        from vwa.ui.quick_gpu_geom import split_curve_points

        scale = float(style.get('scale', 1.0) or 1.0)
        if channel == 'roll_base':
            plot = (self._ghost_plot if self._ghost_plot is not None else self._studio_plot) or {}
            note_pitches = {n['id']: n['pitch'] for n in self._notes if n.get('trackId') == self._active}
            for identity, transform in self._ghost_transforms.items():
                if identity in note_pitches:
                    note_pitches[identity] += transform.pitch_delta
            ref_pts = self._reference_points
            ref_segs = self._cached_gpu_segments(
                ('ref', id(ref_pts), len(ref_pts)),
                lambda: split_curve_points(ref_pts) if ref_pts else [],
            )

            def _offset_segs(kind_tag, rows):
                if not rows:
                    return []
                key = ('roll', kind_tag, id(rows), id(self._notes), self._active, self._gpu_curve_revision)
                def _build():
                    segs = []
                    for row in rows:
                        pitch = note_pitches.get(row.get('noteId'))
                        if pitch is not None:
                            segs.extend(split_curve_points(row.get('points'), factor=0.01, offset=float(pitch)))
                    return segs
                return self._cached_gpu_segments(key, _build)

            layers = []
            if ref_segs:
                layers.append({
                    'rows': [{'_segments': ref_segs}],
                    'color': style.get('referenceColor', '#999999'),
                    'width': 1.5 * scale,
                    'dash': style.get('referenceDash') or [6, 4],
                })
            orig_segs = _offset_segs('orig', plot.get('original'))
            if orig_segs:
                layers.append({
                    'rows': [{'_segments': orig_segs}],
                    'color': style.get('originalColor', '#888888'),
                    'width': 1.5 * scale,
                })
            sty_segs = _offset_segs('style', plot.get('style'))
            if sty_segs:
                layers.append({
                    'rows': [{'_segments': sty_segs}],
                    'color': style.get('currentColor', '#58b4ff'),
                    'width': 1.5 * scale,
                })
            return layers

        if channel == 'roll_manual':
            curves = self.pitchCurves
            if self._ghost_transforms:
                from vwa.tuning.curve_follow import follow_plot
                curves = follow_plot({'manual': curves}, self._ghost_transforms, absolute=True)['manual']
            if not curves:
                return []
            segs = []
            for row in curves:
                segs.extend(split_curve_points(row.get('points')))
            if not segs:
                return []
            return [{
                'rows': [{'_segments': segs}],
                'color': style.get('handColor', '#2dd4bf'),
                'width': 2.2 * scale,
                'halo': style.get('haloColor'),
                'haloWidth': 4.6 * scale,
            }]

        if channel == 'param_base':
            studio_mode = bool(style.get('studioMode', True))
            plot = ((self._ghost_plot if self._ghost_plot is not None else self._studio_plot)
                    if studio_mode else self.parameterPlot) or {}
            show_nodes = bool(style.get('showNodes', False))
            layers = []
            if style.get('showOriginal', True) and plot.get('original'):
                rows = plot['original']
                segs = self._cached_gpu_segments(
                    ('param_orig', id(rows), self._gpu_curve_revision),
                    lambda: [s for r in rows for s in split_curve_points(r.get('points'))],
                )
                if segs:
                    layers.append({
                        'rows': [{'_segments': segs, 'nodes': show_nodes and any(r.get('anchors') for r in rows)}],
                        'color': style.get('originalColor', '#888888'),
                        'width': 1.5 * scale,
                        'nodeWidth': 5.4 * scale if show_nodes else 0.0,
                    })
            if style.get('showStyle', True) and plot.get('style'):
                rows = plot['style']
                segs = self._cached_gpu_segments(
                    ('param_style', id(rows), self._gpu_curve_revision),
                    lambda: [s for r in rows for s in split_curve_points(r.get('points'))],
                )
                if segs:
                    layers.append({
                        'rows': [{'_segments': segs, 'nodes': show_nodes and any(r.get('anchors') for r in rows)}],
                        'color': style.get('styleColor', '#58b4ff'),
                        'width': 1.5 * scale,
                        'nodeWidth': 5.4 * scale if show_nodes else 0.0,
                    })
            return layers

        if channel == 'param_manual':
            if not style.get('showManual', True):
                return []
            curves = self.pitchCurves
            if not curves:
                return []
            exclude_id = style.get('excludeNoteId')
            show_nodes = bool(style.get('showNodes', False))
            rows_out = []
            for row in curves:
                if exclude_id and row.get('noteId') == exclude_id:
                    continue
                points = row.get('offsets')
                if (transform := self._ghost_transforms.get(row.get('noteId'))) and points:
                    from vwa.tuning.curve_follow import follow_points
                    points = [[x, y] for x, y in follow_points(points, [transform], quantum=1e-7)
                              if transform.new_start <= x <= transform.new_end]
                segs = split_curve_points(points)
                if segs:
                    rows_out.append({'_segments': segs, 'nodes': show_nodes})
            if not rows_out:
                return []
            return [{
                'rows': rows_out,
                'color': style.get('manualColor', '#2dd4bf'),
                'width': 1.5 * scale,
                'nodeWidth': 5.4 * scale if show_nodes else 0.0,
            }]

        if channel.startswith('expr_'):
            expr_key = channel[5:]
            expression = self._ghost_expression if self._ghost_expression is not None else self._studio_expression
            curves = (expression or {}).get(expr_key) or ()
            layers = [{
                'baseline': 0.0,
                'color': style.get('lineColor', '#444444'),
                'opacity': 1.0,
            }]
            if curves:
                segs = self._cached_gpu_segments(
                    ('expr', expr_key, id(curves), self._gpu_curve_revision),
                    lambda: [s for c in curves for s in split_curve_points(c)],
                )
                if segs:
                    layers.append({
                        'rows': [{'_segments': segs}],
                        'color': style.get('accentColor', '#58b4ff'),
                        'width': 1.7 * scale,
                        'fillOpacity': 0.14,
                        'fillBaseline': 0.0,
                    })
            return layers

        if channel == 'beats':
            marks = self.beatMarks
            if not marks:
                return []
            return [{
                'beats': marks,
                'color': style.get('lineColor', '#666666'),
            }]

        return []

    def _schedule_studio_curves(self):
        if self._studio_active and self.project:
            self._studio_content_stamp += 1
            self._studio_prepared = None
            self._studio_plot_window = None
            self._studio_stamp += 1
            self._curve_timer.start()

    @Slot()
    def refreshCurvePreviewNow(self):
        """Immediately rebuild studio pitch & expression preview curves with zero debounce."""
        if not self.project:
            return
        self._studio_active = True
        self._studio_content_stamp += 1
        self._studio_prepared = None
        self._studio_plot_window = None
        self._studio_stamp += 1
        self._curve_interaction_end = 0.0
        self._curve_timer.stop()
        if self._curve_worker.kind:
            self._curve_worker.cancel()
        else:
            self._render_studio_curves()

    def _render_studio_curves(self):
        if self._curve_worker.kind or not self.project:
            return
        if monotonic() < self._curve_interaction_end:
            self._curve_timer.start()
            return
        stamp, content_stamp = self._studio_stamp, self._studio_content_stamp
        project, key = self.project, self._active
        first, last = self._notes_window or (self._left, self._left + self._span)
        focused = [row for row in self._notes if row['trackId'] == key]
        if len(focused) > 300:
            # Drop overscan, never the visible tail of a dense passage.
            first, last = self._left, self._left + self._span
            focused = [row for row in focused if row['end'] > first and row['start'] < last]
        self._studio_plot_window = first, last
        prepared = self._studio_prepared
        amounts = dict(self._studio_amounts)
        gestures, handoff = self._expression_gestures, self._prepared_reference
        try:
            options = self._studio_options(preview=True)
        except (ValueError, OSError):
            options = None

        def work(stop, send):
            def cancel():
                # Let interactive renders use the GUI thread without contending
                # with a Python preview build. Resume at the next idle window.
                while (remaining := self._curve_interaction_end - monotonic()) > 0:
                    _stop_check(stop)
                    stop.wait(remaining)
                _stop_check(stop)

            cancel()
            import os
            from vwa.app.compute_worker import compute_worker_enabled, get_compute_worker
            from vwa.app.vwa_io import fingerprint

            use_worker = (
                compute_worker_enabled()
                and (os.environ.get('VWA_TESTING') != '1' or os.environ.get('VWA_FORCE_COMPUTE_WORKER') == '1')
                and (prepared is None or (isinstance(prepared, tuple) and len(prepared) == 2 and prepared[0] == '__worker__'))
            )
            if use_worker:
                try:
                    track_index = project.tracks[key]['index'] if key in project.tracks else None
                    payload = {
                        'path': str(project.project['path']),
                        'sha256': project.sha256,
                        'options': options,
                        'options_key': fingerprint(options) if options else '',
                        'amounts': amounts,
                        'amounts_key': fingerprint(amounts),
                        'gestures': gestures,
                        'gestures_key': fingerprint(gestures),
                        'handoff': {k: v for k, v in (handoff or {}).items() if k != 'cache'},
                        'handoff_key': fingerprint({k: v for k, v in (handoff or {}).items() if k != 'cache'}),
                        'track_index': track_index,
                        'focused': focused,
                        'first': first,
                        'last': last,
                        'note_patches': project.note_patches,
                    }
                    worker_out = get_compute_worker().call('studio_curves', payload, stop_event=stop)
                    if worker_out.get('stale'):
                        return None, {}, {}, {}
                    return (
                        ('__worker__', payload['options_key']),
                        worker_out['plot'],
                        worker_out['style'],
                        worker_out['expression'],
                    )
                except InterruptedError:
                    raise
                except Exception:
                    _LOG.debug('Compute worker fallback to in-process studio curves', exc_info=True)
                    local_prepared = None
            else:
                local_prepared = prepared if not (isinstance(prepared, tuple) and len(prepared) == 2 and prepared[0] == '__worker__') else None

            if local_prepared is None:
                snapshot = project.snapshot
                if snapshot.sha256 != project.sha256:
                    return None, {}, {}, {}
                sty = {}
                baseline = snapshot
                output = snapshot.data
                score_base = [snapshot.data]
                if options and (options['expression_mode'] == 'preserve'
                                or (options['expression_mode'] == 'reference' and options.get('reference_sources'))):
                    try:
                        baseline = workflow.reference_snapshot(snapshot, options, handoff)
                        score_base[0] = baseline.data
                        output, _report = workflow.apply_snapshot(
                            baseline, options, cancel=cancel, progress=send, cache=handoff.get('cache'),
                            handoff=handoff, identity_snapshot=snapshot,
                            score_editor=project.score_editor if baseline is snapshot else None,
                            observe_score=lambda data: score_base.__setitem__(0, data),
                            observe_style=lambda data: sty.update(project.pitch_layer.curve_sources(data, cancel=cancel)),
                        )
                    except ValueError as error:
                        baseline = snapshot
                        _LOG.debug('Curve preview: %s', error)
                cancel()
                output = workflow.blend_studio_expression(
                    score_base[0], output, snapshot.format, workflow.studio_blend_amounts(options, amounts))
                cancel()
                output = workflow.paint_studio_expression(output, snapshot.format, gestures)
                material = snapshot.format, output, sty
            else:
                material = local_prepared
            source_format, output, sty = material
            track_index = project.tracks[key]['index'] if key in project.tracks else None
            cancel()
            expression = workflow.studio_expression(output, source_format, track_index)
            cancel()
            plot = project.pitch_layer.plot(focused, first, last, sty, project.note_patches, project.note_edits)
            return material, plot, sty, expression

        def finish(result, error):
            if error is None and content_stamp == self._studio_content_stamp:
                self._studio_prepared = result[0]
            if stamp != self._studio_stamp:
                QTimer.singleShot(0, self._render_studio_curves)
            elif error is None:
                self._studio_plot, self._parameter_style, self._studio_expression = result[1:]
                self.studioCurvesChanged.emit()
                self.parameterPlotChanged.emit()
            else:
                self._studio_plot_window = None
                if not isinstance(error, InterruptedError):
                    _LOG.debug('Studio preview failed: %s', error)

        self._curve_worker.start('curves', work, finish)
