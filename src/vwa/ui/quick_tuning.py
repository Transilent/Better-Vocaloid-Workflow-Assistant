"""Application-owned Quick tuning workflow. QML observes state and sends commands."""

from functools import cached_property
import logging
import math
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QFileSystemWatcher, QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QGuiApplication

from vwa.app.common import DATA_ROOT
from vwa.app.i18n import tr
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.state.preset_store import PresetStore
from vwa.state.undo_stack import AutoSave
from vwa.tuning import style_catalog
from vwa.tuning import tuning_engine as engine  # noqa: F401
from vwa.tuning import tuning_timeline as _session_store  # noqa: F401
from vwa.tuning import tuning_workflow as workflow  # noqa: F401
from vwa.tuning.review_audio_preview import ReviewAudioPreview
from vwa.tuning.tuning_expression_helpers import REFERENCE_DETAIL_DEFAULTS
from vwa.tuning.tuning_timeline import (
    SourceChanged,
    TuningState,
    draft_options,
    draft_projection as _draft_projection,  # noqa: F401
    load_project as _load_project,  # noqa: F401
)
from vwa.ui.quick_tuning_edits import QuickTuningEditsMixin
from vwa.ui.quick_tuning_loader import (
    QuickTuningLoaderMixin,
    default_tuning_options,  # noqa: F401
    resume_project as _resume_project,  # noqa: F401
    session_intent as _session_intent,  # noqa: F401
)
from vwa.ui.quick_tuning_phrases import PhraseDirectory, load_phrase_data  # noqa: F401
from vwa.ui.quick_tuning_presets import QuickTuningPresetsMixin
from vwa.ui.quick_tuning_review import QuickTuningReviewMixin
from vwa.ui.quick_tuning_studio import QuickTuningStudioMixin
from vwa.ui.quick_tuning_view import (  # noqa: F401
    _BRUSH_KEYS,
    _PORTABLE_PREFERENCE_KEYS,
    _RECIPE_CHANNELS,
    _REFERENCE_FLAGS,
    _REGION_BRUSH_FIELDS,
    _REVIEW_CATEGORIES,
    _REVIEW_FIXES,
    _SETTING_KEYS,
    _SOURCES,
    _view_brush,
    build_lyric_batch_view,
    build_lyric_context,
    build_region_rows,
    build_selected_note_view,
    build_selected_region_info,
    build_view,
)
from vwa.ui.quick_undo import QtUndoHistory
from vwa.ui.quick_work import SHUTDOWN_TIMEOUT, wait_for_lanes

_LOG = logging.getLogger(__name__)


class QuickTuning(QuickTuningLoaderMixin, QuickTuningStudioMixin, QuickTuningReviewMixin, QuickTuningEditsMixin, QuickTuningPresetsMixin, QObject):
    showNegotiation = Signal()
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
    acepRedirectRequested = Signal(str, str)
    scoreAuditChanged = Signal()
    hostReadinessChanged = Signal()

    @cached_property
    def _timeline_controller(self):
        from vwa.ui.quick_tuning_canvas import TuningTimelineController
        return TuningTimelineController(self)

    @Property(QObject, constant=True)
    def timeline(self):
        return self._timeline_controller

    phrases = Property(QObject, lambda self: self._phrases, constant=True)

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
        self._tone_rescue_intensity = 'standard'
        self._review_audio_mode = 'dry'
        self._review_sources = {}
        self._review_end = 0.
        self._pending_review_focus = ''
        self._review_notice = ''
        self._score_audit = {}
        self._host_readiness = {}
        self._native_locked_notes = frozenset()
        self._user_locked_notes = frozenset()
        self._user_unlocked_notes = frozenset()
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
        self.worker.changed.connect(self._flush_pending_review_focus)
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
        self._editor_debounce = QTimer(self)
        self._editor_debounce.setSingleShot(True)
        self._editor_debounce.setInterval(150)
        self._editor_debounce.timeout.connect(self._handle_external_editor_change)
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
        self._phrases = PhraseDirectory(self)
        self._gpu_curve_revision = 0
        self._gpu_segment_cache = {}
        self.studioCurvesChanged.connect(self._bump_gpu_curves)
        self.studioReferencePitchChanged.connect(self._bump_gpu_curves)
        self.parameterPlotChanged.connect(self._bump_gpu_curves)
        self.pitchCurvesChanged.connect(self._bump_gpu_curves)
        self.notesChanged.connect(self._bump_gpu_curves)
        self.beatMarksChanged.connect(self._bump_gpu_curves)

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

    def _error(self, error):
        if isinstance(error, SourceChanged):
            self._plan, self._summary = None, ''
            self._candidate_stale = bool(self.candidate)
        self.state = 'cancelled' if isinstance(error, InterruptedError) else 'failed'
        self.message = tr(str(error)[:1400])
        self.changed.emit()

    def _command(self, kind, label, work, finish, *, on_error=None):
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
                if on_error is not None:
                    on_error(error)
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
        return build_selected_region_info(self._region(self._selected_region), self.project, self._muted_regions)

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
        from vwa.tuning.desktop_score import FIELD_LABELS, note_fields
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

    # Public collaborator facade for PhraseDirectory, QuickStyleBoard, and QuickBridge
    active_track = property(lambda self: self._active)
    display_source = property(lambda self: self._display_source)
    editing_blocked = property(lambda self: self._editing_blocked)
    preset_library = property(lambda self: self._library)
    region_records = property(lambda self: self._regions)
    selected_notes = property(lambda self: self._selected_notes)
    selected_tracks = property(lambda self: tuple(self._selected))
    tuning_options = property(lambda self: self._options)

    def can_edit_regions(self): return self._can_edit_regions()
    def commit_notes(self, changes, notice): return self._commit_notes(changes, notice)
    def commit_regions(self, rows, notice): return self._commit_regions(rows, notice)
    def flush_draft(self): return self._flush_draft()
    def has_phrase_reference_audio(self): return self._resolve_phrase_audio_path() is not None
    def is_review_ready(self): return self._review_ready()
    def notify_review_blocked(self, text): return self._review_blocked(text)
    def preset_entry(self, key): return self._presets.get(key)
    def region_record(self, identity): return self._region(identity)
    def report_error(self, error): self._error(error)
    def review_tracks(self): return self._review_tracks()
    def score_block_reason(self): return self._score_block()
    def set_preset_catalog(self, snapshot): self._set_catalog(snapshot)

    def clear_review_notice(self):
        self._review_notice = ''
        self.reviewFocusChanged.emit()

    def load_project_path(self, path, job='', artifact=None, *, after_load=None):
        return self._load(path, job, artifact, after_load=after_load)

    def push_history_command(self, label, undo, redo, *, skip_initial_redo=False):
        self._history.push_command(label, undo, redo, skip_initial_redo=skip_initial_redo)

    def run_command(self, kind, label, work, finish, *, on_error=None):
        return self._command(kind, label, work, finish, on_error=on_error)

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


    @Property('QVariantList', notify=regionsChanged)
    def regions(self):
        return build_region_rows(self.project, self._regions, self._muted_regions)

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
        return build_selected_note_view(self.project, self._selected_notes)

    def _lyric_context(self):
        return build_lyric_context(
            self.project, self._active, self._matches, self._lyric_match_index, self._start, self._end,
        )

    def _lyric_match_scope(self):
        if self._mode == 'multi':
            return range(len(self._matches))
        focused = [index for index, row in enumerate(self._matches) if row['trackId'] == self._active]
        return focused or range(len(self._matches))

    @property
    def _editing_blocked(self):
        return bool(self.worker.kind or self._draft_conflict)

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

    @Property('QVariantMap', notify=lyricBatchChanged)
    def lyricBatch(self):
        review = self._lyric_batch
        if review is None:
            return {}
        return build_lyric_batch_view(
            review,
            scope_current=review['scope'] == self._batch_scope(),
            score_block=self._score_block(),
            editing_blocked=self._editing_blocked,
            can_realign=bool(self._phrases.can_realign(review)),
        )


    @Property(bool, notify=reviewChanged)
    def reviewPanelOpen(self):
        return self._review_panel_open

    @Property(str, notify=reviewChanged)
    def reviewCategoryFilter(self):
        return self._review_filter

    @Property(str, notify=reviewChanged)
    def toneRescueIntensity(self):
        return getattr(self, '_tone_rescue_intensity', 'standard')

    @Property(str, notify=reviewFocusChanged)
    def reviewActiveId(self):
        return self._review_active

    @Property(str, notify=reviewFocusChanged)
    def reviewNotice(self):
        return self._review_notice

    @Property('QVariantMap', notify=scoreAuditChanged)
    def scoreAudit(self):
        return dict(self._score_audit)

    @Property('QVariantMap', notify=hostReadinessChanged)
    def hostReadiness(self):
        return dict(self._host_readiness)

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
                'toneRescueCount': len(self._pending_tone_rescues()),
                'truncated': bool(self._review_summary.get('truncated'))}


    @Property('QVariantList', notify=reviewChanged)
    def reviewItems(self):
        return [self._review_item_row(row) for row in self._pending_reviews(filtered=True)]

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
        self._editor_debounce.stop()
        self._curve_timer.stop()
        self._reclaim_unwritten_draft()
        if self._flush_draft():
            self._clear_recovery_marker(self._owned_recovery_marker)
        self._autosave.cancel()
        watched = self._editor_watch.files() + self._editor_watch.directories()
        if watched:
            self._editor_watch.removePaths(watched)
        lanes = [l for l in (self._review_audio_worker, self._curve_worker, self._preset_worker, self._phrases._render_diff._worker) if l is not None]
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
