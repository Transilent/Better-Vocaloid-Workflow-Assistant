"""Application-owned Quick tuning workflow. QML observes state and sends commands."""

from copy import deepcopy
from datetime import datetime
from functools import cached_property
import json
import logging
import math
from pathlib import Path
from time import monotonic
from uuid import uuid4
from typing import Any, Callable

from PySide6.QtCore import QFileSystemWatcher, QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from vwa.app.common import DATA_ROOT, ROOT, atomic_json, file_hash, native_path, output_directory, validate_job_root, workspace_state
from vwa.app.i18n import tr
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.formats.project_io import copy_project_data
from vwa.tuning.preset_documents import PresetError
from vwa.tuning.review_audio_preview import ReviewAudioPreview, resolve_review_audio_sources
from vwa.state.preset_store import PresetStore
from vwa.tuning import style_catalog
from vwa.state.undo_stack import AutoSave, UndoStack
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


class QuickTuning(QObject):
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
        self._history = UndoStack(32)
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
        try:
            saved = self._drafts.write(self.project, self._draft(), self.job, source=self._display_source)
        except (OSError, ValueError):
            _LOG.exception('Could not save tuning edits')
            return False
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

    def _dirty_draft(self, *, invalidate=True, keep_style=False, schedule_curves=True, notify=True):
        if self.project and not self._legacy:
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
        region = self._region(self._selected_region)
        return {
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
        return build_view(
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
            file_url_fn=QUrl.fromLocalFile,
            draft_dirty=self._dirty,
            draft_saved_at=self._draft_saved_at,
        )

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

    @Property(str, notify=changed)
    def studioReference(self):
        return self._studio_reference

    studioPanelModeChanged = Signal()

    @Property(str, notify=studioPanelModeChanged)
    def studioPanelMode(self):
        return self._studio_panel_mode

    @Slot(str)
    def setStudioPanelMode(self, mode):
        if mode in ('reference', 'style') and mode != self._studio_panel_mode:
            self._studio_panel_mode = mode
            self.studioPanelModeChanged.emit()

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

    def _prepared_lead(self):
        return next((row for row in self._prepared_reference.get('sources', {}).values()
                     if row['voice'] in ('lead', 'vocals')), None)

    @Slot()
    def useStudioPreparedLead(self):
        if row := self._prepared_lead():
            self.setStudioReference(QUrl.fromLocalFile(row['path']))

    @Slot('QVariantList', result=bool)
    def canDropStudioReference(self, urls):
        return (len(urls) == 1 and (url := QUrl(urls[0])).isLocalFile()
                and Path(url.toLocalFile()).suffix.casefold() in ('.wav', '.mp3', '.flac'))

    @Property(str, notify=changed)
    def studioNotice(self):
        return self._studio_notice

    @Property(str, notify=changed)
    def lastExportPath(self):
        return self._saved_copy

    @Slot()
    def openLastExportFolder(self):
        if not self._saved_copy:
            return
        from vwa.ui.quick_song_workspace import file_action
        target = Path(self._saved_copy)
        if target.exists():
            file_action('reveal', str(target))
        elif target.parent.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(str(target.parent))))

    @Property('QVariantMap', notify=notesChanged)
    def trackOverview(self):
        if not self.project:
            return {}
        span = max(.01, self._span)
        first, last = self._left, self._left + span
        overview = {}
        for key in self.project.tracks:
            rows = self.project.visible((key,), first, last, limit=400)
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

    def _studio_amount_defaults(self):
        return {'loudness': self._prepared_reference.get('strength', .6),
                'tension': 1., 'breathiness': 1., 'voicing': 1.}

    @Property('QVariantList', notify=catalogChanged)
    def studioStyles(self):
        return [{'id': key, 'label': row['name']} for key, row in self._presets.items()
                if row['type'] == 'style_recipe']

    @Property(str, notify=changed)
    def studioStyle(self):
        recipe = self._options.get('style_recipe')
        doc = recipe['document'] if recipe else None
        return doc['id'] + '@' + doc['version'] if doc else self._options['performance_style']

    @Slot(str, result=bool)
    def applyStudioStyle(self, identity):
        if not self.project or self._editing_blocked:
            return False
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

    @Slot(bool)
    def setStudioMode(self, reference):
        self.setStudioModeKey('reference' if reference else 'style')

    @Property(str, notify=changed)
    def studioModeKey(self):
        if self._options['expression_mode'] == 'reference':
            return 'reference'
        if (self._options.get('performance_style') == style_catalog.DEFAULT_STYLE_ID
                and self._options.get('style_technique') == style_catalog.DEFAULT_TECHNIQUE_ID
                and not self._options.get('style_recipe')):
            return 'preserve'
        return 'style'

    def _studio_indices(self):
        edits = self.project.edit_track_indices() if self.project else set()
        return sorted(set(self._indices()) | edits)

    def _studio_reference_reason(self, indices=None):
        indices = self._studio_indices() if indices is None else indices
        if not indices:
            return '请选择至少一条可编辑的演唱轨。'
        return self._source_mode_reason('reference', indices)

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
            from vwa.analysis.vocal_analyzer import cached_rmvpe_pitch, infer_pitch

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
                result = infer_pitch(path, cancel, send)
            return result.time_step_seconds, [(i * result.time_step_seconds, float(pitch)) if valid and math.isfinite(pitch) else None
                    for i, (pitch, valid) in enumerate(zip(result.midi_pitch, result.voiced_mask))]

        def finish(value, error):
            if self._studio_reference != path:
                if self._studio_reference:
                    self._measure_reference(self._studio_reference)
                return
            self._reference_step, self._reference_points = value if error is None else (None, [])
            self._studio_notice = '' if error is None else tr('未能读取参考音高。请选择清晰的人声文件并重试。')
            self.studioReferencePitchChanged.emit()
            self.changed.emit()

        self._reference_worker.start('reference', work, finish)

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

    @Slot()
    def stopPianoNote(self):
        self._piano_tone.stop()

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

    @Property(bool, notify=externalChangeChanged)
    def externalChange(self):
        return self._external_changed

    def _watch_editor(self):
        self._editor_retry.stop()
        for path in self._editor_watch.files() + self._editor_watch.directories():
            self._editor_watch.removePath(path)
        if not self._display_source or not Path(self._display_source).is_file():
            self._editor_stamp = None
            return
        source = Path(self._display_source)
        self._editor_stamp = song_writes.stamp(source)
        self._editor_watch.addPaths([str(source), str(source.parent)])

    def _editor_saved(self, path):
        if not self._display_source:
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
        elif not self._external_changed:
            self._external_changed = True
            self.externalChangeChanged.emit()

    @Slot()
    def openInEditor(self):
        if self.project and not QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(self._display_source))):
            self._studio_notice = tr('系统未能打开工程。请先安装对应的虚拟歌手软件。')
            self.changed.emit()

    @Slot()
    def syncExternal(self):
        if self.project and not self.worker.kind and self._flush_draft():
            self._load(self._display_source, self.job)

    @Slot(result=QUrl)
    def suggestedProjectExport(self):
        if not self.project:
            return QUrl()
        source = Path(self._display_source)
        return QUrl.fromLocalFile(str(source.with_stem(source.stem + '_已调音')))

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
            if not bindings:
                options.update(expression_mode='preserve', **dict.fromkeys(_REFERENCE_FLAGS, False))
            else:
                if reason := self._studio_reference_reason(indices):
                    raise ValueError(reason)
                controls = set(self.project.reference_controls(indices))
                for name in engine.REFERENCE:
                    key = 'reference_' + name
                    options[key] = name in controls and options[key]
            options['reference_sources'] = [bindings[index] for index in indices if index in bindings]
        brush = {**self._brush(), 'preset': style_catalog.merged_style(self._brush()['preset'])}
        if (preserve and (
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
        flags = {'reference_' + name: native_names.get(name, name) in applied for name in controls}
        if any(flags.values()):
            options.update(expression_mode='reference', **flags,
                           reference_sources=[bindings[index] for index in indices if index in bindings])

    @Slot(QUrl)
    def exportStudioProject(self, url):
        if not (self.project and url.isLocalFile() and not self.worker.kind and self._flush_draft()):
            return
        try:
            project, source = self.project, self._display_source
            options = self._studio_options()
            destination = url.toLocalFile()
            if Path(source).resolve() == Path(destination).resolve():
                raise ValueError('请选择新文件名，原来的工程会保留。')
        except (OSError, ValueError) as error:
            self._studio_notice = tr(str(error))
            self.changed.emit()
            return

        self._studio_notice = tr('正在导出虚拟歌手工程…')
        amounts = dict(self._studio_amounts)
        gestures, job = self._expression_gestures, self.job

        def work(stop, send):
            return workflow.export_current_project(source, project.sha256, options, destination, amounts,
                                                   expression_gestures=gestures, job=job,
                                                   cancel=lambda: _stop_check(stop), progress=send)

        def finish(value, error):
            if error:
                _LOG.warning('Project export failed: %s', error)
                self._studio_notice = tr('未能导出虚拟歌手工程。请确认文件名和保存目录，或重新打开工程。')
            else:
                exported = str(Path(value).resolve())
                self._saved_copy = exported
                self._studio_notice = tr('已导出虚拟歌手工程') + ' · ' + Path(exported).name
                songs = getattr(self.parent(), 'songs', None)
                if songs is not None and hasattr(songs, 'record_stage_output'):
                    songs.record_stage_output(
                        'tuning',
                        {'last_export_path': exported, 'active_project_path': source},
                        job=self.job or None,
                        source=source,
                    )
            self.changed.emit()

        self.worker.start('tuning-exporting', work, finish)

    @Property(int, notify=gpuCurveRevisionChanged)
    def gpuCurveRevision(self):
        return self._gpu_curve_revision

    def _bump_gpu_curves(self):
        self._gpu_curve_revision += 1
        if len(self._gpu_segment_cache) > 24:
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
                    ('param_orig', id(rows)),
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
                    ('param_style', id(rows)),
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
                    ('expr', expr_key, id(curves)),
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

    @Property('QVariantMap', notify=studioCurvesChanged)
    def studioPitch(self):
        return self._studio_plot

    @Property('QVariantMap', notify=studioCurvesChanged)
    def studioExpression(self):
        return self._studio_expression

    def _schedule_studio_curves(self):
        if self._studio_active and self.project:
            self._studio_content_stamp += 1
            self._studio_prepared = None
            self._studio_plot_window = None
            self._studio_stamp += 1
            self._curve_timer.start()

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
            # Reserve the preview's note budget for the visible notes first.
            first, last = self._left, self._left + self._span
            focused.sort(key=lambda row: max(first - row['end'], row['start'] - last, 0))
            focused = sorted(focused[:300], key=lambda row: row['start'])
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
                self._curve_timer.start()
            elif error is None:
                self._studio_plot, self._parameter_style, self._studio_expression = result[1:]
                self.studioCurvesChanged.emit()
                self.parameterPlotChanged.emit()
            else:
                self._studio_plot_window = None
                if not isinstance(error, InterruptedError):
                    _LOG.debug('Studio preview failed: %s', error)

        self._curve_worker.start('curves', work, finish)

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

    def _bridge_task_projects(self, detail):
        return _session_store.filter_task_projects(detail)

    def _bridge_tasks_changed(self):
        bridge = self.parent()
        model = getattr(bridge, 'taskModel', None) if bridge is not None else None
        rows = list(getattr(model, 'rows', ()) or ())
        if model is not None:
            self._tuning_tasks = _session_store.format_task_rows(rows)
        if bridge is not None:
            selected = str(getattr(bridge, 'selectedTaskId', '') or '')
            detail = getattr(bridge, 'taskDetail', {}) or {}
            if selected and detail.get('jobId') == selected:
                self._selected_tuning_task = selected
                self._tuning_task_projects = self._bridge_task_projects(detail)
                self._task_picker_message = (tr('共 {count} 个已核验调音工程；载入会复用任务与结果页面的核验。')
                                             .format(count=len(self._tuning_task_projects))
                                             if self._tuning_task_projects else
                                             tr('此任务没有可载入的已核验调音工程。'))
        self.changed.emit()

    @Slot()
    def refreshTuningTasks(self):
        if self.worker.kind:
            return
        self._task_picker_message = tr('正在读取任务与结果…')
        bridge = self.parent()
        refresh = getattr(bridge, 'refreshTasks', None) if bridge is not None else None
        if callable(refresh):
            refresh()
            self._bridge_tasks_changed()
            return
        self.changed.emit()

        def work(stop, _send):
            from vwa.ui import quick_results

            return quick_results.scan(stop.is_set)

        def finish(rows):
            self._tuning_tasks = [
                {'jobId': str(row.get('jobId') or ''), 'title': str(row.get('title') or row.get('jobId') or ''),
                 'statusText': str(row.get('statusText') or '')}
                for row in rows if isinstance(row, dict) and row.get('jobId')
            ]
            known = {row['jobId'] for row in self._tuning_tasks}
            if self._selected_tuning_task not in known:
                self._selected_tuning_task = self._tuning_tasks[0]['jobId'] if self._tuning_tasks else ''
            self._tuning_task_projects = []
            self._task_picker_message = (tr('共 {count} 个任务；请选择任务后再选择已核验的调音工程。')
                                         .format(count=len(self._tuning_tasks)) if self._tuning_tasks
                                         else tr('没有可读取的任务。'))
            if self._selected_tuning_task:
                QTimer.singleShot(0, lambda: self.selectTuningTask(self._selected_tuning_task))

        self._worker_command('task-picker-scan', '正在读取任务列表…', work, finish)

    @Slot(str)
    def selectTuningTask(self, job):
        job = str(job or '')
        if not job:
            return
        self._selected_tuning_task = job
        self._tuning_task_projects = []
        self._task_picker_message = tr('正在核验任务文件清单…')
        bridge = self.parent()
        select = getattr(bridge, 'selectTask', None) if bridge is not None else None
        if callable(select):
            select(job)
            self._bridge_tasks_changed()
            return
        if self.worker.kind:
            return
        self.changed.emit()

        def work(stop, _send):
            from vwa.ui import quick_results

            return quick_results.detail(job, stop.is_set)

        def finish(detail):
            if job != self._selected_tuning_task or detail.get('jobId') != job:
                return
            rows = []
            for row in detail.get('artifacts', []):
                if (row.get('role') in ('editor_project', 'tuned_project') and row.get('available')
                        and row.get('openable') and Path(row.get('path', '')).suffix.casefold() in workflow.TUNING_SUFFIXES):
                    rows.append({
                        'artifactId': str(row.get('id') or ''), 'label': str(row.get('displayPath') or
                        Path(row['path']).name), 'path': str(row.get('path') or ''),
                        'sha256': str(row.get('sha256') or ''), 'role': str(row.get('role') or ''),
                    })
            self._tuning_task_projects = rows
            self._task_picker_message = (tr('共 {count} 个已核验调音工程；载入时会再次核对文件身份。')
                                         .format(count=len(rows)) if rows
                                         else tr('此任务没有可载入的已核验调音工程。'))

        self._worker_command('task-picker-detail', '正在核验任务中的调音工程…', work, finish)

    @Slot(str, str)
    def loadTuningTaskArtifact(self, job, artifact_id):
        job, artifact_id = str(job or ''), str(artifact_id or '')
        if not job or job != self._selected_tuning_task or not artifact_id:
            return
        bridge = self.parent()
        tune_artifact = getattr(bridge, 'tuneArtifact', None) if bridge is not None else None
        selected = str(getattr(bridge, 'selectedTaskId', '') or '') if bridge is not None else ''
        if callable(tune_artifact) and selected == job:
            self._task_picker_message = tr('正在复用任务与结果页面的文件核验…')
            self.changed.emit()
            tune_artifact(artifact_id)
            return
        if self.worker.kind:
            return

        def work(stop, _send):
            from vwa.ui import quick_results

            detail = quick_results.detail(job, stop.is_set)
            row = next((item for item in detail.get('artifacts', ())
                        if item.get('id') == artifact_id and item.get('available') and item.get('openable')
                        and item.get('role') in ('editor_project', 'tuned_project')
                        and Path(item.get('path', '')).suffix.casefold() in workflow.TUNING_SUFFIXES), None)
            if detail.get('jobId') != job or row is None:
                raise ValueError('所选任务工程已变更、不可核验或格式不受支持。')
            return row

        def finish(row):
            self._task_picker_message = tr('已核验任务工程，正在读取…')
            QTimer.singleShot(0, lambda: self.accept_task(job, row))

        self._worker_command('task-picker-load', '正在重新核验所选任务工程…', work, finish)

    def _worker_command(self, kind, label, work, finish):
        if self.worker.kind:
            return False
        self.state, self.message = kind, tr(label)
        self.changed.emit()

        def complete(value, error):
            if isinstance(error, InterruptedError):
                return
            if error is not None:
                self._error(error)
                return
            try:
                finish(value)
            except (OSError, TypeError, ValueError, KeyError) as failure:
                self._error(failure)
            self.changed.emit()

        return self.worker.start('tuning-' + kind, work, complete)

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

    def _set_catalog(self, snapshot):
        self._presets = {row['id'] + '@' + row['version']: row for row in snapshot['entries']
                         if row['type'] in ('tuning', 'style_recipe')}
        self.catalogChanged.emit()
        self.preparedStyleProfileChanged.emit()

    def refresh_presets(self):
        if self._closed:
            return
        if self._preset_worker.kind:
            self._presets_pending = True
            return

        def work(_stop, _send):
            return self._library.snapshot()

        def finish(snapshot, error):
            if self._closed:
                return
            if self._presets_pending:
                self._presets_pending = False
                self.refresh_presets()
                return
            if error is not None:
                self._error(error)
                return
            if isinstance(snapshot, dict):
                self._set_catalog(snapshot)

        self._preset_worker.start('tuning-presets', work, finish)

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
            project = value[0]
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
            value = _resume_project(session, self._drafts, stop)
            project = value[0]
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
        return bool(self.project and not self._editing_blocked and not self._legacy)

    def _editor_block(self):
        if not self.project:
            return '请先载入调音工程。'
        if self._mode != 'single':
            return '切到单轨后可以改谱或手绘。'
        if self._legacy or self._draft_conflict or (self._origin and not self._confirmed):
            return '请先处理草稿或确认候选基线。'
        if self._preset:
            return '请先解除当前工程的预设绑定。'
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
            self._expression_gestures = gestures
            self._dirty_draft(keep_style=True)
            return True
        except (OSError, ValueError) as error:
            self._studio_notice = tr(str(error))
            self.changed.emit()
            return False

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
            pts = sorted(((float(p[0]), float(p[1])) for p in samples if p and len(p) >= 2), key=lambda p: p[0])
            if not pts:
                return False
            lo_t, hi_t = pts[0][0], pts[-1][0]
            strokes = project.pitch_strokes
            changed = False
            for note in visible:
                if note.get('drawReason') or note['end'] <= lo_t or note['start'] >= hi_t:
                    continue
                edge = EDGE_SECONDS
                n_lo, n_hi = note['start'] + edge, note['end'] - edge
                if n_hi <= n_lo:
                    continue
                if kind == 'erase':
                    seg = [[max(n_lo, min(n_hi, lo_t)), 0.0], [max(n_lo, min(n_hi, hi_t)), 0.0]]
                else:
                    seg = []
                    for t_val, midi_val in pts:
                        if note['start'] <= t_val <= note['end']:
                            ct = max(n_lo, min(n_hi, t_val))
                            cents = max(-MAX_CENTS, min(MAX_CENTS, (midi_val - float(note['pitch'])) * 100.0))
                            seg.append([ct, cents])
                    if len(seg) < 2 or seg[-1][0] - seg[0][0] < MIN_STROKE_SECONDS:
                        continue
                strokes = project.pitch_layer.gesture(
                    strokes, project.note_patches, note['id'], kind, seg, normalize=None)
                changed = True
            if not changed:
                return False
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
        project = self.project.with_edits(self.project.note_edits, strokes)
        if project is not self.project:
            had_issue = self._edit_issue is not None
            self._edit_issue = None
            if had_issue:
                self.editingIssuesChanged.emit()
            self._record_edit()
            self._replace_edits(project, self._regions, notice)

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

    def _batch_scope(self):
        return self.project, self._active, self._start, self._end, self._selected_notes

    def _invalidate_lyric_batch(self):
        if self._lyric_batch is not None:
            self._lyric_batch['scope'] = None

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
        return {'rows': [{**row, 'reason': tr(row['reason'])} for row in rows],
                'scopeCurrent': scoped, 'noteCount': len(rows), 'preservedCount': preserved,
                'fillableCount': len(rows) - preserved,
                'original': ' '.join(row['before'] for row in rows if not row['preserved'] and row['before']),
                'extra': extra, 'reason': tr(reason), 'blocked': blocked, 'changes': changes,
                'pending': bool(review.get('pending')),
                'track': review['track'], 'canApply': bool(changes and not (reason or extra or blocked)
                                                          and not self._editing_blocked)}

    def _lyric_batch_request(self):
        scope = self._batch_scope()
        track = self.project.tracks.get(self._active, {}).get('name', '') if self.project else ''
        return {'scope': scope, 'track': track, 'rows': [], 'extra': [], 'reason': self._score_block()}

    @staticmethod
    def _lyric_batch_rows(scope, text, mode, job=None):
        project, track, start, end, selected = scope
        language = ''
        if job and text and mode == 'auto':
            from vwa.preparation.preparation_languages import load_preparation_request
            try:
                language = load_preparation_request(job).get('language', '')
            except (OSError, ValueError, TypeError):
                pass
        try:
            rows, extra = project.lyric_batch(track, start, end, text, selected=selected, mode=mode, language=language)
            return {'rows': rows, 'extra': extra, 'reason': ''}
        except ValueError as error:
            return {'reason': str(error)}

    @Slot(str, result='QVariantMap')
    def previewLyricBatch(self, text, mode='auto'):
        review = self._lyric_batch_request()
        if not review['reason'] and not self._editing_blocked:
            review.update(self._lyric_batch_rows(review['scope'], text, mode, self.job))
        self._lyric_batch = review
        self.changed.emit()
        return self.lyricBatch

    @Slot(str, str, result=bool)
    def requestLyricBatch(self, text, mode):
        if self._editing_blocked:
            return False
        review = self._lyric_batch_request()
        self._lyric_batch = review
        if review['reason']:
            self.changed.emit()
            return True

        scope, job = review['scope'], self.job

        def work(stop, _send):
            if stop.is_set():
                raise InterruptedError()
            result = self._lyric_batch_rows(scope, text, mode, job)
            if stop.is_set():
                raise InterruptedError()
            return result

        def finish(value, error):
            if self._lyric_batch is not review:
                return
            review['pending'] = False
            if error is None:
                review.update(value)
            elif isinstance(error, InterruptedError):
                review['reason'] = '已取消歌词配对。'
            else:
                review['reason'] = '歌词配对失败，请重试。'
            self.changed.emit()

        review['pending'] = True
        started = self.worker.start('tuning-lyrics', work, finish, label=tr('正在配对歌词…'))
        if not started:
            review['pending'] = False
        self.changed.emit()
        return started

    @Slot(str, str)
    def reviseLyricBatch(self, identity, text):
        review = self._lyric_batch
        if review and review['scope'] == self._batch_scope() and not self._editing_blocked:
            for index, row in enumerate(review['rows']):
                if row['id'] == identity and not row['preserved']:
                    note = self.project.notes[identity]
                    review['rows'][index] = {**batch_lyric_row(self.project, note, text[:300]),
                                             'overlap': row['overlap']}
                    self.changed.emit()
                    break

    @Slot(result=bool)
    def applyLyricBatch(self):
        if not self.lyricBatch.get('canApply'):
            return False
        try:
            edits = self.project.score_editor.update_many(self.project.note_edits, {
                row['id']: {'lyric': row['after'].strip()} for row in self._lyric_batch['rows'] if row['changed']})
            project = self.project.with_note_edits(edits)
        except ValueError as error:
            self._lyric_batch['reason'] = str(error)
            self.changed.emit()
            return False
        self._record_edit()
        self._lyric_batch = None
        self._edit_issue = None
        self._replace_edits(project, self._regions, '整句歌词已更新，可一次撤销。')
        return True

    @Slot()
    def dismissLyricBatch(self):
        if self._lyric_batch is not None:
            self._lyric_batch = None
            self.changed.emit()

    def _remember_edit_issue(self, identity, error):
        if self.project and identity in self.project.notes:
            self._edit_issue = self.project, identity, str(error)
            self.editingIssuesChanged.emit()

    def _review_tracks(self):
        tracks = sorted(self.project.tracks.values(), key=lambda row: row['index'])
        voices = {}
        for track in tracks:
            binding = self._prepared_reference.get('sources', {}).get(track['index'], {})
            name = track['name'].casefold()
            voice = next((key for key, labels in (
                ('backing', ('backing', 'harmony', '和声', 'コーラス')),
                ('lead', ('lead', '主唱', 'メイン')),
                ('vocals', ('vocals', '人声')),
            ) if any(label in name for label in labels)), '') or binding.get('voice')
            if voice:
                voices.setdefault(voice, track['id'])
        unassigned = [track['id'] for track in tracks if track['id'] not in voices.values()]
        for voice in ('lead', 'backing'):
            if voice not in voices and unassigned:
                voices[voice] = unassigned.pop(0)
        if len(tracks) == 1:
            voices.setdefault('vocals', tracks[0]['id'])
            if 'vocals' in voices and 'backing' not in voices:
                voices.setdefault('lead', tracks[0]['id'])
        return voices

    @staticmethod
    def _match_review_note(notes, start, pitch=None, *, exclude=''):
        eligible = (note for note in notes if note['id'] != exclude and abs(note['start'] - start) <= .08
                    and (pitch is None or abs(note['pitch'] - pitch) <= 1))
        return min(eligible, key=lambda note: (abs(note['start'] - start),
                   abs(note['pitch'] - pitch) if pitch is not None else 0, note['id']), default={}).get('id', '')

    def _install_review(self, report, sources):
        self.stopReviewAudio()
        self._review_sources, self._review_items = sources, {}
        self._review_panel_open = False
        self._review_filter, self._review_active, self._review_notice = 'all', '', ''
        self._review_audio_mode = 'dry'
        summary = report.get('review_summary')
        self._review_summary = summary if isinstance(summary, dict) else {}
        raw = report.get('review_items')
        if self.project and isinstance(raw, list) and raw:
            voices = self._review_tracks()
            editor = self.project.score_editor
            originals, live = {}, {}
            for note in self.project.notes.values():
                live.setdefault(note['trackId'], []).append(note)
            if editor is not None:
                for identity, row in editor.rows.items():
                    originals.setdefault(row['track_id'], []).append(
                        {'id': identity, 'start': row['start_seconds'], 'pitch': row['pitch']})
            ordered = sorted((row for row in raw if isinstance(row, dict)),
                             key=lambda row: row.get('tier') == 'secondary')
            for index, row in enumerate(ordered):
                try:
                    start, end, pitch = float(row['start']), float(row['end']), int(row['pitch'])
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
                if not (0 <= start < end < math.inf and 0 <= pitch <= 127):
                    continue
                voice = row.get('voice')
                voice = voice if voice in ('lead', 'backing', 'vocals') else 'lead'
                track_id = voices.get(voice, '')
                category = str(row.get('category') or 'legacy')
                action = row.get('suggested_action')
                action = action if isinstance(action, dict) else {}
                gap = category == 'missed_syllable'
                candidates = originals.get(track_id) or live.get(track_id, ())
                note_id = '' if gap else (self._match_review_note(candidates, start, pitch)
                                           or self._match_review_note(live.get(track_id, ()), start, pitch))
                partner_start = action.get('partner_start')
                partner = (self._match_review_note(candidates, partner_start, exclude=note_id)
                           if type(partner_start) in (int, float) else '')
                item_id = str(row.get('id') or f'{voice}:review:{index}')
                if item_id in self._review_items:
                    item_id = f'{item_id}:{index}'
                insert_id = 'ins_' + engine.digest([item_id])[:20]
                tags = row.get('secondary_tags')
                group, label = _REVIEW_CATEGORIES.get(category, ('all', '音符待核对'))
                self._review_items[item_id] = {
                    'id': item_id, 'start': start, 'end': end, 'pitch': pitch, 'voice': voice,
                    'trackId': track_id, 'category': category, 'group': group, 'label': label,
                    'tier': 'secondary' if row.get('tier') == 'secondary' else 'high',
                    'severity': str(row.get('severity') or 'medium'), 'note_id': note_id, 'partner': partner,
                    'lyric': str(row.get('lyric') or ''), 'reason': str(row.get('reason') or ''),
                    'tags': [label for key, (_, label) in _REVIEW_CATEGORIES.items() if isinstance(tags, list) and key in tags],
                    'action': action, 'insert_id': insert_id,
                }
        self._review_end = max((row['end'] + .15 for row in self._review_items.values()
                                if row['category'] == 'missed_syllable' and row['trackId']), default=0.)
        self._review_resolved = self._review_draft_resolutions()
        self.reviewChanged.emit()
        self.reviewFocusChanged.emit()
        self.reviewAudioChanged.emit()

    def _review_draft_resolutions(self):
        resolved = set()
        for row in self._review_items.values():
            action = row['action']
            kind = action.get('type')
            note = self.project.notes.get(row['note_id'], {})
            patch = self.project.note_patches.get(row['note_id'], {})
            if ((kind == 'insert_note' and row['insert_id'] in self.project.notes)
                    or (kind == 'set_pitch' and note and note['pitch'] == action.get('pitch') != row['pitch'])
                    or (kind == 'delete_note' and patch.get('deleted'))
                    or (kind == 'merge_next' and 'duration' in patch
                        and self.project.note_patches.get(row['partner'], {}).get('deleted'))
                    or (kind == 'split_note' and patch.get('split'))
                    or (kind == 'edit_lyric' and 'lyric' in patch)):
                resolved.add(row['id'])
        return frozenset(resolved)

    def _refresh_review_from_draft(self):
        self.stopReviewAudio()
        self._review_resolved = self._review_draft_resolutions()
        self._restore_review_focus(())

    def _pending_reviews(self, *, filtered=False):
        return [row for key, row in self._review_items.items() if key not in self._review_resolved
                and (not filtered or self._review_filter in ('all', row['group']))]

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

    @staticmethod
    def _review_fix_label(action, note_pitch):
        kind = action.get('type')
        if kind == 'set_pitch':
            target = action.get('pitch')
            if type(target) is int and 0 <= target <= 127:
                delta = target - note_pitch if type(note_pitch) is int else action.get('delta')
                if delta == -12:
                    return tr('降八度') + ' (-12)'
                if delta == 12:
                    return tr('升八度') + ' (+12)'
                names = ('C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B')
                note_name = f'{names[target % 12]}{target // 12 - 1}'
                return tr('改为 {0}').format(note_name)
        return tr({
            'delete_note': '删除碎音',
            'merge_next': '合并为单音符',
            'split_note': '在变音处拆分',
            'insert_note': '补回音符',
        }.get(kind, '一键修正'))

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
            rows.append({**row, 'note_id': note.get('id', ''), 'reason': tr(row['reason']),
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

    @Slot()
    def toggleReviewPanel(self):
        self.setReviewPanelOpen(not self._review_panel_open)

    @Slot(bool)
    def setReviewPanelOpen(self, opened):
        if opened == self._review_panel_open or (opened and not self.project):
            return
        self._review_panel_open = opened
        self.reviewChanged.emit()
        if opened:
            if not self._review_active:
                self.stepReviewItem(1)
        else:
            self.stopReviewAudio()
            self._review_active = ''
            self.reviewFocusChanged.emit()

    @Slot(str)
    def setReviewCategoryFilter(self, category):
        if category in ('all', 'pitch', 'split_ghost', 'lyric_gap') and category != self._review_filter:
            self._review_filter = category
            self.reviewChanged.emit()
            if not any(row['id'] == self._review_active for row in self._pending_reviews(filtered=True)):
                self._review_active = ''
                self.stepReviewItem(1)

    @Slot(str)
    def focusReviewItem(self, item_id):
        row = self._review_items.get(item_id)
        if not row or item_id in self._review_resolved or self.worker.kind:
            return
        if self._review_active != item_id:
            self.stopReviewAudio()
            self._review_notice = ''
        self._review_active = item_id
        if row['trackId']:
            self.focusTrack(row['trackId'])
            note = self.project.notes.get(row['note_id'])
            if note:
                self.selectNote(note['id'])
            else:
                self.selectSpan(row['start'], row['end'])
            track = note or row
            self.setViewport(track['start'] - self._span * .20, self._span)
            self.noteLocated.emit(track['pitch'], row['trackId'], note['id'] if note else '')
        self.reviewFocusChanged.emit()

    @Slot(int)
    def stepReviewItem(self, delta):
        keys = [row['id'] for row in self._pending_reviews(filtered=True)]
        if not keys:
            self.stopReviewAudio()
            self._review_active = ''
            self.reviewFocusChanged.emit()
        else:
            index = keys.index(self._review_active) if self._review_active in keys else (-1 if delta >= 0 else 0)
            self.focusReviewItem(keys[(index + (1 if delta >= 0 else -1)) % len(keys)])

    @Property(str, notify=reviewAudioChanged)
    def reviewAudioMode(self):
        return self._review_audio_mode

    @Property(bool, notify=reviewAudioChanged)
    def reviewMixAvailable(self):
        return any(sources.get('mix') for sources in self._review_sources.values())

    @Property(str, notify=reviewAudioChanged)
    def reviewAudioPlayingId(self):
        return str(self._review_preview.active_key)

    @Slot(str)
    def setReviewAudioMode(self, mode):
        if mode != self._review_audio_mode and (mode == 'dry' or mode == 'mix' and self.reviewMixAvailable):
            self.stopReviewAudio()
            self._review_audio_mode = mode
            self.reviewAudioChanged.emit()

    @Slot(str)
    def toggleReviewAudio(self, item_id):
        row = self._review_items.get(item_id)
        if not row or item_id in self._review_resolved:
            return
        previous = self._review_audio_request
        self.stopReviewAudio()
        if previous is not None and previous[0] == item_id:
            return
        path = self._review_sources.get(row['voice'], {}).get(self._review_audio_mode)
        if path is None:
            self._review_notice = tr('该声部没有可试听的音频。')
            self.reviewFocusChanged.emit()
            return
        self._review_audio_request = (item_id, path)
        if self._review_notice:
            self._review_notice = ''
            self.reviewFocusChanged.emit()
        self._start_review_audio()

    def _start_review_audio(self):
        request = self._review_audio_request
        if request is None or self._review_audio_worker.kind:
            return
        identity, path = request
        row = self._review_items[identity]
        preview = self._review_preview

        def finish(played, error):
            if self._review_audio_request is not request:
                self._start_review_audio()
            elif error is not None:
                self._review_audio_request = None
                self._review_notice = tr('无法试听该音频片段。')
                self.reviewFocusChanged.emit()
            elif played and preview.playing:
                self._review_audio_timer.start()
            else:
                self._review_audio_request = None
            if self._review_audio_request is None and self._audio_focus is not None:
                self._audio_focus.release('tuning_review')
            self.reviewAudioChanged.emit()

        def start():
            if self._review_audio_request is request:
                self._review_audio_worker.start('audition', lambda stop, _send: preview.play(
                    path, row['start'], row['end'], key=identity, cancelled=stop.is_set), finish)

        if self._audio_focus is None:
            start()
        else:
            self._audio_focus.claim('tuning_review', start)

    def _poll_review_audio(self):
        if not self._review_preview.playing:
            was_transport = self._transport_active
            self._transport_active = False
            if self._audio_focus is not None:
                self._audio_focus.release('tuning_review')
            self._review_audio_timer.stop()
            self._review_audio_request = None
            self.reviewAudioChanged.emit()
            if was_transport:
                self.referenceTransportChanged.emit()
        elif self._transport_active:
            self.referenceTransportChanged.emit()

    @Slot()
    def stopReviewAudio(self):
        had_request = bool(self._review_audio_request)
        was_transport = self._transport_active
        self._review_audio_request = None
        self._transport_active = False
        self._review_audio_worker.cancel()
        self._review_audio_timer.stop()
        self._review_preview.stop()
        if self._audio_focus is not None:
            self._audio_focus.cancel_request('tuning_review')
            if self._audio_focus.owns('tuning_review'):
                self._audio_focus.release('tuning_review')
        if had_request:
            self.reviewAudioChanged.emit()
        if was_transport:
            self.referenceTransportChanged.emit()

    def _reference_transport_audio(self):
        if self._studio_reference and Path(self._studio_reference).is_file():
            return Path(self._studio_reference)
        ref_sources = (self._prepared_reference or {}).get('sources') or {}
        for voice in ('lead', 'vocals', 'backing'):
            cand = ref_sources.get(voice)
            if cand and Path(cand).is_file():
                return Path(cand)
        for voice in ('lead', 'vocals', 'backing'):
            entry = self._review_sources.get(voice, {})
            for mode in (self._review_audio_mode, 'dry', 'mix'):
                cand = entry.get(mode)
                if cand and Path(cand).is_file():
                    return Path(cand)
        return None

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

    @Slot(float, result=bool)
    def toggleReferenceTransport(self, start_sec=-1.0):
        if self._transport_active or self._review_audio_request is not None:
            self.stopReviewAudio()
            return False
        if not self.project:
            return False
        path = self._reference_transport_audio()
        if path is None:
            self._studio_notice = tr('当前工程尚未绑定参考干声，无法试听。')
            self.changed.emit()
            return False
        if start_sec is not None and math.isfinite(start_sec) and start_sec >= 0.0:
            origin = float(start_sec)
        elif self._selected_notes:
            starts = [self.project.notes[i]['start'] for i in self._selected_notes if i in self.project.notes]
            origin = min(starts) if starts else max(0.0, self._left)
        else:
            origin = max(0.0, self._left)
        end = min(max(self.project.maximum, origin + 1.0), origin + 20.0)
        if end <= origin + 0.05:
            end = origin + 5.0
        request = ('__transport__', path)
        self._review_audio_request = request
        preview = self._review_preview

        def finish(played, error):
            if self._review_audio_request is not request:
                return
            if error is not None or not played or not preview.playing:
                self._review_audio_request = None
                self._transport_active = False
                if self._audio_focus is not None:
                    self._audio_focus.release('tuning_review')
                if error is not None:
                    self._studio_notice = tr('无法试听参考音频。')
                    self.changed.emit()
            else:
                self._transport_start = origin
                self._transport_end = end
                self._transport_wall = monotonic()
                self._transport_active = True
                self._review_audio_timer.start()
            self.reviewAudioChanged.emit()
            self.referenceTransportChanged.emit()

        def start():
            if self._review_audio_request is request:
                self._review_audio_worker.start(
                    'audition',
                    lambda stop, _send: preview.play(
                        path, origin, end, key='__transport__', pad_sec=0.0, cancelled=stop.is_set),
                    finish,
                )

        if self._audio_focus is None:
            start()
        else:
            self._audio_focus.claim('tuning_review', start)
        return True

    def _resolve_review(self, identities, current):
        before = [row['id'] for row in self._pending_reviews(filtered=True)]
        self._review_resolved = self._review_resolved.union(identities)
        self.stopReviewAudio()
        self._review_notice = ''
        self._review_active = ''
        self.reviewChanged.emit()
        index = before.index(current) + 1 if current in before else 0
        next_id = next((key for key in before[index:] + before[:index] if key not in self._review_resolved), '')
        if self._review_panel_open and next_id:
            self.focusReviewItem(next_id)
        else:
            self.reviewFocusChanged.emit()

    def _restore_review_focus(self, restored):
        self.reviewChanged.emit()
        if self._review_panel_open:
            pending = [row['id'] for row in self._pending_reviews(filtered=True)]
            restored_item = next((key for key in pending if key in restored), '')
            if restored_item:
                self.focusReviewItem(restored_item)
            elif self._review_active not in pending:
                self.stepReviewItem(1)

    def _review_error(self, identity, error):
        self._review_notice = tr(str(error))
        self._remember_edit_issue(identity, error)
        self.reviewFocusChanged.emit()

    @staticmethod
    def _deleted_review_notes(edits, notes):
        return [row for row in edits if row.get('note_id') not in notes] + [
            {'note_id': identity, 'deleted': True} for identity in sorted(notes)]

    def _review_fix_edits(self, row):
        project = self.project
        editor, edits = project.score_editor, project.note_edits
        action, identity = row['action'], row['note_id']
        kind = action['type']
        if kind == 'insert_note':
            index = project.tracks[row['trackId']]['index']
            step = next(part[2] for (track, _), part in editor.parts.items() if track == index)
            start = round(editor.clock.to_position(row['start']) / step)
            end = round(editor.clock.to_position(row['end']) / step)
            return [*edits, {'op': 'insert', 'insert_id': row['insert_id'], 'track_index': index,
                             'onset': start, 'duration': end - start, 'pitch': row['pitch'], 'lyric': row['lyric']}]
        if identity not in project.notes:
            raise ValueError('找不到对应的工程音符。')
        if kind == 'set_pitch':
            return editor.update(edits, identity, {'pitch': action['pitch']})
        if kind == 'delete_note':
            return self._deleted_review_notes(edits, {identity})
        if kind == 'merge_next':
            return plan_merge_notes(editor, identity, row['partner'], edits)
        if project.note_patches.get(identity, {}).get('split'):
            raise ValueError('请先撤销已有的音符拆分。')
        target = editor.targets[identity]
        onset = round((editor.clock.to_position(float(action['split_time'])) - target.offset) / target.step)
        return editor.update(edits, identity, {'split': {'onset': onset, 'pitch': action['second_pitch']}})

    @Slot(str, result=bool)
    def applyReviewFix(self, item_id):
        row = self._review_items.get(item_id)
        if not row or item_id in self._review_resolved or self._editing_blocked or row['action'].get('type') not in _REVIEW_FIXES:
            return False
        self.setMode('single')
        self.focusReviewItem(item_id)
        try:
            if not row['trackId']:
                raise ValueError('找不到对应的工程声部。')
            if reason := self._score_block():
                raise ValueError(reason)
            project = self.project.with_note_edits(normalize_edits(self._review_fix_edits(row)))
            self._commit_review_score(project, [item_id], item_id)
            return True
        except (ValueError, KeyError, TypeError, OverflowError, StopIteration) as error:
            notice = error if isinstance(error, ValueError) else '核对建议缺少有效的修正数据。'
            self._review_error(row['note_id'], notice)
            return False

    def _commit_review_score(self, project, identities, current):
        previous = self.project
        same_geometry = previous.notes.keys() == project.notes.keys() and all(
            (note['start'], note['end']) == (project.notes[key]['start'], project.notes[key]['end'])
            for key, note in previous.notes.items())
        rows = self._regions if same_geometry else project.rebase_regions(previous, self._regions)
        self._record_edit()
        self._selected_notes = tuple(identity for identity in self._selected_notes if identity in project.notes)
        self._replace_edits(project, rows, '已修正核对项，可撤销。')
        self._resolve_review(identities, current)

    @Slot(str, str, result=bool)
    def applyReviewLyric(self, item_id, text):
        row = self._review_items.get(item_id)
        if not row or item_id in self._review_resolved or row['category'] != 'lyric_suspect' or self._editing_blocked:
            return False
        self.setMode('single')
        self.focusReviewItem(item_id)
        before = self.project
        if not self.editNoteLyric(row['note_id'], text):
            self._review_notice = self.message
            self.reviewFocusChanged.emit()
            return False
        if self.project is before:
            self._record_edit()
        self._resolve_review([item_id], item_id)
        self.editStatusChanged.emit()
        return True

    @Slot(str)
    def dismissReviewItem(self, item_id):
        if item_id in self._review_items and item_id not in self._review_resolved and self._can_edit_regions():
            self._record_edit()
            self._resolve_review([item_id], item_id)
            self.editStatusChanged.emit()

    def _auto_review_ghosts(self):
        return [row for row in self._pending_reviews() if row['tier'] == 'high' and row['category'] == 'ghost_note'
                and row['action'].get('high_confidence') is True and row['note_id'] in self.project.notes]

    @Slot(result=bool)
    def cleanAllHighConfidenceGhosts(self):
        ghosts = self._auto_review_ghosts()
        if not ghosts or self._editing_blocked:
            return False
        self.setMode('single')
        self.focusTrack(ghosts[0]['trackId'])
        notes = {row['note_id'] for row in ghosts}
        try:
            if reason := self._score_block():
                raise ValueError(reason)
            edits = normalize_edits(self._deleted_review_notes(self.project.note_edits, notes))
            project = self.project.with_note_edits(edits)
            self._commit_review_score(project, [row['id'] for row in ghosts], self._review_active)
            return True
        except ValueError as error:
            self._review_error('', error)
            return False

    @Property(int, notify=editingIssuesChanged)
    def issueCount(self):
        return len(self.editingIssues()['rows']) + self.reviewProgress['remainingHigh']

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
        normalized = normalize_edits(edits)
        strokes = self._rebase_pitch_strokes(previous, normalized)
        project = previous.with_edits(normalized, strokes)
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
            edits = editor.update(self.project.note_edits, identity, {'split': {'onset': onset, 'pitch': note['pitch']}})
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
        primary = self._selected_notes[-1]
        note = self.project.notes.get(primary)
        if not note:
            return False
        target_pitch = max(0, min(127, int(note['pitch']) + int(semitones)))
        if target_pitch == note['pitch']:
            return False
        ok = self.editNoteGeometry(primary, 'move', note['start'], target_pitch, False)
        if ok:
            self.playPianoNote(target_pitch, True)
        return ok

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
        return {
            'count': len(notes),
            'minPitch': min(pitches),
            'maxPitch': max(pitches),
            'canMerge': len(notes) >= 2 and not self._score_block(),
            'canDelete': not self._score_block(),
            'hasCurve': has_curve,
        }

    def _commit_note(self, identity, changes, notice):
        return self._commit_notes({identity: changes}, notice)

    def _commit_notes(self, changes, notice):
        previous = self.project
        edits = previous.score_editor.update_many(previous.note_edits, changes)
        if tuple(edits) == previous.note_edits:
            return True
        strokes = self._rebase_pitch_strokes(previous, edits)
        project = previous.with_edits(edits, strokes)
        timing = any((previous.notes[key]['start'], previous.notes[key]['end'])
                     != (project.notes[key]['start'], project.notes[key]['end']) for key in changes)
        rows = project.rebase_regions(previous, self._regions) if timing else self._regions
        self._record_edit()
        selected = tuple(i for i in self._selected_notes if i in changes) or tuple(changes)
        self._selected_region, self._selected_notes = '', selected
        self._start, self._end = self._note_bounds(project, self._selected_notes)
        self._replace_edits(project, rows, notice)
        return True

    def _edit_state(self):
        return (self.project.note_edits, self.project.pitch_strokes, self._regions,
                frozenset(self._muted_regions), self._expression_gestures, self._review_resolved)

    def _record_edit(self):
        self._history.record(self._edit_state())

    def _replace_edits(self, project, rows, notice, *, muted=None, notify=True):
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
            edits, strokes, rows, muted, gestures, resolved = state
            if (edits or strokes) and self._preset:
                raise ValueError('请先解除预设绑定，再恢复改谱或手绘。')
            project = self.project.with_edits(edits, strokes)
            restored_review = self._review_resolved - resolved
            review_changed = self._review_resolved != resolved
            self._review_resolved = resolved
            if project is self.project and rows == self._regions and muted == self._muted_regions and gestures == self._expression_gestures:
                if review_changed:
                    self._restore_review_focus(restored_review)
                return
            if self.project.note_edits != project.note_edits and self._selected_notes:
                self._start, self._end = self._note_bounds(project, self._selected_notes)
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

    @Slot()
    def migrateLegacy(self):
        if self._legacy and not self._editing_blocked:
            try:
                if self._drafts.legacy(self.project.sha256)['revision'] != self._legacy_revision:
                    raise ValueError('旧草稿已被更新，请重新载入工程查看最新版。')
                rows = self.project.expand_legacy(self._legacy, self._targets)
                self._options.update(deepcopy(self._legacy['tool']))
                self._regions, self._legacy, self._preset = rows, None, None
                self.regionsChanged.emit()
                self._dirty_draft()
                self.message = tr('已将旧片段按原轨道展开；旧草稿未改动。')
                self.changed.emit()
            except (ValueError, OSError) as error:
                self._error(error)

    @Slot()
    def freeze(self):
        if self.worker.kind or not self._flush_draft():
            return
        try:
            options, preset = self._execution()
            project, job, artifact = self.project, self.job, self.artifact
            plan = freeze_plan(project, self._regions, options, preset)
        except (ValueError, OSError) as error:
            self._error(error)
            return

        def work(stop, send):
            _verify_input(project, job, artifact, stop)
            return _preview(project, options, stop, send)

        def finish(value):
            summary, self._parameter_style = value
            self._plan, self._summary = plan, summary
            self.state, self.message = 'frozen', tr('计划已冻结，可生成独立候选。')

        self._command('freezing', '正在核对输入、轨道和参数差异…', work, finish)

    @Slot()
    def run(self):
        if not self._plan or self.worker.kind:
            return
        expected, raw = self._plan
        project, job, artifact, session = self.project, self.job, self.artifact, self.session
        resumed = self._reload_session is not None
        baseline = Path(project.project['path'])
        original_source = self._display_source if resumed else str(baseline)

        def work(stop, send):
            return _session_store.execute_frozen_run(
                expected=expected, raw=raw, project=project, job=job, artifact=artifact,
                session=session, resumed=resumed, baseline=baseline,
                original_source=original_source, stop=stop, send=send,
            )

        def finish(value):
            receipt, stale = value
            self.candidate, self._candidate_stale = receipt, bool(stale)
            self._saved_copy = ''
            self.state, self.message = _session_store.classify_run_result(
                receipt, stale, project.project['format'],
            )

        self._command('running', '正在生成独立调音候选…', work, finish)

    @Slot()
    def cancel(self):
        if self.worker.kind in ('tuning-loading', 'tuning-freezing', 'tuning-running',
                                'tuning-exporting'):
            self.worker.cancel()
            self.message = tr('正在取消…')
            self.changed.emit()

    def _verify_candidate(self, stop):
        _verify_input(self.project, self.job, self.artifact, stop)
        verified = workflow.verified_result(self.session)
        if not self.candidate or any(verified.get(key) != self.candidate.get(key)
                                     for key in ('signature', 'output', 'output_sha256')):
            raise ValueError('候选身份已变化，请重新生成或载入。')
        return verified

    def _verify_historical_candidate(self, stop):
        """Recheck a preserved output without promoting it to a verified result."""
        _verify_input(self.project, self.job, self.artifact, stop)
        if not self.candidate or self.candidate.get('historical') is not True:
            raise ValueError('当前不是可核对的保留候选。')
        spec = workflow.read_session(self.session)
        if spec['input_sha256'] != self.project.sha256:
            raise ValueError('保留候选的输入快照与当前调音会话不一致。')
        root = Path(self.session).resolve().parent
        output = workflow._owned(root, Path(self.candidate.get('output', '')))
        receipt = workflow._owned(root, Path(self.candidate.get('receipt', ''))) if self.candidate.get('receipt') else None
        if (not output.is_file() or file_hash(output) != self.candidate.get('output_sha256')
                or output.stat().st_size != self.candidate.get('output_bytes')):
            raise ValueError('保留的历史候选已改变或缺失；未打开文件。')
        if receipt is not None and not receipt.is_file():
            raise ValueError('保留候选的原回执已缺失；未把它当作核验结果。')
        return {'output': str(output), 'receipt': str(receipt) if receipt is not None else ''}

    @Slot()
    def registerResult(self):
        if not self.view['canRegister']:
            return

        def work(stop, _send):
            from vwa.state.task_store import known_job

            self._verify_candidate(stop)
            return workflow.register_result(self.session, job=known_job(self.job))

        def finish(_value):
            self.state, self.message = 'registered', tr('已登记到准备任务。合成后的歌声可在简易混音中导入。')

        self._command('registering', '正在验签并登记调音工程…', work, finish)

    @Slot()
    def openCandidate(self):
        if self.project and self.project.project['format'] == 'acep':
            if not self._saved_copy:
                from vwa.formats.acep_adapter import ACE_HOME
                self._error(ValueError(ACE_HOME))
                return
        elif self.project and self.project.project['format'] == 'ufdata':
            self.message = tr('请在 ACE Studio 的原工程中导入另存的 UFData。')
            self.changed.emit()
            return
        self._open_result('output')

    @Slot(result=QUrl)
    def suggestedCandidatePath(self):
        if self.project is None or self.project.project['format'] != 'acep':
            return QUrl()
        original = Path(self._display_source or self.project.project['path'])
        return QUrl.fromLocalFile(str(original.with_name(original.stem + '-VWA.acep')))

    @Slot()
    def openResultReceipt(self):
        self._open_result('receipt')

    def _open_result(self, key):
        if (self.worker.kind or not self.candidate
                or not (self.candidate.get('receipt_verified') or self.candidate.get('historical'))):
            return

        saved = self._saved_copy if key == 'output' and self.project.project['format'] == 'acep' else ''

        def work(stop, _send):
            result = self._verify_historical_candidate(stop) if self.candidate.get('historical') else self._verify_candidate(stop)
            target = saved or result.get(key)
            if saved:
                if file_hash(Path(target)) != result.get('output_sha256'):
                    raise ValueError('另存的 ACEP 已改变，请打开编辑器手动核对。')
            return target

        def finish(target):
            if not target:
                raise ValueError('保留结果没有可打开的回执文件。')
            self.state = 'ready' if self._candidate_stale else 'done'
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(_session_store.local_file_path(target))):
                raise ValueError('系统未能打开文件，请按路径手动打开。')
            historical = self.candidate.get('historical') is True
            if key == 'output':
                self.message = tr('已打开保留的历史候选，请人工核对；它仍未通过当前完整回执核验。'
                                  if historical else '已打开独立候选，请在编辑器中核对。')
            else:
                self.message = tr('已打开保留候选的原回执，供人工核对。'
                                  if historical else '已打开核验回执。')

        self._command('checking', '正在核验候选工程…', work, finish)

    @Slot(QUrl)
    def exportCandidate(self, url):
        if self.worker.kind or not self.candidate or not self.candidate.get('receipt_verified') or not url.isLocalFile():
            return

        def work(stop, _send):
            verified = self._verify_candidate(stop)
            target = url.toLocalFile()
            with song_writes.writing(target):
                return workflow.export_verified_copy(verified, target, cancel=lambda: _stop_check(stop))

        def finish(path):
            self._saved_copy = path
            self.state, self.message = 'done', tr('已另存并核验独立工程：') + path

        self._command('exporting', '正在核验并另存工程…', work, finish)

    @Slot()
    def openMixdown(self):
        self.parent().navigate('audio_mixdown')

    def _bound(self, document, raw, *, before=None, style_dependency=None):
        indices = self._indices()
        bindings = {'vocal_tracks': indices, 'confirm_candidate_baseline': self._confirmed,
                    'reference_audio': [row for row in self._options['reference_sources'] if row['track_index'] in indices],
                    'retained_project': [row for row in self._options['retained_sources'] if row['track_index'] in indices]}
        if self._options['reference_calibration']:
            bindings['calibration_profile'] = self._options['reference_calibration']
        return plan_application(document, self.project.project, bindings, raw_document=raw, before=before,
                                style_dependency=style_dependency)

    def style_trial_identity(self):
        return (self.project, self._active, self._start, self._end, self._regions,
                self._options['expression_mode'], self._preset)

    def style_trial_target(self):
        return {'ready': bool(self.project and self._active in self.project.editable
                              and self._end > self._start and not self._editor_block()),
                'title': Path(self._display_source or self.project.project['path']).stem if self.project else '',
                'track': self.project.tracks.get(self._active, {}).get('name', '') if self.project else '',
                'start': self._start, 'end': self._end, 'reason': tr(self._editor_block())}

    def style_reference_seed(self):
        if not self.project:
            return None
        return (self.project.project['path'], self.project.sha256,
                self.project.tracks.get(self._active, {}).get('index'), (self._start, self._end))

    def plan_style_trial(self, recipe):
        from vwa.tuning.style_authoring import brush_for_recipe

        if reason := self._editor_block():
            raise ValueError(reason)
        time_range_settings((self._start, self._end))
        project = self.project
        row = project.region(self._active, self._start, self._end, brush_for_recipe(recipe))
        if row is None:
            raise ValueError('目标选区没有可试套的音符。')
        regions = project.overlay_regions(self._regions, [row])
        options = self._draft_options()
        for key in _BRUSH_KEYS:
            options[key] = deepcopy(engine.DEFAULTS[key])
        selected = {region['recipe']['track_index'] for region in regions} | project.edit_track_indices()
        options.update(track_indices=sorted(selected), style_regions=project.verify_regions(regions))
        focus = next(index for index, entry in enumerate(regions) if entry['id'] == row['id'])
        return {'target': self.style_trial_identity(), 'project': project, 'regions': regions, 'options': options,
                'focus': focus}

    def run_style_trial(self, plan, stop, send):
        details = {}

        def inspect(report):
            style = report.get('style', {})
            rows = style.get('regions', [])
            chosen = rows[plan['focus']] if plan['focus'] < len(rows) else {}
            pitch = chosen.get('pitch', {})
            actions = [action for track in pitch.get('tracks', []) for action in track.get('gestures', [])]
            protected = sum(len(track.get('skipped_notes', [])) + len(track.get('omitted_gestures', []))
                            for track in pitch.get('tracks', []))
            details.update(hasEffect=bool(chosen.get('applied_controls') and report['curve_changes']),
                           actions=len(actions), guarded=protected)

        label, _ = _preview(plan['project'], plan['options'], stop, send, inspect_report=inspect)
        if details.get('actions') or details.get('guarded'):
            label += ' ' + tr('唱腔动作 {actions} 项，跳过 {guarded} 项。').format(**details)
        if not details.get('hasEffect'):
            label += ' ' + tr('当前配方在该选区未产生可写变化。')
        return {'summary': label, 'hasEffect': details.get('hasEffect', False)}

    def apply_style_trial(self, plan):
        if not self._can_edit_regions() or plan['target'] != self.style_trial_identity():
            raise ValueError('风格或目标选区已变化，请重新试套。')
        return self._commit_regions(plan['regions'], '已应用风格配方，可冻结预览并生成候选。')

    def use_workshop_style(self, recipe, *, default_template=None):
        changes = {'style_recipe': recipe, 'performance_style': 'none',
                   'style_pitch': recipe_has_pitch(recipe), 'style_detail': None,
                   'style_strength': recipe['document']['payload']['default_strength']}
        if default_template == self._options['style_technique']:
            changes.update(style_technique=style_catalog.DEFAULT_TECHNIQUE_ID, technique_pitch=False)
        self._options = draft_options({**self._options, **changes})
        self._preset, self._selected_region = None, ''
        self._dirty_draft()
        self.state = 'ready'
        self.message = tr('已选用本机默认风格。可以调节强度，或应用到时间选区。' if default_template
                          else '已选用外部风格。可以调节强度，或应用到时间选区。')
        self.changed.emit()

    def _check_preset_source(self, document):
        payload = document['payload']
        mode = payload['expression_mode']
        if mode == 'preserve':
            return
        self.project.validate_source({'expression_mode': mode, **{
            'reference_' + name: True for name in payload.get('reference_controls', [])}},
            self._indices(segments=True))
        if self._regions or self.project.has_score_changes:
            raise ValueError('此预设包含参数来源。请在没有逐轨片段的工程上绑定。')

    def _rebind_preset(self):
        if self._preset and self.project:
            self._preset = self._bound(self._preset['document'], self._preset['document_text'],
                                       style_dependency=self._preset.get('style_dependency_text'))

    def _preset_review_stamp(self):
        return (self.project.sha256, self._indices(), self._confirmed,
                deepcopy(self._options), self._edit_state())

    def _load_preset(self, row):
        value = self._library.get_snapshot(row['id'], row['version'])
        if value['entry']['sha256'] != row['sha256']:
            raise ValueError('预设版本已改变，请重新选择。')
        document = value['document']
        if document['type'] == 'style_recipe':
            value['style_recipe'] = freeze_recipe(value['raw'])
        elif isinstance(reference := document['payload']['style']['ref'], dict):
            try:
                value['style_dependency'] = self._library.get_snapshot(reference['id'], reference['version'])['raw']
            except PresetError as error:
                if error.code != 'preset_not_found':
                    raise
                raise ValueError(tr('请先导入依赖的风格配方 {recipe}。')
                                 .format(recipe=reference['id'] + '@' + reference['version'])) from error
        return value

    @Slot(str)
    def previewPreset(self, key):
        if not self.project or key not in self._presets or self.worker.kind or self._legacy:
            return
        row = self._presets[key]
        self._preset_review = None

        def finish(value):
            document = value['document']
            if value.get('style_recipe'):
                payload = document['payload']
                channels = [tr(_RECIPE_CHANNELS[item['channel']]) for item in payload['controls']]
                if payload['pitch']['enabled']:
                    channels.append(tr('音高'))
                summary = {'name': document['metadata']['name'], 'isRecipe': True,
                           'channels': '、'.join(channels),
                           'strength': payload['default_strength']}
            else:
                self._check_preset_source(document)
                plan = self._bound(document, value['raw'], before=self._options,
                                   style_dependency=value.get('style_dependency'))
                brush_only = bool(self._regions or self.project.has_score_changes)
                summary = {'name': plan['preset']['name'], 'changes': plan['changes'],
                           'missing': [] if brush_only else plan['missing'], 'brushOnly': brush_only}
            self._preset_review = {
                'entry': row, 'stamp': self._preset_review_stamp(),
                'summary': summary,
            }
            self.message = tr('预设差异已准备，确认后才会应用。')
            self.state = 'ready'

        self._command('preset', '正在读取预设版本…', lambda _stop, _send: self._load_preset(row), finish)

    @Slot()
    def dismissPresetReview(self):
        if self._preset_review is not None:
            self._preset_review = None
            self.changed.emit()

    @Slot()
    def confirmPreset(self):
        review = self._preset_review
        if not self.project or not review or self._editing_blocked:
            return
        row = review['entry']
        self._preset_review = None

        def finish(value):
            if self._preset_review_stamp() != review['stamp']:
                raise ValueError('工程或预设已变化，请重新预览。')
            if recipe := value.get('style_recipe'):
                self.use_workshop_style(recipe)
                return
            self._check_preset_source(value['document'])
            plan = self._bound(value['document'], value['raw'], style_dependency=value.get('style_dependency'))
            if self._regions or self.project.has_score_changes:
                self._options.update({key: deepcopy(plan['controls'].get(key, engine.DEFAULTS[key])) for key in _BRUSH_KEYS})
                self._dirty_draft(invalidate=False)
                self.message = tr('预设已成为下一片段的风格；现有片段保留。')
            else:
                self._preset = plan
                if plan['options'] is not None:
                    self._options = deepcopy(plan['options'])
                else:
                    self._options.pop('style_recipe', None)
                    self._options.update(deepcopy(plan['controls']))
                    self._options.update(reference_calibration=plan['bindings'].get('calibration_profile'),
                                         reference_sources=plan['bindings'].get('reference_audio', []),
                                         retained_sources=plan['bindings'].get('retained_project', []),
                                         retained_project=None)
                self._dirty_draft()
                self.message = tr('已绑定预设到当前工程。冻结前可查看或补齐所需的本地来源。')
            self.state = 'ready'

        self._command('preset', '正在核验并应用预设…', lambda _stop, _send: self._load_preset(row), finish)

    @Slot()
    def unbindPreset(self):
        if self._preset and not self._editing_blocked:
            self._preset = None
            self._preset_review = None
            self._dirty_draft()
            self.message = tr('已解除工程预设关联；当前设置保留。')
            self.changed.emit()

    @Slot(str)
    def savePreset(self, name):
        if self.worker.kind:
            return
        try:
            document = make_document(self._options, name)
        except ValueError as error:
            self._error(error)
            return

        def work(_stop, _send):
            self._library.put_document(document, expected_revision=self._library.snapshot()['revision'])
            return self._library.snapshot()

        self._preset_task(work, '预设已添加到本机库。')

    @Slot(QUrl)
    def importPresets(self, url):
        if not url.isLocalFile():
            return

        def work(_stop, _send):
            self._library.import_file(url.toLocalFile(), expected_revision=self._library.snapshot()['revision'])
            return self._library.snapshot()

        self._preset_task(work, '预设已附加到本机库；现有预设未覆盖。')

    @Slot(QUrl, str)
    def exportPreset(self, url, key):
        if not url.isLocalFile() or key not in self._presets:
            return
        row = self._presets[key]

        def work(_stop, _send):
            self._library.export_file(row['id'], row['version'], url.toLocalFile())
            return self._library.snapshot()

        self._preset_task(work, '预设已导出。')

    def _preset_task(self, work, label):
        def finish(snapshot):
            self._set_catalog(snapshot)
            self.presetLibraryChanged.emit()
            self.state, self.message = 'ready', tr(label)

        self._command('preset', '正在处理本机预设库…', work, finish)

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
