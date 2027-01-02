"""Quick tuning project loader, session resume, draft autosave/recovery, and CommonNote clipboard mixin."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
import logging
import math
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

from PySide6.QtCore import QUrl, Slot
from PySide6.QtGui import QGuiApplication

from vwa.app.common import DATA_ROOT, ROOT, atomic_json, output_directory, validate_job_root, workspace_state
from vwa.app.i18n import tr
from vwa.formats import commonnote
from vwa.formats.project_io import copy_project_data
from vwa.state.project_state import song_directory
from vwa.tuning import style_catalog
from vwa.tuning import tuning_engine as engine
from vwa.tuning import tuning_timeline as _session_store
from vwa.tuning import tuning_workflow as workflow
from vwa.tuning.review_audio_preview import resolve_review_audio_sources
from vwa.tuning.tuning_clock import SV_QUARTER
from vwa.tuning.tuning_execution import EDITOR_OPTION_KEYS, editor_options
from vwa.tuning.tuning_timeline import (
    draft_projection as _draft_projection,
    load_project as _load_project,
)
from vwa.ui.quick_tuning_phrases import load_phrase_data
from vwa.ui.quick_tuning_view import _BRUSH_KEYS, _PORTABLE_PREFERENCE_KEYS

_LOG = logging.getLogger(__name__)


def default_tuning_options():
    return engine.settings({
        'performance_style': style_catalog.DEFAULT_STYLE_ID,
        'style_pitch': False,
        'expression_density': 'original',
    })


def session_intent(session, project):
    return _session_store.session_intent(session, project, default_options_fn=default_tuning_options)


def resume_project(session, edits, stop):
    from vwa.ui.quick_results import load_review_report

    return _session_store.resume_project(
        session, edits, stop, default_options_fn=default_tuning_options,
        has_review=lambda job: bool(load_review_report(job).get('review_items')))


class QuickTuningLoaderMixin:
    """Vertical controller slice for project/session loading, draft persistence, and CommonNote clipboard."""

    @staticmethod
    def _defaults():
        return default_tuning_options()

    def _new_project_defaults(self):
        self._portable_preferences_imported = False
        try:
            legacy = workspace_state().get('tuning', {}).get('preferences', {})
        except (AttributeError, OSError, TypeError, ValueError):
            legacy = {}
        portable = (
            {k: deepcopy(legacy[k]) for k in _PORTABLE_PREFERENCE_KEYS if k in legacy}
            if isinstance(legacy, dict) else {}
        )
        if 'performance_style' in portable:
            portable['performance_style'] = style_catalog.merged_style(portable['performance_style'])
        options = self._defaults()
        if self.project and self.project.project['format'] in ('acep', 'ufdata'):
            return {**options, 'style_pitch': True}
        if not portable:
            return options
        try:
            options = engine.settings({**options, **portable})
        except (KeyError, TypeError, ValueError):
            return self._defaults()
        self._portable_preferences_imported = True
        return options

    def _load_view_preferences(self):
        try:
            values = json.loads(self._view_preferences_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            values = {}
        values = values if isinstance(values, dict) else {}
        division = values.get('beat_division', 16)
        return {'snap': values.get('snap', True) is not False,
                'auto_apply_selection': values.get('auto_apply_selection', True) is not False,
                'parameter_open': values.get('parameter_open') is True,
                'beat_division': division if type(division) is int and division in (4, 8, 16) else 0}

    def _set_view_preference(self, key, enabled):
        if self._view_preferences[key] == enabled:
            return
        updated = {**self._view_preferences, key: enabled}
        try:
            atomic_json(self._view_preferences_file, updated)
        except OSError as error:
            self._error(error)
            return
        self._view_preferences = updated
        if key == 'beat_division':
            self.beatMarksChanged.emit()
        elif key == 'parameter_open':
            self.parameterPlotChanged.emit()
        self.changed.emit()

    def _draft_folder(self):
        key = self._display_source, self.job
        if self._draft_folder_cache[0] != key:
            jobs = output_directory() if self.root.resolve() in (ROOT.resolve(), DATA_ROOT.resolve()) else self.root / 'jobs'
            folder = song_directory(self._display_source, jobs, job=self.job) if self._display_source else jobs
            self._draft_folder_cache = key, folder
        return self._draft_folder_cache[1]

    def _execution(self):
        if not self.project:
            raise ValueError('请先载入调音工程。')
        if self._preset:
            if self._preset['missing']:
                raise ValueError(' '.join(self._preset['missing']))
            self._check_preset_source(self._preset['document'])
            return deepcopy(self._preset['options']), deepcopy(self._preset)
        score_changes = self.project.has_score_changes
        if score_changes:
            indices = self.project.edit_track_indices()
            if self._regions:
                indices.update(self._indices(segments=True))
            indices = sorted(indices)
        else:
            indices = self._indices(segments=True)
        if not indices:
            raise ValueError('请选择至少一条可编辑的演唱轨。')
        options = self._draft_options()
        self._apply_review_reference_options(options, indices)
        self.project.validate_source(options, indices)
        options['track_indices'] = indices
        options['style_regions'] = self.project.verify_regions(self._regions)
        if self._regions or score_changes:
            # Brush changes are just preparation for the next region.
            for key in _BRUSH_KEYS:
                options[key] = deepcopy(engine.DEFAULTS[key])
        options['reference_sources'] = [row for row in options['reference_sources'] if row['track_index'] in indices]
        options['retained_sources'] = [row for row in options['retained_sources'] if row['track_index'] in indices]
        return editor_options(options), None

    def _draft_options(self):
        options = deepcopy(self._options)
        if self.project.note_edits:
            options['note_edits'] = list(self.project.note_edits)
            if getattr(self.project.score_editor, 'allow_curve_edits', False):
                options['allow_curve_edits'] = True
        if self.project.pitch_strokes:
            options['pitch_strokes'] = list(self.project.pitch_strokes)
        return options

    def _draft(self):
        options = self._draft_options()
        options['track_indices'] = self._indices() or None
        result = {'schema_version': 2, 'input_sha256': self.project.sha256, 'regions': self._regions,
                  'options': options, 'preset': self._preset, 'confirmed': self._confirmed}
        if self._studio_active:
            result['studio'] = {'amounts': dict(self._studio_amounts), 'muted_regions': sorted(self._muted_regions)}
            if self._expression_gestures:
                result['studio']['expression_gestures'] = self._expression_gestures
        return result

    def _flush_draft(self):
        ok = self._autosave.flush()
        if ok and self._dirty and self.project:
            return self._save_current_tuning()
        return bool(ok)

    def _recovery_marker(self, project, job, source):
        key = engine.digest([str(Path(source or project.project['path']).resolve()).casefold(),
                             str(Path(job).resolve()).casefold() if job else '', project.sha256])[:24]
        return self.root / 'cache/tuning-recovery' / f'{key}.json'

    def _clear_recovery_marker(self, marker):
        if marker is None:
            return
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            _LOG.warning('Could not clear the tuning recovery marker', exc_info=True)
        if marker == self._owned_recovery_marker:
            self._owned_recovery_marker = None

    def _save_current_tuning(self):
        if not self._dirty or not self.project:
            return True
        inflight = self._draft_write_done
        if inflight is not None and not inflight.is_set() and not inflight.wait(3.0):
            # The off-thread write is still not done; do not race it on the UI thread.
            return False
        try:
            saved = self._drafts.write(self.project, self._draft(), self.job, source=self._display_source)
        except (OSError, ValueError):
            _LOG.exception('Could not save tuning edits')
            return False
        self._draft_epoch += 1
        self._draft_revision, self._dirty = saved['revision'], False
        self._draft_saved_at = datetime.now().strftime('%H:%M')
        self._draft_conflict = None
        marker = self._recovery_marker(self.project, self.job, self._display_source)
        if marker != self._owned_recovery_marker:
            try:
                atomic_json(marker, {'source': self.project.sha256})
                self._owned_recovery_marker = marker
            except OSError:
                _LOG.warning('Could not mark tuning changes for recovery', exc_info=True)
        self.changed.emit()
        return True

    def _draft_flush_snapshot(self):
        """Capture the pending tuning draft for an off-thread save."""
        if not self._autosave.pending or not self._dirty or not self.project:
            return None
        self._autosave.timer.stop()
        self._autosave.pending = False
        self._draft_epoch += 1
        started = Event()
        done = Event()
        self._draft_write_done = done
        self._draft_write_started = started
        return {
            'epoch': self._draft_epoch,
            'project': self.project,
            'sha256': self.project.sha256,
            'path': str(self.project.project.get('path') or self._display_source),
            'job': self.job,
            'source': self._display_source,
            'data': deepcopy(self._draft()),
            'revision': self._draft_revision,
            'started': started,
            'done': done,
        }

    def flush_draft_async(self, lane):
        """Save pending tuning edits on *lane*; commit only while the draft is unchanged.

        A snapshot is taken on the UI thread (the draft is plain data). The worker
        writes it with a project identity shim, so no live UI object is touched
        off-thread. If the draft changed, was replaced or the lane was busy, dirty
        state is preserved for the regular autosave path.
        """
        if lane.kind or not self._autosave.pending or not self._dirty or not self.project:
            return False
        snapshot = self._draft_flush_snapshot()
        if snapshot is None:
            return False
        done = snapshot['done']
        started = snapshot['started']
        self._draft_flush_lane = lane
        identity = SimpleNamespace(sha256=snapshot['sha256'], project={'path': snapshot['path']})

        def work(_stop, _send):
            started.set()
            try:
                return self._drafts.write(identity, snapshot['data'], snapshot['job'], source=snapshot['source'])
            finally:
                done.set()

        def finish(saved, error):
            self._commit_draft_flush(snapshot, saved, error)

        if lane.start('tuning-draft-flush', work, finish):
            return True
        done.set()
        self._draft_write_done = self._draft_write_started = self._draft_flush_lane = None
        if self.project is snapshot['project'] and self._dirty and not self._autosave.pending:
            self._autosave.pending = True
            self._autosave.timer.start()
        return False

    def _commit_draft_flush(self, snapshot, saved, error):
        if self._draft_write_done is snapshot['done']:
            self._draft_write_done = self._draft_write_started = self._draft_flush_lane = None
        current = (self.project is snapshot['project'] and self.job == snapshot['job']
                   and self._display_source == snapshot['source']
                   and self._draft_epoch == snapshot['epoch'] and self._dirty)
        if error is not None or not isinstance(saved, dict) or 'revision' not in saved:
            if error is not None:
                _LOG.warning('Could not save tuning edits off-thread', exc_info=error)
            if self.project is snapshot['project'] and self._dirty and not self._autosave.pending:
                self._autosave.pending = True
                self._autosave.timer.start()
            return
        if not current:
            # A newer edit or another project superseded this snapshot: keep the
            # dirty flag and let the autosave timer (or the next flush) write it.
            if (self.project is snapshot['project'] and self._dirty
                    and not self._autosave.pending and not self._autosave.timer.isActive()):
                self._autosave.pending = True
                self._autosave.timer.start()
            return
        self._draft_revision = saved['revision']
        self._dirty = False
        self._draft_saved_at = datetime.now().strftime('%H:%M')
        self._draft_conflict = None
        marker = self._recovery_marker(self.project, self.job, self._display_source)
        if marker != self._owned_recovery_marker:
            try:
                atomic_json(marker, {'source': self.project.sha256})
                self._owned_recovery_marker = marker
            except OSError:
                _LOG.warning('Could not mark tuning changes for recovery', exc_info=True)
        self.changed.emit()

    def _reclaim_unwritten_draft(self):
        """Put an unwritten async snapshot back before the synchronous close flush."""
        done, started, lane = self._draft_write_done, self._draft_write_started, self._draft_flush_lane
        if done is None or done.is_set():
            return
        if lane is not None and lane.is_closed and (started is None or not started.is_set()):
            # The flush lane was force-closed before the worker ran.
            self._draft_write_done = self._draft_write_started = self._draft_flush_lane = None
            self._autosave.pending = True
            return
        done.wait(2.0)

    def _dirty_draft(self, *, invalidate=True, keep_style=False, schedule_curves=True, notify=True):
        if self.project:
            self._draft_epoch += 1
            if self._draft_review is not None:
                self._clear_recovery_marker(self._draft_review.get('marker'))
                self._draft_review = None
            self._dirty = True
            self._autosave.schedule()
        if invalidate:
            self._plan, self._summary = None, ''
            if not keep_style and self._parameter_style:
                self._parameter_style = {}
                self.parameterPlotChanged.emit()
            self._invalidate_lyric_batch()
            self._candidate_stale = bool(self.candidate)
            if self.state in ('frozen', 'done', 'partial', 'registered'):
                self.state, self.message = 'ready', tr('已修改调音设置，请重新预览。原候选文件保留。')
        if schedule_curves:
            self._schedule_studio_curves()
        if notify:
            self.changed.emit()

    def _clipboard_notice(self, text, kind='warning'):
        self.message = text
        self.changed.emit()
        if hasattr(self.parent(), 'pushToast'):
            self.parent().pushToast(text, kind)

    @Slot(result=bool)
    def copyNotesAsCommonNote(self):
        if not self.project or not self.project.score_editor:
            return False
        selected = set(self._selected_notes)
        notes = [n for n in self.project.notes.values()
                 if (n['id'] in selected if selected else n['trackId'] == self._active)]
        try:
            payload = commonnote.from_tuning_notes(notes, self.project.score_editor.clock)
            QGuiApplication.clipboard().setText(commonnote.dumps_commonnote(payload))
        except ValueError:
            self._clipboard_notice(tr('无法复制音符，请检查选区和音符数量。'))
            return False
        self._clipboard_notice(tr('已复制为 commonnote。粘贴到 SynthV、OpenUtau 等软件需要原生支持或配套脚本。'), 'info')
        return True

    def _paste_commonnote_notes(self, target_sec=None):
        if self._editing_blocked:
            return False
        if reason := self._score_block():
            self._clipboard_notice(tr(reason))
            return False
        track = self.project.tracks[self._active]['index']
        editor = self.project.score_editor
        step = next((part[2] for (index, _), part in editor.parts.items() if index == track), None)
        if not step:
            self._clipboard_notice(tr('当前轨道没有可写入的片段。'))
            return False
        try:
            notes = commonnote.to_tuning_notes(QGuiApplication.clipboard().text(), resolution=SV_QUARTER // step)
        except ValueError:
            self._clipboard_notice(tr('剪贴板中没有有效的 commonnote 音符，请重新复制。'))
            return False
        # Preserve gaps within the phrase; paste at target time if non-overlapping, else append at track end.
        track_notes = [n for n in self.project.notes.values() if n['trackId'] == self._active]
        min_onset = min(n['onset'] for n in notes)
        use_target = False
        if target_sec is not None and math.isfinite(target_sec) and target_sec >= 0.:
            candidate_shift = round(editor.clock.to_position(float(target_sec)) / step) - min_onset
            cand_bounds = [
                (editor.clock.to_seconds((n['onset'] + candidate_shift) * step),
                 editor.clock.to_seconds((n['onset'] + candidate_shift + n['duration']) * step))
                for n in notes
            ]
            overlaps = any(
                not (ce <= existing['start'] + 1e-6 or cs >= existing['end'] - 1e-6)
                for cs, ce in cand_bounds
                for existing in track_notes
            )
            if not overlaps:
                shift = candidate_shift
                use_target = True
        if not use_target:
            end = max((n['end'] for n in track_notes), default=0.)
            shift = round(editor.clock.to_position(end) / step) - min_onset
        inserts = [dict(n, onset=n['onset'] + shift, op='insert', insert_id='ins_' + uuid4().hex[:16],
                        track_index=track) for n in notes]
        notice = tr('音符已粘贴到当前位置，可一次撤销。') if use_target else tr('音符已粘贴到轨道末尾，可一次撤销。')
        try:
            return self._commit_structural_edits(
                [*self.project.note_edits, *inserts], notice,
                selected=[n['insert_id'] for n in inserts])
        except ValueError as error:
            self._clipboard_notice(tr(str(error)))
            return False

    @Slot(result=bool)
    def pasteNotesFromCommonNote(self):
        return self._paste_commonnote_notes()

    @Slot(float, result=bool)
    def pasteNotesFromCommonNoteAt(self, seconds):
        return self._paste_commonnote_notes(float(seconds))

    def _adopt_draft(self, stored, *, projected=None):
        payload = stored['data']
        self.project = projected if projected is not None else _draft_projection(self.project, payload)
        self._portable_preferences_imported = False
        self._options = (copy_project_data({key: value for key, value in payload['options'].items()
                                           if key not in EDITOR_OPTION_KEYS})
                         if payload else self._new_project_defaults())
        self._preset = copy_project_data(payload['preset']) if payload else None
        self._confirmed = bool(payload and payload['confirmed'])
        self._regions = copy_project_data(payload['regions']) if payload else []
        studio = payload.get('studio', {}) if payload else {}
        self._studio_amounts = {**self._studio_amount_defaults(), 'loudness': self._options['dynamics_strength'],
                                **studio.get('amounts', {})}
        self._muted_regions = set(studio.get('muted_regions', ()))
        self._expression_gestures = copy_project_data(studio.get('expression_gestures', []))
        self._score_audit = {}
        self._host_readiness = {}
        self._native_locked_notes = (
            frozenset(self.project.score_editor.locked_ids)
            if self.project and self.project.score_editor else frozenset()
        )
        self._user_locked_notes = frozenset()
        self._user_unlocked_notes = frozenset()
        self.scoreAuditChanged.emit()
        self.hostReadinessChanged.emit()
        self._preset_review = self._draft_conflict = self._draft_review = None
        self._history.clear()
        self._autosave.cancel()
        self._draft_revision, self._dirty = stored['revision'], False
        self._plan, self._summary = None, ''
        if self._query:
            self._matches = self.project.matches(self._query)
            self._lyric_match_index = -1
            self.matchesChanged.emit()

    def _select_saved_tracks(self):
        project = self.project
        indices = self._options['track_indices'] or []
        self._selected = [key for key in project.editable if project.tracks[key]['index'] in indices]
        if not self._selected:
            self._selected = list(project.editable[:1])
        self._active = next(iter(self._selected), next(iter(project.tracks)))
        self._mode = 'single' if self._studio_active else ('multi' if len(self._selected) > 1 else 'single')
        self._score_tool = 'note'
        self._selected_region, self._selected_notes = '', ()

    @Slot(bool)
    def resolveDraftRecovery(self, use_local):
        review = self._draft_review
        if not review or not self.project:
            return
        self._draft_review = None
        self._clear_recovery_marker(review['marker'])
        if not use_local:
            clean = review.get('clean_project') or self.project.with_edits((), ())
            self._adopt_draft({'data': None, 'revision': self._draft_revision}, projected=clean)
            self._select_saved_tracks()
            self._left, self._span = _session_store.initial_viewport(self.project, self._active)
            self._refresh_studio_reference()
            self._schedule_studio_curves()
            self._studio_notice = tr('已还原到磁盘原文件。')
            self._dirty = True
            self._flush_draft()
            self._clear_recovery_marker(self._owned_recovery_marker)
            self.tracksChanged.emit()
            self.regionsChanged.emit()
            self._update_notes()
            self.viewportChanged.emit()
            self._settle_viewport()
            self.editingIssuesChanged.emit()
            self._refresh_review_from_draft()
        self.changed.emit()

    @Slot()
    def reloadLatestDraft(self):
        if not self.project or self.worker.kind or not self._flush_draft():
            return
        try:
            loaded = self._drafts.read(self.project, self.job, source=self._display_source)
            if loaded['exists']:
                self._adopt_draft(loaded)
                self.regionsChanged.emit()
                self._update_notes()
                self.parameterPlotChanged.emit()
                self.editingIssuesChanged.emit()
                self._refresh_review_from_draft()
                self.changed.emit()
        except (OSError, ValueError) as error:
            self._error(error)

    @Slot()
    def saveDraftRevision(self):
        if self.project and not self.worker.kind:
            self._dirty = True
            self._draft_epoch += 1
            self._autosave.schedule()
            self._flush_draft()

    @staticmethod
    def _read_review(job):
        from vwa.ui.quick_results import load_review_report

        return (load_review_report(job), {voice: resolve_review_audio_sources(job, voice)
                                          for voice in ('lead', 'backing', 'vocals')}) if job else ({}, {})

    def _load(self, path, job='', artifact=None, workshop=None, open_review=False, after_load=None):
        from vwa.ui.quick_results import load_prepared_style

        if self.worker.kind:
            if self.worker.kind in ('tuning-loading', 'tuning-load'):
                self.stopReviewAudio()
                self._pending_load = (path, job, artifact, workshop, open_review, after_load)
                self.worker.cancel()
                return True
            return False
        if not self._flush_draft():
            return False
        self.stopReviewAudio()
        self._pending_load = None
        sessions = (Path(job) / 'tuning-sessions') if job else self._session_parent

        def work(stop, _send):
            legacy = None
            if not job and sessions == self.root / 'cache/tuning-sessions':
                try:
                    legacy = validate_job_root(output_directory()) / 'tuning-sessions'
                except (OSError, ValueError):
                    pass
            review = (*self._read_review(job), load_phrase_data(job))
            value = _load_project(path, job, artifact, self._drafts, sessions, stop,
                                  legacy_sessions=legacy, review_score=bool(review[0].get('review_items')))
            from vwa.state.negotiation_summary import load_receipt
            project = value[0]
            project.negotiation_receipt = load_receipt(job, value[4])
            indices = [project.tracks[key]['index'] for key in project.editable]
            return (value, workflow.prepared_reference_handoff(job, path, indices),
                    workshop or load_prepared_style(job), review)

        def finish(result):
            value, handoff, profile, review = result
            self._install_loaded(value, job=job, artifact=artifact, display_source=path,
                                 reload_session=None, handoff=handoff, style_profile=profile,
                                 review_data=review, open_review=open_review and self._pending_load is None)
            if after_load and self._pending_load is None:
                after_load()
            if workshop and getattr(self.parent(), 'route', '') == 'tuning':
                self._show_prepared_workshop(job, profile)

        return self._command('loading', '正在读取工程、歌词和草稿…', work, finish)

    def _install_loaded(self, value, *, job, artifact, display_source, reload_session, handoff=None,
                        style_profile=None, review_data=None, open_review=False):
        from vwa.ui.quick_results import prepared_style_view

        project, stored, old_draft, session, receipt, warning = value
        clean_project = project
        marker = self._recovery_marker(project, job, display_source)
        was_ours = marker == self._owned_recovery_marker
        if not was_ours:
            self._clear_recovery_marker(self._owned_recovery_marker)
        review = None
        if stored.get('data') and not was_ours and marker.is_file():
            draft = stored['data']
            options = draft['options']
            review = {'marker': marker, 'stored': stored, 'clean_project': clean_project, 'summary': {
                'notes': len(options.get('note_edits', [])),
                'curves': len(options.get('pitch_strokes', []))
                    + len(draft.get('studio', {}).get('expression_gestures', [])),
                'phrases': len(draft['regions']),
            }}
        previous = old_draft['data']
        payload = stored['data']
        project = _draft_projection(project, payload)
        self.project, self.job, self.artifact = project, job, deepcopy(artifact)
        self.session, self.candidate = session, receipt
        self._display_source = str(display_source or project.project['path'])
        self._reload_session = Path(reload_session).resolve() if reload_session else None
        self._session_warning = warning
        self._saved_copy = ''
        self._adopt_draft(stored, projected=project)
        self._draft_review = review
        self._prepared_reference = handoff or {}
        self._parked_studio_references.clear()
        self._prepared_style = prepared_style_view(job, style_profile)
        self.preparedStyleProfileChanged.emit()
        self._unbound_prepared_references.clear()
        if self._prepared_reference.get('tier') in ('pitch_only', 'full_reference') and not payload:
            strength = self._prepared_reference['strength']
            self._studio_amounts['loudness'] = strength
            self._options = engine.settings({'dynamics_strength': strength, 'expression_density': 'original',
                                             **self._prepared_reference.get('options', {})})
            self._portable_preferences_imported = False
        self._studio_reference, self._studio_notice = '', ''
        self._reference_points = []
        self._studio_plot, self._studio_expression = {}, {}
        self._visual_note_cache.clear()
        self.clearNoteGhost()
        self.studioCurvesChanged.emit()
        self.studioReferencePitchChanged.emit()
        self._external_changed = False
        self.externalChangeChanged.emit()
        self._watch_editor()
        # Obsolete v1 legacy region drafts no longer lock the editor (Wave T2 A6).
        self._legacy = None
        self._legacy_revision = None
        if previous and not (previous.get('mode') == 'regions' and previous['style_regions']):
            self._options.update(deepcopy(previous['tool']))
            self._options['track_indices'] = previous['track_indices'] or None
        self._select_saved_tracks()
        self._refresh_studio_reference()
        self.setStudioPanelMode('reference' if self._studio_reference or self.studioModeKey == 'reference' else 'style')
        self._left, self._span = _session_store.initial_viewport(project, self._active)
        self._start = self._end = project.minimum
        self._query, self._matches = '', []
        self._lyric_match_index = -1
        self._plan, self._summary = None, ''
        self._parameter_style = {}
        self._plot_cache = (None, {})
        self._lyric_batch = None
        self._edit_issue = None
        self._install_review(*(review_data or ({}, {})))
        self.state = 'ready'
        self._candidate_stale = bool(receipt)
        if receipt:
            try:
                options, preset = self._execution()
                old_preset = receipt.get('preset_binding')
                self._candidate_stale = (receipt.get('historical') is True
                                         or editor_options(receipt.get('options', {})) != options
                                         or old_preset != preset)
            except (ValueError, TypeError, KeyError):
                self._candidate_stale = True
        if warning and receipt and receipt.get('historical'):
            self.message = tr('历史候选已安全保留，但回执或来源未通过当前核验；可打开核对，不能登记。') + ' ' + tr(warning[:900])
        elif warning:
            self.message = tr('已恢复会话；部分编辑意图无法在当前工程中完整表达。') + ' ' + tr(warning[:900])
        elif receipt and self._candidate_stale:
            self.message = tr('已恢复会话；当前编辑意图与原候选不同，原候选文件仍保留。')
        elif self._portable_preferences_imported:
            self.message = tr('已沿用旧版可移植调音偏好；参考音频、校准、路径和轨道选择不会跨工程带入。')
        elif reload_session:
            self.message = tr('已恢复保存的处理记录和可表达的编辑设置，可继续生成工程。')
        elif project.project.get('format_notice'):
            self.message = tr(project.project['format_notice'])
        else:
            self.message = tr('请先选择乐句。')
        self.tracksChanged.emit()
        self.matchesChanged.emit()
        self.regionsChanged.emit()
        self._update_notes()
        self.viewportChanged.emit()
        self.beatMarksChanged.emit()
        self.parameterPlotChanged.emit()
        self.editingIssuesChanged.emit()
        if open_review and getattr(self.parent(), 'route', 'tuning') == 'tuning':
            self.setReviewPanelOpen(True)

    def _resume(self, session):
        from vwa.ui.quick_results import load_prepared_style

        if self.worker.kind or not self._flush_draft():
            return
        self.stopReviewAudio()

        def work(stop, _send):
            from vwa.state.negotiation_summary import load_receipt
            value = resume_project(session, self._drafts, stop)
            project = value[0]
            project.negotiation_receipt = load_receipt(value[7], value[4])
            indices = [project.tracks[key]['index'] for key in project.editable]
            return (value, workflow.prepared_reference_handoff(value[7], value[6], indices),
                    load_prepared_style(value[7]), (*self._read_review(value[7]), load_phrase_data(value[7])))

        def finish(result):
            value, handoff, profile, review = result
            self._install_loaded(value[:6], job=value[7], artifact=None, display_source=value[6],
                                 reload_session=value[3], handoff=handoff, style_profile=profile, review_data=review)

        self._command('loading-session', '正在核验调音会话、来源、回执和编辑意图…', work, finish)

    @Slot()
    def reloadProject(self):
        if not self.project or self.worker.kind or not self._flush_draft():
            return
        if self._reload_session:
            self._resume(self._reload_session)
        else:
            self._load(self.project.project['path'], self.job, self.artifact)

    @Slot()
    def clearProject(self):
        """Unload the current tuning project and stop any review audio preview."""
        if self._closed or self.worker.kind:
            return
        if hasattr(self, 'stopReviewAudio'):
            self.stopReviewAudio()
        if hasattr(self, '_review_preview') and self._review_preview is not None:
            self._review_preview.stop()
        if self.project or self.job or self._display_source:
            self.load_song_project('', '')

    def load_song_project(self, source, song):
        if source:
            self._load(source, str(song or ''))
        elif self._flush_draft():
            self._clear_recovery_marker(self._owned_recovery_marker)
            self._draft_review = None
            self.project, self.job, self.artifact = None, '', None
            self.session, self.candidate = None, None
            self._display_source = self._saved_copy = ''
            self._prepared_reference, self._studio_reference, self._reference_points = {}, '', []
            self._parked_studio_references.clear()
            self.setStudioPanelMode('style')
            self._prepared_style = {'available': False}
            self.preparedStyleProfileChanged.emit()
            self._unbound_prepared_references.clear()
            self.studioReferencePitchChanged.emit()
            self._reload_session = None
            self._query = self._selected_region = ''
            self._selected_notes = ()
            self._notes, self._regions, self._matches = [], [], []
            self._history.clear()
            self._install_review({}, {})
            self._watch_editor()
            self.state = 'idle'
            self.changed.emit()

    @Slot('QVariantList', result=bool)
    def canDropProject(self, urls):
        if self.worker.kind or len(urls) != 1:
            return False
        url = urls[0] if isinstance(urls[0], QUrl) else QUrl(str(urls[0]))
        if not url.isLocalFile():
            return False
        path = Path(url.toLocalFile())
        return path.suffix.casefold() in workflow.TUNING_SUFFIXES and path.is_file()

    @Slot(QUrl)
    def chooseProject(self, url):
        if url.isLocalFile():
            self._load(str(Path(url.toLocalFile()).resolve()))

    def accept_task(self, job, artifact, *, openReview=False):
        if artifact['available'] and Path(artifact['path']).suffix.casefold() in workflow.TUNING_SUFFIXES:
            return self._load(artifact['path'], str(Path(job).resolve()), artifact, open_review=openReview)
