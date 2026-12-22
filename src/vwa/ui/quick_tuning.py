"""Application-owned Quick tuning workflow. QML observes state and sends commands."""

from copy import deepcopy
from datetime import datetime
from functools import cached_property
import json
import logging
import math
from pathlib import Path
from threading import Event
from time import monotonic
from uuid import uuid4
from typing import Any, Callable

from PySide6.QtCore import QFileSystemWatcher, QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from vwa.app.common import DATA_ROOT, ROOT, atomic_json, file_hash, native_path, output_directory, validate_job_root, workspace_state
from vwa.app.i18n import tr
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.formats import commonnote
from vwa.formats.project_io import copy_project_data
from vwa.tuning.tuning_clock import SV_QUARTER
from vwa.tuning.preset_documents import PresetError
from vwa.tuning.review_audio_preview import ReviewAudioPreview, resolve_review_audio_sources
from vwa.state.preset_store import PresetStore
from vwa.tuning import style_catalog
from vwa.state.undo_stack import AutoSave
from vwa.ui.quick_undo import QtUndoHistory
from vwa.state.project_state import song_directory, song_writes
from vwa.tuning.preset_documents import freeze_recipe
from vwa.tuning.style_patch import recipe_has_pitch
from vwa.tuning.style_presets import DETAIL_DEFAULTS, region_settings, time_range_settings
from vwa.tuning import tuning_engine as engine
from vwa.tuning.tuning_execution import EDITOR_OPTION_KEYS, PRESERVE_FOR_EDIT, editor_options
from vwa.tuning.tuning_note_detail import DETAILS
from vwa.tuning.tuning_pitch_layer import (EDGE_SECONDS, FORMATS as DRAW_FORMATS, MAX_CENTS, MIN_STROKE_SECONDS,
                                UNSUPPORTED as DRAW_UNSUPPORTED)
from vwa.tuning.tuning_score_edits import FORMATS as SCORE_EDIT_FORMATS, UNSUPPORTED as SCORE_EDIT_UNSUPPORTED
from vwa.tuning.tuning_score_edits import normalize_edits, plan_merge_notes
from vwa.tuning.tuning_timeline import (ProjectNotes, TuningState, batch_lyric_row, draft_options, freeze_plan,
                             normalize_timeline_draft)
from vwa.tuning.tuning_execution import make_document, plan_application
from vwa.tuning.tuning_expression_helpers import REFERENCE_DETAIL_DEFAULTS
from vwa.tuning import tuning_timeline as _session_store
from vwa.tuning.tuning_timeline import (
    SourceChanged,
    draft_projection as _draft_projection,
    load_project as _load_project,
    preview_project as _preview,
    read_json_file as _read_json_file,
    session_candidate as _session_candidate,
    stop_check as _stop_check,
    verify_input as _verify_input,
)
from vwa.tuning import tuning_workflow as workflow
from vwa.ui.quick_work import SHUTDOWN_TIMEOUT, wait_for_lanes


_REFERENCE_FLAGS = tuple('reference_' + name for name in engine.REFERENCE)
_SOURCES = ('preserve', 'reference', 'retained')
_PORTABLE_PREFERENCE_KEYS = frozenset(('performance_style', 'style_strength', 'style_pitch', 'style_detail',
                                       'style_technique', 'technique_strength', 'technique_pitch',
                                       'dynamics_strength', 'expression_density'))
_SETTING_KEYS = _REFERENCE_FLAGS + (*REFERENCE_DETAIL_DEFAULTS, 'dynamics_strength', 'expression_density', 'style_technique',
                                   'technique_strength', 'technique_pitch')
_LOG = logging.getLogger(__name__)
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


def _session_intent(session, project):
    return _session_store.session_intent(session, project, default_options_fn=QuickTuning._defaults)


def _resume_project(session, edits, stop):
    from vwa.ui.quick_results import load_review_report

    return _session_store.resume_project(
        session, edits, stop, default_options_fn=QuickTuning._defaults,
        has_review=lambda job: bool(load_review_report(job).get('review_items')))


from vwa.ui.quick_tuning_studio import QuickTuningStudioMixin
from vwa.ui.quick_tuning_review import QuickTuningReviewMixin
from vwa.ui.quick_tuning_edits import QuickTuningEditsMixin
from vwa.ui.quick_tuning_presets import QuickTuningPresetsMixin

FIELD_LABELS = dict(onset='起点（原生刻度）', duration='时长（原生刻度）', pitch='音高', lyric='歌词',
                    lyric_kind='歌词类型', fine_tune_cents='微调（音分）', pronunciation='发音', phonemes='音素',
                    enabled='启用', start_ms='起点（毫秒）', fade_in_ms='渐入（毫秒）', fade_out_ms='渐出（毫秒）',
                    depth_cents='深度（音分）', frequency_hz='频率（Hz）', period_ms='周期（毫秒）',
                    phase_rad='相位（弧度）', modulation='调制', offset_ms='偏移（毫秒）', left_ms='左侧（毫秒）',
                    right_ms='右侧（毫秒）', left_depth_cents='左侧深度（音分）', right_depth_cents='右侧深度（音分）',
                    drift_cents='漂移（音分）', velocity='力度', opening='开口度', breathiness='气声',
                    vocal_mode='声线模式', voice_color='音色', take_id='演唱版本 ID')


class QuickTuning(QuickTuningStudioMixin, QuickTuningReviewMixin, QuickTuningEditsMixin, QuickTuningPresetsMixin, QObject):
    showNegotiation = Signal()
    _review_receipt = False

    def request_negotiation(self):
        self._review_receipt = True
        self.setReviewPanelOpen(False)
        self.showNegotiation.emit()

    @Slot(result=bool)
    def takeNegotiationRequest(self):
        requested = self._review_receipt
        self._review_receipt = False
        return requested

    changed = Signal()
    notesChanged = Signal()
    matchesChanged = Signal()
    tracksChanged = Signal()
    regionsChanged = Signal()
    catalogChanged = Signal()
    presetLibraryChanged = Signal()
    noteLocated = Signal(int, str, str)
    studioCurvesChanged = Signal()
    studioReferencePitchChanged = Signal()
    externalChangeChanged = Signal()
    viewportChanged = Signal()
    beatMarksChanged = Signal()
    parameterPlotChanged = Signal()
    selectionChanged = Signal()
    lyricBatchChanged = Signal()
    pitchCurvesChanged = Signal()
    editingIssuesChanged = Signal()
    editStatusChanged = Signal()
    reviewChanged = Signal()
    reviewFocusChanged = Signal()
    reviewAudioChanged = Signal()
    referenceTransportChanged = Signal()
    gpuCurveRevisionChanged = Signal()

    @cached_property
    def _timeline_controller(self):
        from vwa.ui.quick_tuning_canvas import TuningTimelineController
        return TuningTimelineController(self)

    @Property(QObject, constant=True)
    def timeline(self):
        return self._timeline_controller

    def __init__(self, parent, worker, *, root=DATA_ROOT):
        super().__init__(parent)
        self._audio_focus = getattr(parent, 'audio_focus', None)
        if self._audio_focus is not None:
            self._audio_focus.register('tuning_review', self.stopReviewAudio)
        self._piano_tone = getattr(parent, 'piano_tone', None)
        if self._piano_tone is None:
            from vwa.ui.quick_piano_tone import PianoTonePreview
            self._piano_tone = PianoTonePreview()
        self._transport_start = 0.0
        self._transport_wall = 0.0
        self._transport_end = 0.0
        self._transport_active = False
        self.worker, self.root = worker, Path(root)
        self.project = None
        self.job, self.artifact = '', None
        self.session, self.candidate = None, None
        self._session_parent = self.root / 'cache/tuning-sessions'
        self._display_source = ''
        self._session_warning = ''
        self._portable_preferences_imported = False
        self._reload_session = None
        self._tuning_tasks = []
        self._tuning_task_projects = []
        self._selected_tuning_task = ''
        self._task_picker_message = ''
        self._saved_copy = ''
        self.state, self.message = 'idle', ''
        self._candidate_stale = False
        self._plan = None
        self._summary = ''
        self._confirmed = False
        self._preset = None
        self._preset_review = None
        self._mode, self._active, self._selected = 'single', '', []
        self._score_tool = 'note'
        self._parameter_style = {}
        self._plot_cache = (None, {})
        self._lyric_batch = None
        self._edit_issue = None
        self._start, self._end, self._left, self._span = 0., 0., 0., 18.
        self._selected_region = ''
        self._selected_notes = ()
        self._selection_key = None
        self._draft_folder_cache = (None, None)
        self._query = ''
        self._matches, self._notes, self._regions = [], [], []
        self._lyric_match_index = -1
        self._history = QtUndoHistory(32, parent=self)
        self._history.stack.indexChanged.connect(self._invalidate_undo_action)
        self._review_items = {}
        self._review_summary = {}
        self._review_resolved = frozenset()
        self._review_panel_open = False
        self._review_filter, self._review_active = 'all', ''
        self._review_audio_mode = 'dry'
        self._review_sources = {}
        self._review_end = 0.
        self._review_notice = ''
        self._review_preview = ReviewAudioPreview(
            hardware_playback=QGuiApplication.platformName() not in ('offscreen', 'minimal', 'headless'))
        self._review_audio_request = None
        self._view_preferences_file = self.root / 'cache/quick-tuning-view.json'
        self._view_preferences = self._load_view_preferences()
        self._options = self._defaults()
        self._legacy = None
        self._legacy_revision = None
        self._draft_revision = None
        self._dirty = False
        self._draft_epoch = 0
        self._draft_write_done = None
        self._draft_write_started = None
        self._draft_flush_lane = None
        self._draft_saved_at = ''
        self._draft_conflict = None
        self._draft_review = None
        self._owned_recovery_marker = None
        self._drafts = TuningState(self.root)
        self._library = PresetStore(self.root / 'user-presets')
        self._presets = {}
        self._autosave = AutoSave(QTimer(self), self._save_current_tuning)
        self.worker.changed.connect(self.changed)
        self._studio_active = False
        self._studio_stamp = 0
        self._studio_content_stamp = 0
        self._studio_plot_window = None
        self._studio_prepared = None
        self._curve_interaction_end = 0.0
        self._studio_plot = {}
        self._ghost_transforms = {}
        self._ghost_plot = None
        self._ghost_expression = None
        self._visual_note_cache = {}
        self._studio_expression = {}
        self._expression_gestures = []
        self._studio_reference = ''
        self._studio_panel_mode = 'style'
        self._parked_studio_references = {}
        self._prepared_reference = {}
        self._prepared_style = {'available': False}
        self._unbound_prepared_references = set()
        self._reference_points = []
        self._studio_amounts = self._studio_amount_defaults()
        self._muted_regions = set()
        self._studio_notice = ''
        self._external_changed = False
        self._pending_load = None
        self._editor_watch = QFileSystemWatcher(self)
        self._editor_watch.fileChanged.connect(self._editor_saved)
        self._editor_watch.directoryChanged.connect(self._editor_saved)
        self._editor_retry = QTimer(self)
        self._editor_retry.setSingleShot(True)
        self._editor_retry.setInterval(75)
        self._editor_retry.timeout.connect(lambda: self._editor_saved(''))
        from vwa.ui.quick_work import WorkerLane

        self._curve_worker = WorkerLane(self, 'tuning-curves', needs_scipy=True)
        self._review_audio_worker = WorkerLane(self, 'tuning-review-audio', needs_scipy=True)
        self._preset_worker = WorkerLane(self, 'tuning-presets')
        self._presets_pending = False
        self._closed = False
        self._review_audio_timer = QTimer(self)
        self._review_audio_timer.setInterval(45)
        self._review_audio_timer.timeout.connect(self._poll_review_audio)
        self._curve_timer = QTimer(self); self._curve_timer.setSingleShot(True); self._curve_timer.setInterval(120); self._curve_timer.timeout.connect(self._render_studio_curves)
        self._viewport_settle = QTimer(self); self._viewport_settle.setSingleShot(True); self._viewport_settle.setInterval(120); self._viewport_settle.timeout.connect(self._settle_viewport)
        self._notes_window = None
        self._selection_notify = QTimer(self)
        self._selection_notify.setSingleShot(True)
        self._selection_notify.timeout.connect(self._publish_selection)
        self.changed.connect(self._publish_selection)
        self.changed.connect(self.lyricBatchChanged)
        self.changed.connect(self.editStatusChanged)
        self.reviewChanged.connect(self.editingIssuesChanged)
        self._gpu_curve_revision = 0
        self._gpu_segment_cache = {}
        self.studioCurvesChanged.connect(self._bump_gpu_curves)
        self.studioReferencePitchChanged.connect(self._bump_gpu_curves)
        self.parameterPlotChanged.connect(self._bump_gpu_curves)
        self.pitchCurvesChanged.connect(self._bump_gpu_curves)
        self.notesChanged.connect(self._bump_gpu_curves)
        self.beatMarksChanged.connect(self._bump_gpu_curves)
        bridge_task_changed = getattr(parent, 'taskChanged', None)
        if bridge_task_changed is not None:
            bridge_task_changed.connect(self._bridge_tasks_changed)

    @staticmethod
    def _defaults():
        return engine.settings({'performance_style': style_catalog.DEFAULT_NEW_STYLE_ID, 'style_pitch': False,
                                'expression_density': 'original'})

    def _new_project_defaults(self):
        self._portable_preferences_imported = False
        try:
            legacy = workspace_state().get('tuning', {}).get('preferences', {})
        except (AttributeError, OSError, TypeError, ValueError):
            legacy = {}
        portable = {k: deepcopy(legacy[k]) for k in _PORTABLE_PREFERENCE_KEYS if k in legacy} if isinstance(legacy, dict) else {}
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

    @property
    def _origin(self):
        return self.project.project.get('candidate_origin') if self.project else None

    @property
    def _targets(self):
        if not self.project:
            return []
        if self._mode == 'single' and not self._studio_active:
            return [self._active] if self._active in self.project.editable else []
        return [key for key in self._selected if key in self.project.editable]

    def _indices(self, *, segments=False):
        regions = [row for row in self._regions if row['id'] not in self._muted_regions]
        keys = ([row['track_id'] for row in regions] if segments and regions else self._targets)
        return sorted({self.project.tracks[key]['index'] for key in keys}) if self.project else []

    def _source_mode_reason(self, mode, indices):
        if not self.project or mode == 'preserve':
            return ''
        return self.project.source_reason(mode, indices)

    def _execution(self):
        if not self.project:
            raise ValueError('请先载入调音工程。')
        if self._origin and not self._confirmed:
            raise ValueError('请确认是否把已生成的候选当作新基线。')
        if self._legacy:
            raise ValueError('请先处理这个工程的旧版草稿。')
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
        return self._autosave.flush()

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
        from types import SimpleNamespace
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
        if self.project and not self._legacy:
            self._draft_epoch += 1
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

    @Slot(result=bool)
    def pasteNotesFromCommonNote(self):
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
        # Preserve gaps within the phrase and append without overlapping existing notes.
        end = max((n['end'] for n in self.project.notes.values() if n['trackId'] == self._active), default=0.)
        shift = round(editor.clock.to_position(end) / step) - min(n['onset'] for n in notes)
        inserts = [dict(n, onset=n['onset'] + shift, op='insert', insert_id='ins_' + uuid4().hex[:16],
                        track_index=track) for n in notes]
        try:
            return self._commit_structural_edits(
                [*self.project.note_edits, *inserts], tr('音符已粘贴到轨道末尾，可一次撤销。'),
                selected=[n['insert_id'] for n in inserts])
        except ValueError as error:
            self._clipboard_notice(tr(str(error)))
            return False

    def _error(self, error):
        if isinstance(error, SourceChanged):
            self._plan, self._summary = None, ''
            self._candidate_stale = bool(self.candidate)
        self.state = 'cancelled' if isinstance(error, InterruptedError) else 'failed'
        self.message = tr(str(error)[:1400])
        self.changed.emit()

    def _command(self, kind, label, work, finish):
        if self.worker.kind:
            return False
        self.state, self.message = kind, tr(label)
        self.changed.emit()

        def progress(text):
            self.message = tr(str(text))
            self.changed.emit()

        result = ['succeeded', '']

        def complete(value, error):
            if error is not None:
                if not (isinstance(error, InterruptedError) and self._pending_load is not None):
                    self._error(error)
            else:
                try:
                    finish(value)
                except (ValueError, OSError, TypeError, KeyError) as failure:
                    result[:] = ['cancelled' if isinstance(failure, InterruptedError) else 'failed', failure]
                    self._error(failure)
                self.changed.emit()
            if self._pending_load is not None and not getattr(self, '_closed', False):
                pending = self._pending_load
                self._pending_load = None
                QTimer.singleShot(0, lambda p=pending: self._load(*p))

        return self.worker.start('tuning-' + kind, work, complete, progress, label=label, outcome=lambda _value: result)

    @Slot(str, result=str)
    def text(self, source):
        return tr(source)

    def _selected_region_info(self):
        row = self._region(self._selected_region)
        if not row or not self.project:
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
        track_meta = self.project.tracks.get(row['track_id'], {})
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
            'enabled': row['id'] not in self._muted_regions,
        }

    def _draft_folder(self):
        key = self._display_source, self.job
        if self._draft_folder_cache[0] != key:
            jobs = output_directory() if self.root.resolve() in (ROOT.resolve(), DATA_ROOT.resolve()) else self.root / 'jobs'
            folder = song_directory(self._display_source, jobs, job=self.job) if self._display_source else jobs
            self._draft_folder_cache = key, folder
        return self._draft_folder_cache[1]

    @Property('QVariantMap', notify=editStatusChanged)
    def editStatus(self):
        return {
            'pitchStrokeCount': len(self.project.pitch_strokes) if self.project else 0,
            'canUndoRegions': self._history.can_undo, 'canRedoRegions': self._history.can_redo,
            'draftDirty': self._dirty, 'draftSavedAt': self._draft_saved_at,
            'draftReview': self._draft_review['summary'] if self._draft_review else {},
        }

    @Property('QVariantMap', notify=selectionChanged)
    def selection(self):
        identity = self._selected_notes[-1] if self._selected_notes else ''
        return {
            'start': self._start, 'end': self._end,
            'noteIds': list(self._selected_notes), 'noteId': identity, 'regionId': self._selected_region,
        }

    @Slot(result='QVariantMap')
    def currentSelectionNote(self):
        return self.project.notes.get(self._selected_notes[-1], {}) if self.project and self._selected_notes else {}

    @Slot(result='QVariantMap')
    def inspectorSelection(self):
        from vwa.tuning.desktop_score import note_fields
        region = self._region(self._selected_region)
        fields = note_fields(self.project, self._selected_notes[-1]) if self.project and self._selected_notes else []
        for field in fields:
            field['label'] = tr(FIELD_LABELS.get(field['key'].split('.')[-1], field['key']))
        return {
            'fields': fields,
            'note': self._selected_note_view(), 'region': self._selected_region_info(),
            'brush': _view_brush(self._brush(region['recipe'])) if region else {},
        }

    def _publish_selection(self):
        identity = self._selected_notes[-1] if self._selected_notes else None
        note = self.project.notes.get(identity) if identity and self.project else None
        patch = self.project.note_patches.get(identity) if note else None
        region = self._region(self._selected_region)
        key = (self._start, self._end, self._selected_notes, note, patch, region,
               self._selected_region in self._muted_regions)
        if key != self._selection_key:
            self._selection_key = key
            self.selectionChanged.emit()

    @Property('QVariantMap', notify=changed)
    def view(self):
        result = build_view(
            busy=bool(self.worker.kind),
            project_obj=self.project,
            candidate=self.candidate,
            preset=self._preset,
            regions=self._regions,
            targets=self._targets,
            legacy=self._legacy,
            draft_conflict=self._draft_conflict,
            draft_review=self._draft_review,
            session=self.session,
            job=self.job,
            session_parent=self._session_parent,
            lyric_match_scope=self._lyric_match_scope(),
            lyric_match_index=self._lyric_match_index,
            active_track=self._active,
            options=self._options,
            indices_fn=self._indices,
            source_mode_reason_fn=self._source_mode_reason,
            score_block=self._score_block(),
            pitch_block=self._pitch_block(),
            selected_region=self._selected_region,
            selected_region_info=self._selected_region_info(),
            style_brush=self._brush(),
            display_source=self._display_source,
            mode=self._mode,
            selected_tracks=self._selected,
            score_tool=self._score_tool,
            selected_note_view=self._selected_note_view(),
            selected_notes=self._selected_notes,
            lyric_context=self._lyric_context(),
            query=self._query,
            start=self._start,
            end=self._end,
            left=self._left,
            span=self._span,
            state=self.state,
            message=self.message,
            region_undo=self._history.can_undo,
            region_redo=self._history.can_redo,
            view_preferences=self._view_preferences,
            origin=self._origin,
            confirmed=self._confirmed,
            plan=self._plan,
            candidate_stale=self._candidate_stale,
            saved_copy=self._saved_copy,
            summary=self._summary,
            drafts_root=self._draft_folder(),
            preset_review=self._preset_review,
            file_url_fn=lambda path: QUrl.fromLocalFile(strip_extended_prefix(path)),
            draft_dirty=self._dirty,
            draft_saved_at=self._draft_saved_at,
        )
        result['negotiationReceipt'] = getattr(self.project, 'negotiation_receipt', {})
        result['sharedConflict'] = self.message == 'SHARED_SCOPE_REQUIRED'
        return result

    @Property(QObject, constant=True)
    def studio(self):
        return self.parent()

    @cached_property
    def _style_board(self):
        from vwa.ui.quick_style_board import QuickStyleBoard
        board = QuickStyleBoard(self)
        self.selectionChanged.connect(board.boardChanged)
        return board

    @Property(QObject, constant=True)
    def styleBoard(self):
        return self._style_board

    preparedStyleProfileChanged = Signal()

    @Property('QVariantMap', notify=preparedStyleProfileChanged)
    def preparedStyleProfile(self):
        return {**self._prepared_style, 'saved': self.has_prepared_style(self._prepared_style.get('recipeId'))}


    @Property(str, notify=changed)
    def studioReference(self):
        return self._studio_reference

    studioPanelModeChanged = Signal()

    @Property(str, notify=studioPanelModeChanged)
    def studioPanelMode(self):
        return self._studio_panel_mode


    @Property(bool, notify=changed)
    def studioReferenceFromPreparation(self):
        return any(row['path'] == self._studio_reference
                   for row in self._prepared_reference.get('sources', {}).values())

    @Property(bool, notify=changed)
    def studioPreparedReferenceRetained(self):
        applied = self._prepared_reference.get('applied', {})
        return (self.studioModeKey != 'reference'
                and any(applied.get(index) for index in self._studio_indices()))

    @Property(bool, notify=changed)
    def studioHasPreparedLead(self):
        return self._prepared_lead() is not None


    @Property(str, notify=changed)
    def studioNotice(self):
        return self._studio_notice

    @Property(str, notify=changed)
    def lastExportPath(self):
        return self._saved_copy


    @Property('QVariantMap', notify=notesChanged)
    def trackOverview(self):
        if not self.project:
            return {}
        span = max(.01, self._span)
        first, last = self._left, self._left + span
        overview = {}
        for key in self.project.tracks:
            rows = self.project.visible((key,), first, last)
            if len(rows) > 400:
                rows = [rows[round(i * (len(rows) - 1) / 399)] for i in range(400)]
            low = min((row['pitch'] for row in rows), default=0)
            spread = max(1, max((row['pitch'] for row in rows), default=0) - low)
            overview[key] = [[(max(first, row['start']) - first) / span,
                              (min(last, row['end']) - max(first, row['start'])) / span,
                              (row['pitch'] - low) / spread] for row in rows]
        return overview

    @Property('QVariantMap', notify=changed)
    def studioAmounts(self):
        return {**self._studio_amounts, 'strength': self._options['style_strength']}

    @Property('QVariantMap', notify=changed)
    def studioReferenceDefaults(self):
        return self._studio_amount_defaults()


    @Property('QVariantList', notify=catalogChanged)
    def studioStyles(self):
        return [{'id': key, 'label': row['name']} for key, row in self._presets.items()
                if row['type'] == 'style_recipe']

    @Property(str, notify=changed)
    def studioStyle(self):
        recipe = self._options.get('style_recipe')
        doc = recipe['document'] if recipe else None
        return doc['id'] + '@' + doc['version'] if doc else self._options['performance_style']


    @Property(str, notify=changed)
    def studioModeKey(self):
        if self._options['expression_mode'] == 'reference':
            return 'reference'
        if (self._options.get('performance_style') == style_catalog.DEFAULT_STYLE_ID
                and self._options.get('style_technique') == style_catalog.DEFAULT_TECHNIQUE_ID
                and not self._options.get('style_recipe')):
            return 'preserve'
        return 'style'


    @Property(str, notify=changed)
    def studioReferenceReason(self):
        return tr(self._studio_reference_reason()) if self.project else ''

    @Property('QVariantList', notify=changed)
    def studioReferenceControls(self):
        if not self.project or self._studio_reference_reason():
            return []
        return list(self.project.reference_controls(self._studio_indices()))

    @Property('QVariantList', notify=changed)
    def studioReferenceDetails(self):
        if not self.project or self._studio_reference_reason():
            return []
        format = self.project.project['format']
        if format == 'svp':
            return list(REFERENCE_DETAIL_DEFAULTS)
        if format == 'ustx':
            return ['reference_phoneme_timing']
        if format == 'acep':
            return ['reference_falsetto']
        return []

    @Property(bool, notify=changed)
    def studioCanRebuildReferencePitch(self):
        if self.project and self.project.project.get('format') != 'svp' and not self.project.note_edits:
            return False
        return bool(set(self._studio_indices()) & self._prepared_reference.get('measured_pitch', {}).keys())


    @Property('QVariantList', notify=studioReferencePitchChanged)
    def studioReferencePitch(self):
        points = self._reference_points
        if not points:
            return []
        # Paths contain silent markers. Slice by the known regular sample grid.
        step = getattr(self, '_reference_step', None)
        if step:
            start = max(0, int(self._left / step) - 1)
            end = int((self._left + self._span) / step) + 2
            return points[start:end]
        return points


    @Property(bool, notify=externalChangeChanged)
    def externalChange(self):
        return self._external_changed


    @Property(int, notify=gpuCurveRevisionChanged)
    def gpuCurveRevision(self):
        return self._gpu_curve_revision


    @Property('QVariantMap', notify=studioCurvesChanged)
    def studioPitch(self):
        return self._studio_plot

    @Property('QVariantMap', notify=studioCurvesChanged)
    def studioExpression(self):
        return self._studio_expression


    @Property('QVariantList', notify=tracksChanged)
    def tracks(self):
        from vwa.tuning import tuning_viewmodel as _vm
        return _vm.build_track_rows(self.project, tr)

    @Property('QVariantList', constant=True)
    def styles(self):
        from vwa.tuning import tuning_viewmodel as _vm
        return _vm.build_style_catalog_rows(style_catalog, tr)

    @Property('QVariantList', constant=True)
    def techniques(self):
        from vwa.tuning import tuning_viewmodel as _vm
        return _vm.build_technique_catalog_rows(style_catalog, tr)

    @Property('QVariantList', notify=changed)
    def bindings(self):
        from vwa.tuning import tuning_viewmodel as _vm
        return _vm.build_binding_rows(self.project, self._options, self._indices(segments=True))

    @Property('QVariantList', notify=changed)
    def tuningTasks(self):
        return list(self._tuning_tasks)

    @Property('QVariantList', notify=changed)
    def tuningTaskProjects(self):
        return list(self._tuning_task_projects)

    @Property(str, notify=changed)
    def tuningTaskMessage(self):
        return self._task_picker_message


    @Property('QVariantList', notify=regionsChanged)
    def regions(self):
        if not self.project:
            return []
        result = []
        for row in self._regions:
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
            result.append({'id': row['id'], 'trackId': key, 'trackName': self.project.tracks[key]['name'],
                           'start': recipe['start'], 'end': recipe['end'], 'style': style,
                           'label': label, 'color': color, 'strength': recipe['strength'],
                           'enabled': row['id'] not in self._muted_regions})
        return result

    @Property('QVariantList', notify=matchesChanged)
    def matches(self):
        return self._matches

    @Property('QVariantList', notify=notesChanged)
    def notes(self):
        return self._notes

    @Property('QVariantList', notify=pitchCurvesChanged)
    def pitchCurves(self):
        if not self.project or not self.project.pitch_strokes:
            return []
        layer = self.project.pitch_layer
        track = self.project.tracks[self._active]['index']
        visible = {row['note_id'] for row in self.project.pitch_strokes if layer.notes[row['note_id']].track == track}
        return layer.display(self.project.pitch_strokes, self.project.note_patches, visible)

    @Property('QVariantMap', notify=parameterPlotChanged)
    def parameterPlot(self):
        if not self.project or self._mode != 'single' or not self._view_preferences['parameter_open']:
            return {}
        style_ref = self._parameter_style
        # Use identity (with strong ref held below) so dict comparison never invokes
        # NumPy ndarray equality on Curve dataclasses.
        key = self.project.pitch_layer, self.project.note_patches, self._active, self._left, self._span, id(style_ref)
        if key != self._plot_cache[0]:
            focused = [note for note in self._notes if note['trackId'] == self._active]
            plot = self.project.pitch_layer.plot(focused, self._left, self._left + self._span, style_ref,
                                                 self.project.note_patches)
            self._plot_cache = key, plot
            self._plot_style_ref = style_ref
        return self._plot_cache[1]

    @Property('QVariantList', notify=beatMarksChanged)
    def beatMarks(self):
        division = self._view_preferences['beat_division']
        clock = self.project.score_editor.clock if self.project else None
        if not division or clock is None:
            return []
        return clock.marks(clock.to_position(self._left), clock.to_position(self._left + self._span), division)

    @Slot(float, result=float)
    def snapBeat(self, seconds):
        division = self._view_preferences['beat_division']
        clock = self.project.score_editor.clock if self.project else None
        if not division or clock is None or not self._view_preferences['snap'] or not math.isfinite(seconds):
            return seconds
        position = clock.to_position(max(self.project.minimum, min(self.project.maximum, seconds)))
        return clock.to_seconds(clock.snap(position, division))

    @Property('QVariantList', notify=catalogChanged)
    def presets(self):
        return [{'key': key, 'label': (tr('风格 · ') + row['name'] + ' · v' + row['version']
                                      if row['type'] == 'style_recipe' else row['name'])}
                for key, row in self._presets.items()]


    def _update_notes(self, *, schedule_curves=True, notify_pitch=True):
        if self.project:
            keys = [self._active] if self._mode == 'single' else list(dict.fromkeys([self._active, *self.project.tracks]))
            pad = max(2.0, self._span * 0.75); lo, hi = max(self.project.minimum, self._left - pad), min(self.project.maximum, self._left + self._span + pad)
            self._notes, self._notes_window = self.project.visible(keys, lo, hi), (lo, hi)
        else:
            self._notes, self._notes_window = [], None
        self.notesChanged.emit()
        if notify_pitch:
            self.pitchCurvesChanged.emit()
        if schedule_curves: self._schedule_studio_curves()

    def _settle_viewport(self):
        if self.project:
            window = self._studio_plot_window
            if self._studio_active and (window is None or self._left < window[0] or self._left + self._span > window[1]):
                self._studio_stamp += 1
                self._curve_timer.start()
            if self._reference_points:
                self.studioReferencePitchChanged.emit()
            self.beatMarksChanged.emit()
            self.parameterPlotChanged.emit()

    def _selected_note_view(self):
        note = self.project.notes.get(self._selected_notes[-1]) if self.project and self._selected_notes else None
        if not note:
            return {}
        editor = self.project.score_editor
        target = editor.targets.get(note['id']) if editor else None
        minimum, maximum = note['start'], note['end']
        if target:
            minimum = editor.clock.to_seconds(target.offset + target.step * target.minimum)
            maximum = editor.clock.to_seconds(target.offset + target.step * target.maximum)
        details, pronunciation = (editor.note_details(note['id'], self.project.note_patches.get(note['id'], {}))
                                  if editor else ([], ''))
        return {**note, 'timingReason': tr(note.get('timingReason', '')), 'pitchReason': tr(note.get('pitchReason', '')),
                'timeMin': minimum, 'timeMax': maximum, 'details': details, 'pronunciation': pronunciation,
                'pronunciationEditable': bool(target and 'pronunciation' in target.fields)}

    def _lyric_context(self):
        """Project the current search hit or focused-track lyric from visible notes."""
        if not self.project or self._active not in self.project.tracks:
            return {}
        if 0 <= self._lyric_match_index < len(self._matches):
            row = self._matches[self._lyric_match_index]
            if row['trackId'] == self._active:
                return {key: row[key] for key in ('lyric', 'trackId', 'trackName', 'start', 'end')}
        if self._end <= self._start + 1e-9:
            return {}
        # A view pan may hide selected notes; keep reporting the actual selection.
        selected = self.project.visible((self._active,), self._start, self._end, limit=80)
        if not selected:
            return {}
        selected.sort(key=lambda row: (row['start'], row['end'], row['id']))
        return {
            'lyric': ''.join(row['lyric'] for row in selected),
            'trackId': self._active,
            'trackName': self.project.tracks[self._active]['name'],
            'start': selected[0]['start'],
            'end': max(row['end'] for row in selected),
        }

    def _lyric_match_scope(self):
        if self._mode == 'multi':
            return range(len(self._matches))
        focused = [index for index, row in enumerate(self._matches) if row['trackId'] == self._active]
        return focused or range(len(self._matches))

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
        # Keep studio editing accessible immediately even on multi-track projects;
        # users can explicitly switch to multi-track lane mode from the toolbar.
        self._mode = 'single' if self._studio_active else ('multi' if len(self._selected) > 1 else 'single')
        self._score_tool = 'note'
        self._selected_region, self._selected_notes = '', ()

    @Slot(QUrl)
    def reviewDraftRecovery(self, _url):
        self.reloadLatestDraft()

    @Slot(bool)
    def resolveDraftRecovery(self, use_local):
        review = self._draft_review
        if not review or not self.project:
            return
        self._draft_review = None
        self._clear_recovery_marker(review['marker'])
        if use_local:
            self._adopt_draft(review['stored'])
            self._select_saved_tracks()
            self._left, self._span = _session_store.initial_viewport(self.project, self._active)
            self._refresh_studio_reference()
            self._schedule_studio_curves()
            self._studio_notice = tr('已恢复上次自动保存的调音编辑。')
            self.tracksChanged.emit()
            self.regionsChanged.emit()
            self._update_notes()
            self.viewportChanged.emit()
            self._settle_viewport()
            self.editingIssuesChanged.emit()
            self._refresh_review_from_draft()
        self.changed.emit()

    @Slot()
    def dismissDraftReview(self):
        self.resolveDraftRecovery(False)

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
        if self.project and not self.worker.kind and not self._legacy:
            self._dirty = True
            self._draft_epoch += 1
            self._autosave.schedule()
            self._flush_draft()

    @staticmethod
    def _read_review(job):
        from vwa.ui.quick_results import load_review_report

        return (load_review_report(job), {voice: resolve_review_audio_sources(job, voice)
                                          for voice in ('lead', 'backing', 'vocals')}) if job else ({}, {})

    def _load(self, path, job='', artifact=None, workshop=None, open_review=False):
        from vwa.ui.quick_results import load_prepared_style

        if self.worker.kind:
            if self.worker.kind in ('tuning-loading', 'tuning-load'):
                self.stopReviewAudio()
                self._pending_load = (path, job, artifact, workshop, open_review)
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
            review = self._read_review(job)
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
            if workshop and getattr(self.parent(), 'route', '') == 'tuning':
                self._show_prepared_workshop(job, profile)

        return self._command('loading', '正在读取工程、歌词和草稿…', work, finish)

    def _install_loaded(self, value, *, job, artifact, display_source, reload_session, handoff=None,
                        style_profile=None, review_data=None, open_review=False):
        from vwa.ui.quick_results import prepared_style_view

        project, stored, old_draft, session, receipt, warning = value
        marker = self._recovery_marker(project, job, display_source)
        was_ours = marker == self._owned_recovery_marker
        if not was_ours:
            self._clear_recovery_marker(self._owned_recovery_marker)
        review = None
        if stored.get('data') and not was_ours and marker.is_file():
            draft = stored['data']
            options = draft['options']
            review = {'marker': marker, 'stored': stored, 'summary': {
                'notes': len(options.get('note_edits', [])),
                'curves': len(options.get('pitch_strokes', []))
                    + len(draft.get('studio', {}).get('expression_gestures', [])),
                'phrases': len(draft['regions']),
            }}
            stored = {'data': None, 'revision': None}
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
        self._legacy = previous if previous and previous.get('mode') == 'regions' and previous['style_regions'] else None
        self._legacy_revision = old_draft['revision'] if self._legacy else None
        if previous and not self._legacy:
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
            self.message = tr('点击歌词或拖出时间范围，再为选中的轨道添加风格。')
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

    @property
    def _editing_blocked(self):
        return bool(self.worker.kind or self._draft_conflict or self._draft_review)

    def _resume(self, session):
        from vwa.ui.quick_results import load_prepared_style

        if self.worker.kind or not self._flush_draft():
            return
        self.stopReviewAudio()

        def work(stop, _send):
            from vwa.state.negotiation_summary import load_receipt
            value = _resume_project(session, self._drafts, stop)
            project = value[0]
            project.negotiation_receipt = load_receipt(value[7], value[4])
            indices = [project.tracks[key]['index'] for key in project.editable]
            return (value, workflow.prepared_reference_handoff(value[7], value[6], indices),
                    load_prepared_style(value[7]), self._read_review(value[7]))

        def finish(result):
            value, handoff, profile, review = result
            self._install_loaded(value[:6], job=value[7], artifact=None, display_source=value[6],
                                 reload_session=value[3], handoff=handoff, style_profile=profile, review_data=review)

        self._command('loading-session', '正在核验调音会话、来源、回执和编辑意图…', work, finish)

    @Slot(QUrl)
    def resumeSession(self, url):
        if self.worker.kind or not (url.isLocalFile() or url.isEmpty()):
            return
        if url.isEmpty():
            return
        path = Path(url.toLocalFile()).resolve()
        self._resume(path / 'session.json' if path.is_dir() else path)

    @Slot(QUrl)
    def setSessionLocation(self, url):
        if self.worker.kind or not url.isLocalFile():
            return
        if self.job:
            self._error(ValueError('关联准备任务的调音会话固定在任务目录中。'))
            return
        if self.candidate:
            self._error(ValueError('当前结果仍保留在原会话中；请明确恢复该会话后再处理。'))
            return
        value, session = url.toLocalFile(), self.session

        def work(stop, _send):
            _stop_check(stop)
            path = validate_job_root(value)
            if not path.is_dir():
                raise ValueError('调音会话保存位置必须是已有目录。')
            if session and Path(native_path(session)).is_file():
                raise ValueError('当前调音会话已创建；请继续该会话，或从其他会话中明确恢复。')
            return path

        def finish(path):
            self._session_parent = path
            if self.project:
                key = engine.digest([self.project.project['path'], self.project.sha256, ''])[:24]
                self.session = path / key / 'session.json'
            self.state, self.message = 'ready', tr('已设置独立调音会话位置；首次生成时会在该目录下创建唯一子目录。')

        self._command('session-location', '正在检查调音会话保存位置…', work, finish)

    @Slot()
    def reloadProject(self):
        if not self.project or self.worker.kind or not self._flush_draft():
            return
        if self._reload_session:
            self._resume(self._reload_session)
        else:
            self._load(self.project.project['path'], self.job, self.artifact)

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

    @Slot(str)
    def setMode(self, mode):
        if self.project and not self._editing_blocked and mode in ('single', 'multi') and mode != self._mode:
            old = self._indices()
            self._mode = mode
            self._selected_region, self._selected_notes = '', ()
            self._changed_tracks(old)

    def _changed_tracks(self, old):
        self._refresh_studio_reference()
        self._invalidate_lyric_batch()
        changed = old != self._indices() and not (self._regions or self.project.has_score_changes)
        if changed:
            self._rebind_preset()
        self._update_notes(schedule_curves=False)
        self._dirty_draft(invalidate=changed)
        self.parameterPlotChanged.emit()
        self.editingIssuesChanged.emit()

    @Slot(str)
    def focusTrack(self, track):
        if self.project and track in self.project.tracks and not self._editing_blocked and self._active != track:
            old = self._indices()
            self._active = track
            self._selected_region, self._selected_notes = '', ()
            if not (0 <= self._lyric_match_index < len(self._matches)
                    and self._matches[self._lyric_match_index]['trackId'] == track):
                self._lyric_match_index = -1
            self._changed_tracks(old)

    @Slot(str)
    def toggleTrack(self, track):
        if self.project and track in self.project.editable and not self._editing_blocked:
            old = self._indices()
            if track in self._selected:
                self._selected.remove(track)
            else:
                self._selected.append(track)
            self._changed_tracks(old)

    @Slot(str)
    def setQuery(self, query):
        value = query[:256]
        if value != self._query:
            self._query = value
            self._matches = self.project.matches(value) if self.project else []
            self._lyric_match_index = -1
            self.matchesChanged.emit()
            self.changed.emit()

    @Slot(str, str)
    def selectMatch(self, track, note):
        if not self.project or self.worker.kind or track not in self.project.tracks:
            return
        match_index = next((index for index, item in enumerate(self._matches)
                            if item['trackId'] == track and item['id'] == note), -1)
        row = self._matches[match_index] if match_index >= 0 else None
        row = row or self.project.notes.get(note)
        if row and row['trackId'] == track:
            self._locate_match(row, match_index)

    @Slot(int)
    def stepLyricMatch(self, direction):
        """Move through the current lyric search cursor without another search."""
        if not self.project or self.worker.kind:
            return
        scope = self._lyric_match_scope()
        if not scope:
            return
        step = 1 if direction > 0 else -1
        if self._lyric_match_index in scope:
            position = scope.index(self._lyric_match_index) + step
            if not 0 <= position < len(scope):
                return
        elif step > 0:
            position = next((position for position, index in enumerate(scope)
                             if self._matches[index]['start'] >= self._start - 1e-9), 0)
        else:
            position = next((position for position in range(len(scope) - 1, -1, -1)
                             if self._matches[scope[position]]['start'] <= self._start + 1e-9),
                            len(scope) - 1)
        index = scope[position]
        self._locate_match(self._matches[index], index)

    def _locate_match(self, row, index):
        self.focusTrack(row['trackId'])
        if self._active != row['trackId']:
            return
        self._lyric_match_index = index
        self._set_selection(row['start'], row['end'], keep_match=True)
        self.setViewport(row['start'] - self._span * .22, self._span)
        self.noteLocated.emit(row['pitch'], row['trackId'], row['id'])

    def _set_selection(self, first, last, *, keep_match=False, notes=(), region=''):
        if self.project and math.isfinite(first) and math.isfinite(last):
            a, b = sorted((first, last))
            previous = self._batch_scope()
            self._selected_notes, self._selected_region = notes, region
            if not keep_match:
                self._lyric_match_index = -1
            self._start = min(max(a, self.project.minimum), self.project.maximum)
            self._end = min(max(b, self.project.minimum), self.project.maximum)
            if previous != self._batch_scope() and self._lyric_batch is not None:
                self._invalidate_lyric_batch()
                self.lyricBatchChanged.emit()
            # Publish after the input handler so QML can coalesce selection layout and painting.
            self._selection_notify.start()

    @Slot(float, float)
    def selectSpan(self, first, last):
        self._set_selection(first, last)

    @Slot(str)
    def selectNote(self, identity):
        note = self.project.notes.get(identity) if self.project else None
        if note and not self.worker.kind:
            self.deferInteractiveWork()
            self.focusTrack(note['trackId'])
            if self._active == note['trackId']:
                self.selectNotes([identity])

    @staticmethod
    def _note_bounds(project, identities):
        rows = [project.notes[identity] for identity in identities]
        return min(row['start'] for row in rows), max(row['end'] for row in rows)

    @Slot('QVariantList')
    def selectNotes(self, identities):
        if not self.project or self.worker.kind:
            return
        unique = tuple(dict.fromkeys(identities))
        if not unique:
            self.clearSelection()
        elif all(identity in self.project.notes and self.project.notes[identity]['trackId'] == self._active
                 for identity in unique):
            self._set_selection(*self._note_bounds(self.project, unique), notes=unique)

    @Slot(str)
    def extendNoteSelection(self, identity):
        first = self._selected_notes[0] if self._selected_notes else identity
        if self.project and self.project.notes.get(identity, {}).get('trackId') == self._active:
            ordered = self.project.note_range(self._active, first, identity)
            self.selectNotes([first, *[note for note in ordered if note not in (first, identity)], identity])

    @Slot(str, float, int, result='QVariantMap')
    def adjacentNote(self, identity, seconds, direction):
        if not self.project or self.worker.kind:
            return {}
        return self.project.adjacent_note(self._active, identity, seconds, direction) or {}

    @Slot()
    def clearSelection(self):
        if self.project and not self.worker.kind:
            self.selectSpan(self.project.minimum, self.project.minimum)

    @Slot(float, float)
    def finishTimelineSelection(self, first, last):
        if not self.project or self.worker.kind or not (math.isfinite(first) and math.isfinite(last)):
            return
        self.selectSpan(first, last)
        if (self._view_preferences['auto_apply_selection'] and self._targets
                and self._end - self._start >= .025
                and (self._options['performance_style'] != style_catalog.DEFAULT_STYLE_ID
                     or self._options.get('style_recipe') is not None
                     or self._options['style_technique'] != style_catalog.DEFAULT_TECHNIQUE_ID)):
            self.addRegion()

    viewportStart = Property(float, lambda self: self._left, notify=viewportChanged)
    viewportSpan = Property(float, lambda self: self._span, notify=viewportChanged)

    @Slot()
    def deferInteractiveWork(self):
        self._curve_interaction_end = monotonic() + .24
        # Explicit draft flushes still run immediately. Delay an automatic
        # write that's about to compete with a continuous gesture.
        if 0 <= self._autosave.timer.remainingTime() < 240:
            self._autosave.timer.start()

    @Slot(float, float)
    def setViewport(self, left, span):
        if self.project and math.isfinite(left) and math.isfinite(span):
            low, high = self.project.minimum, max(self.project.maximum, self._review_end)
            span = min(max(.5, span), max(1., high - low)); left = max(low, min(left, high - span))
            if (left, span) != (self._left, self._span):
                self.deferInteractiveWork()
                self._left, self._span = left, span; win = self._notes_window
                if win is None or left < win[0] or left + span > win[1]:
                    self._update_notes(schedule_curves=False, notify_pitch=False)
                self.viewportChanged.emit(); self._viewport_settle.start()

    @Slot(bool)
    def setSnapEnabled(self, enabled): self._set_view_preference('snap', enabled)
    @Slot(bool)
    def setParameterOpen(self, enabled): self._set_view_preference('parameter_open', enabled)
    @Slot(int)
    def setBeatDivision(self, division):
        if division in (0, 4, 8, 16): self._set_view_preference('beat_division', division)
    @Slot(bool)
    def setAutoApplySelection(self, enabled): self._set_view_preference('auto_apply_selection', enabled)

    def _set_options(self, changes, *, detach=True, invalidate_brush=False):
        if self._editing_blocked:
            return
        try:
            options = draft_options({**self._options, **changes})
            if options == self._options:
                return
            self._options = options
            if detach:
                self._preset = None
            else:
                self._rebind_preset()
            staged = self._regions or (self.project and self.project.has_score_changes)
            self._dirty_draft(invalidate=invalidate_brush or not staged or bool(set(changes) - set(_BRUSH_KEYS)))
        except (OSError, ValueError) as error:
            self._error(error)

    @Slot(str)
    def setStyle(self, name):
        if name == self._options['performance_style'] and not self._options.get('style_recipe'):
            return
        self._set_options({'performance_style': name, 'style_detail': None, 'style_recipe': None})

    def _set_style_strength(self, value, *, invalidate_brush=False):
        if value != self._options['style_strength']:
            self.deferInteractiveWork()
            self._set_options({'style_strength': value}, invalidate_brush=invalidate_brush)

    @Slot(float)
    def setStyleStrength(self, value):
        self._set_style_strength(value)

    @Slot(bool)
    def setStylePitch(self, value):
        self._set_options({'style_pitch': value})

    @Slot(str, 'QVariant')
    def setTuningOption(self, key, value):
        if key in _SETTING_KEYS:
            self._set_options({key: value})

    @Slot(str)
    def setExpressionMode(self, mode):
        if reason := self._source_mode_reason(mode, self._indices(segments=True)):
            self._error(ValueError(reason))
            return
        if mode in _SOURCES and mode != self._options['expression_mode']:
            if (self._studio_active and mode == 'preserve' and self.studioModeKey == 'reference'
                    and not self._editing_blocked):
                prepared = self._prepared_reference.get('sources', {})
                self._parked_studio_references = {row['track_index']: row for row in self._options['reference_sources']
                                                  if row != prepared.get(row['track_index'])}
            self._set_options({'expression_mode': mode,
                               'reference_sources': list(self._reference_bindings().values()) if mode == 'reference' else [],
                               'retained_sources': [], 'reference_calibration': None, 'retained_project': None,
                               **(self._reference_defaults() if mode == 'reference'
                                  else dict.fromkeys(_REFERENCE_FLAGS, False))})
            self._refresh_studio_reference()

    @Slot(str, QUrl)
    def bindReference(self, track, url):
        if (self.project and track in self.project.editable and (url.isLocalFile() or url.isEmpty())
                and self._options['expression_mode'] == 'reference'):
            index = self.project.tracks[track]['index']
            voice = 'vocals' if len(self.project.editable) == 1 else 'lead' if track == self.project.editable[0] else 'backing'
            old = next((row for row in self._options['reference_sources'] if row['track_index'] == index), None)
            if old:
                voice = old['voice']
            rows = [row for row in self._options['reference_sources'] if row['track_index'] != index]
            if not url.isEmpty():
                rows.append({'track_index': index, 'path': url.toLocalFile(), 'voice': voice})
            else:
                self._unbound_prepared_references.add(index)
            self._set_options({'reference_sources': rows}, detach=False)
            self._refresh_studio_reference()

    @Slot(str, str)
    def setReferenceVoice(self, track, voice):
        if (self.project and track in self.project.editable and voice in ('lead', 'backing', 'vocals')
                and self._options['expression_mode'] == 'reference'):
            index = self.project.tracks[track]['index']
            rows = [{**row, 'voice': voice} if row['track_index'] == index else row
                    for row in self._options['reference_sources']]
            self._set_options({'reference_sources': rows}, detach=False)

    @Slot(str, QUrl, int)
    def bindRetained(self, track, url, source_index):
        if (self.project and track in self.project.editable and (url.isLocalFile() or url.isEmpty())
                and source_index >= 0 and self._options['expression_mode'] == 'retained'):
            if not url.isEmpty() and Path(url.toLocalFile()).suffix.casefold() != '.' + self.project.project['format']:
                self._error(ValueError('沿用原参数需要选择与当前工程同格式的文件。'))
                return
            index = self.project.tracks[track]['index']
            rows = [row for row in self._options['retained_sources'] if row['track_index'] != index]
            if not url.isEmpty():
                rows.append({'track_index': index, 'project': url.toLocalFile(), 'source_track_index': source_index})
            self._set_options({'retained_sources': rows}, detach=False)

    @Slot(bool)
    def confirmCandidate(self, value):
        if not self._editing_blocked and self._confirmed != value:
            self._confirmed = value
            self._rebind_preset()
            self._dirty_draft()


    @Property('QVariantMap', notify=lyricBatchChanged)
    def lyricBatch(self):
        review = self._lyric_batch
        if review is None:
            return {}
        rows, extra = review['rows'], review['extra']
        scoped = review['scope'] == self._batch_scope()
        reason = review['reason'] or self._score_block()
        if not scoped:
            reason = '轨道、选区或草稿已变化，请重新核对贴词。'
        blocked = sum(bool(row.get('blocked')) for row in rows)
        changes = sum(row['changed'] for row in rows)
        preserved = sum(row['preserved'] for row in rows)
        visible_rows = rows[:200]
        return {'rows': [{**row, 'reason': tr(row['reason'])} for row in visible_rows],
                'rowsTruncated': len(rows) > len(visible_rows),
                'scopeCurrent': scoped, 'scopeMode': review.get('scopeMode', 'selected'),
                'batchKind': review.get('batchKind', 'replace'),
                'compareStats': review.get('compareStats') or {},
                'noteCount': len(rows), 'preservedCount': preserved,
                'fillableCount': len(rows) - preserved,
                'original': ' '.join(row['before'] for row in rows[:200] if not row['preserved'] and row['before']),
                'extra': extra[:32], 'extraCount': len(extra),
                'reason': tr(reason), 'blocked': blocked, 'changes': changes,
                'pending': bool(review.get('pending')),
                'track': review['track'], 'canApply': bool(changes and not (reason or blocked)
                                                          and not self._editing_blocked)}


    @Property(bool, notify=reviewChanged)
    def reviewPanelOpen(self):
        return self._review_panel_open

    @Property(str, notify=reviewChanged)
    def reviewCategoryFilter(self):
        return self._review_filter

    @Property(str, notify=reviewFocusChanged)
    def reviewActiveId(self):
        return self._review_active

    @Property(str, notify=reviewFocusChanged)
    def reviewNotice(self):
        return self._review_notice

    @Property('QVariantList', notify=reviewChanged)
    def reviewResolvedIds(self):
        return sorted(self._review_resolved)

    @Property(float, notify=reviewChanged)
    def reviewTimelineEnd(self):
        return self._review_end

    @Property('QVariantMap', notify=reviewChanged)
    def reviewProgress(self):
        pending = self._pending_reviews()
        return {'resolved': len(self._review_resolved), 'total': len(self._review_items),
                'remainingHigh': sum(row['tier'] == 'high' for row in pending),
                'secondaryCount': sum(row['tier'] == 'secondary' for row in pending),
                'autoGhostCount': len(self._auto_review_ghosts()),
                'truncated': bool(self._review_summary.get('truncated'))}


    @Property('QVariantList', notify=reviewChanged)
    def reviewItems(self):
        rows = []
        for row in self._pending_reviews(filtered=True):
            note = self.project.notes.get(row['note_id'], {})
            kind = row['action'].get('type')
            track = self.project.tracks.get(row['trackId'], {})
            minutes, tenths = divmod(round(row['start'] * 10), 600)
            can_fix = kind in _REVIEW_FIXES and (
                (kind == 'insert_note' and bool(track))
                or (kind == 'merge_next' and bool(note) and bool(row['partner']) and row['partner'] in self.project.notes)
                or (kind not in ('insert_note', 'merge_next') and bool(note))
            )
            blocked = note.get('pitchReason') if kind == 'set_pitch' else ''
            if blocked:
                can_fix = False
            rows.append({**row, 'note_id': note.get('id', ''), 'reason': tr(blocked or row['reason']),
                         'label': tr(row['label']), 'tags': [tr(label) for label in row['tags']],
                         'trackName': track.get('name') or tr('声部未匹配'),
                         'timeText': f'{minutes:02d}:{tenths / 10:04.1f}',
                         'lyric': note.get('lyric', row['lyric']), 'canLocate': bool(track),
                         'canFix': can_fix,
                         'fixLabel': self._review_fix_label(row['action'], note.get('pitch', row['pitch'])),
                         'hasDry': bool(self._review_sources.get(row['voice'], {}).get('dry')),
                         'editLyric': kind == 'edit_lyric' and bool(note)})
        return rows

    @Property('QVariantMap', notify=reviewChanged)
    def reviewMarkers(self):
        notes, gaps = {}, []
        for row in self._pending_reviews():
            marker = {key: row[key] for key in ('id', 'severity', 'category')}
            if row['note_id'] in self.project.notes:
                notes.setdefault(row['note_id'], marker)
            elif row['category'] == 'missed_syllable' and row['trackId']:
                gaps.append({**marker, **{key: row[key] for key in ('start', 'end', 'pitch', 'lyric', 'trackId')}})
        return {'notes': notes, 'gaps': gaps}


    @Property(str, notify=reviewAudioChanged)
    def reviewAudioMode(self):
        return self._review_audio_mode

    @Property(bool, notify=reviewAudioChanged)
    def reviewMixAvailable(self):
        return any(sources.get('mix') for sources in self._review_sources.values())

    @Property(str, notify=reviewAudioChanged)
    def reviewAudioPlayingId(self):
        return str(self._review_preview.active_key)


    @Property(bool, notify=referenceTransportChanged)
    def referencePlaying(self):
        return bool(self._transport_active and self._review_preview.playing)

    @Property(float, notify=referenceTransportChanged)
    def referencePlayhead(self):
        if not self._transport_active or not self._review_preview.playing:
            return float('nan')
        pos = self._transport_start + max(0.0, monotonic() - self._transport_wall)
        return min(self._transport_end, pos)

    @Property(bool, notify=changed)
    def referenceTransportAvailable(self):
        return self._reference_transport_audio() is not None


    @Property(int, notify=editingIssuesChanged)
    def issueCount(self):
        return len(self.editingIssues()['rows']) + self.reviewProgress['remainingHigh']


    def close(self, timeout=SHUTDOWN_TIMEOUT):
        deadline = monotonic() + max(0.0, float(timeout))
        self._closed = True
        self._pending_load = None
        self.stopReviewAudio()
        self._review_audio_timer.stop()
        self._viewport_settle.stop()
        self._selection_notify.stop()
        self._editor_retry.stop()
        self._curve_timer.stop()
        self._reclaim_unwritten_draft()
        if self._flush_draft():
            self._clear_recovery_marker(self._owned_recovery_marker)
        self._autosave.cancel()
        watched = self._editor_watch.files() + self._editor_watch.directories()
        if watched:
            self._editor_watch.removePaths(watched)
        lanes = [self._review_audio_worker, self._curve_worker, self._preset_worker]
        if getattr(self, '_reference_worker', None):
            lanes.append(self._reference_worker)
        if '_style_board' in self.__dict__:
            lanes.append(self.__dict__['_style_board'].worker)
        for lane in lanes:
            if not lane.is_closed:
                lane.begin_close()
        wait_for_lanes(lanes, max(0.0, deadline - monotonic()))
        self._review_preview.cleanup()
        if '_style_board' in self.__dict__:
            self.__dict__['_style_board'].close(timeout=max(0.0, deadline - monotonic()))


def _view_brush(brush):
    brush = dict(brush)
    recipe = brush.pop('style_recipe')
    if recipe is not None:
        brush['recipeName'] = recipe['document']['metadata']['name']
        brush['recipeHasPitch'] = recipe_has_pitch(recipe)
    return brush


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
    usable = bool(regions or targets or note_count or pitch_count) and not legacy and not missing and not draft_conflict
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
        'styleTool': mode == 'multi' or score_tool == 'style',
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
        'canReloadDraft': bool(project and not busy and not legacy),
        'canSaveDraftRevision': bool(project and not busy and not legacy),
        'draftDirty': bool(draft_dirty),
        'draftSavedAt': str(draft_saved_at or ''),
        'snapEnabled': view_preferences['snap'],
        'autoApplySelection': view_preferences['auto_apply_selection'],
        'parameterOpen': view_preferences['parameter_open'],
        'beatDivision': view_preferences['beat_division'],
        'canUseBeatGrid': bool(project_obj and project_obj.score_editor.clock),
        'canFreeze': bool(project and not busy and usable and (not origin or confirmed)),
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
        'candidateNeedsConfirmation': bool(origin), 'candidateConfirmed': confirmed,
        'presetName': preset['preset']['name'] if preset else '', 'presetPending': missing,
        'presetReview': preset_review['summary'] if preset_review else {},
        'expressionMode': options['expression_mode'], 'calibration': options['reference_calibration'] or '',
        **{key: options[key] for key in _SETTING_KEYS},
    }
