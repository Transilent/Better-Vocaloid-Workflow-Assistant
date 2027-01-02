"""Qt projections of the shared workspace, task library and worker commands."""

import os
from contextlib import suppress
from functools import cached_property
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QObject, Property, QSignalBlocker, QUrl, Signal, Slot, QTimer

from vwa.app.common import (
    ROOT,
    load_config,
    output_directory,
)
from vwa.app.component_catalog import COMPONENT_FACTS
from vwa.app.i18n import tr
from vwa.app.operation_diagnostics import clock_text, describe, error_text, journal_for
from vwa.preparation import preparation_commands as preparation
from vwa.preparation.preparation_languages import PROFILES
from vwa.ui import quick_results
from vwa.ui.quick_list_model import VwaListModel
from vwa.ui.quick_media_handoff import verify_task_artifact
from vwa.ui.quick_audio_focus import AudioFocusCoordinator
from vwa.ui.quick_piano_tone import PianoTonePreview
from vwa.ui.quick_work import DeferredPreferenceWrites, SHUTDOWN_TIMEOUT, WorkerLane, wait_for_lanes
from vwa.state.workspace_controller import WorkspaceController
from vwa.state.workspace_settings import ShellAccelerator, component_source_preferences
from vwa.state.ui_state import save_ui_state
from vwa.app.process_control import set_app_closing
from vwa.app.vwa_paths import effective_data_root, effective_jobs_root, environment_value, strip_extended_prefix
from vwa.preparation import workflow


def _can_cancel(kind):
    from vwa.state import task_actions_service as _task_actions
    return kind in ('lyrics', 'artifact-check', 'mixdown-handoff', 'preparation-log') or _task_actions.can_cancel(kind)


_PREPARATION_STEP_LABELS = {
    'metadata': '读取歌曲资料', 'download': '下载或导入素材', 'audio': '读取音频',
    'separation': '分离人声与伴奏', 'midi': '扒谱与写入歌词',
    'subtitles': '生成歌词文件', 'exports': '导出文件',
}
_ACTIVITY_LABELS = {
    'preparation': '准备歌曲', 'delivery-align': '计算音画对齐',
    'delivery-export': '封装导出 MP4', 'delivery-jizura-studio': '准备动态文字 PV 工作台',
    'project-convert-inspect': '读取虚拟歌手工程',
    'project-convert-run': '互转虚拟歌手工程', 'component-remove': '卸载组件',
}
_TASK_STATE_FILTERS = frozenset(('all', 'done', 'pending', 'failed', 'running'))
_TASK_SORTS = frozenset(('recent', 'title'))
_PENDING_TASK_STATES = frozenset(('ready', 'partial', 'paused', 'cancelled', 'interrupted'))
_COMPONENT_CATEGORIES = ('separation', 'lyrics', 'analysis', 'delivery', 'runtime')
# Declarative cancel-dispatch table: (exact_set_or_prefix_tuple, is_prefix, handler).
_CANCEL_HANDLERS = (
    (frozenset(('component',)), False, lambda b, _l: b.cancelOperation()),
    (frozenset(('preparation',)), False, lambda b, _l: b.cancelPreparation()),
    (frozenset(('update-download',)), False, lambda b, _l: b.support.cancelUpdate()),
    (('delivery-', 'style-board-'), True, lambda _b, lane: lane.cancel()),
    (('chorus-',), True, lambda b, _l: b.chorus.cancel()),
    (('convert-', 'project-convert-'), True, lambda b, _l: b.converter.cancel()),
    (('tuning-',), True, lambda b, _l: b.tuning.cancel()),
    (frozenset(('mixdown-export', 'mixdown-install', 'mixdown-support-probe')), False, lambda b, _l: b.mixdown.cancel()),
)
from vwa.ui.quick_models import RowsModel


def _qurl_to_local(value):
    if isinstance(value, QUrl):
        return value.toLocalFile() if value.isLocalFile() else ''
    return None


def _component_result(request, stop, send):
    from vwa.state import task_actions_service as _task_actions
    return _task_actions.component_result(request, stop, send)
def _preparation_style_result(view):
    job = view.get('job')
    done = bool(job and view.get('state') == 'done')
    profile = quick_results.load_prepared_style(job) if done else {}
    diagnostics = quick_results.prepared_diagnostics(job) if done else {}
    return {**view, 'styleProfile': quick_results.prepared_style_view(job, profile), 'diagnostics': diagnostics}


def _run_preparation(draft, existing, retry_cpu, stop, send, *, pause=None, reuse_job='', reprocess=''):
    from vwa.state import task_actions_service as _task_actions
    return _preparation_style_result(_task_actions.run_preparation(
        draft, existing, retry_cpu, stop, send, pause=pause, reuse_job=reuse_job, reprocess=reprocess,
    ))
def _controller_view(controller):
    from vwa.state import task_actions_service as _task_actions
    return _task_actions.controller_view(controller)
def _reference_paths(values):
    from vwa.state import task_actions_service as _task_actions
    return _task_actions.reference_paths(values, url_to_local_fn=_qurl_to_local)
def _task_reference_groups(**kwargs):
    from vwa.state import task_actions_service as _task_actions
    return _task_actions.task_reference_groups(**kwargs, url_to_local_fn=_qurl_to_local)


from vwa.ui.quick_bridge_preparation import QuickBridgePreparationMixin
from vwa.ui.quick_bridge_tasks import QuickBridgeTasksMixin


def _warm_panel_modules(cancel):
    """Import panel definitions serially. Panel construction stays on the GUI thread."""
    import importlib
    import logging

    if os.name == 'nt':
        import ctypes
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentThread.restype = ctypes.c_void_p
        kernel.SetThreadPriority(ctypes.c_void_p(kernel.GetCurrentThread()), -1)
    for name in ('quick_tuning', 'quick_mixdown', 'quick_chorus'):
        if cancel.is_set():
            return
        try:
            importlib.import_module('vwa.ui.' + name)
        except (ImportError, OSError, RuntimeError):
            logging.getLogger(__name__).debug('Panel warmup failed: %s', name, exc_info=True)


class QuickBridge(QuickBridgePreparationMixin, QuickBridgeTasksMixin, QObject):
    verify_task_artifact = staticmethod(verify_task_artifact)

    navigationChanged = Signal()
    userManualRequested = Signal()
    draftChanged = Signal()
    separationAuditionChanged = Signal()

    @Property('QVariantMap', notify=separationAuditionChanged)
    def separationAudition(self):
        return dict(self._audition)

    selectionChanged = Signal()
    componentTaskPlanChanged = Signal()
    componentCardsChanged = Signal()
    componentRailChanged = Signal()
    componentInspectionRequested = Signal()
    queryChanged = Signal()
    optionsChanged = Signal()
    componentSourceChanged = Signal()
    activityChanged = Signal()
    preparationWorkChanged = Signal()
    componentWorkChanged = Signal()
    handoffWorkChanged = Signal()
    operationActivityChanged = Signal()
    preparationTaskChanged = Signal()
    preparationPresetsChanged = Signal()
    dmlAdapterChoicesChanged = Signal()
    taskChanged = Signal()
    taskListChanged = Signal()
    taskSafetyChanged = Signal()
    taskArtifactChanged = Signal()
    taskPrimaryActionChanged = Signal()
    taskStyleProfileChanged = Signal()
    preparationStyleProfileChanged = Signal()
    preparationDiagnosticsChanged = Signal()
    preparedStyleActionChanged = Signal()
    toastRequested = Signal(str, str)
    toastActionRequested = Signal(str, str, str, str)
    closeReady = Signal()
    updateExitNeedsDecision = Signal()
    shellAppearanceChanged = Signal()
    shellStatusChanged = Signal()
    shellUpdateBannerChanged = Signal()
    jobFolderChanged = Signal()
    shellDiagnosticsChanged = Signal()
    shellFeedbackChanged = Signal()
    settingsTabChanged = Signal()
    tuningTabChanged = Signal()
    quickGuideRequested = Signal()
    updateReminderRequested = Signal()
    yearRecapRequested = Signal()
    yearRecapChanged = Signal()

    def __init__(self, appearance=None):
        super().__init__()
        if appearance is None:
            from vwa.app.vwa_config import load_appearance
            appearance = load_appearance()
        self._appearance = appearance
        self._settings_tab = 'general'
        self._tuning_tab = 0
        self._prepared_style_action = {}
        self.taskChanged.connect(self.taskStyleProfileChanged)
        self.preparationTaskChanged.connect(self.preparationStyleProfileChanged)
        self.preparationTaskChanged.connect(self.preparationDiagnosticsChanged)
        self._convert_return = 'processing'
        self.journal = journal_for()
        self.audio_focus = AudioFocusCoordinator(self)
        self.piano_tone = PianoTonePreview()
        config = load_config(False)
        self.state = WorkspaceController(component_source_preferences(config),
                                         default_source=config.get('download_source', 'auto'))
        self._runtime_user_selected = False
        self._precision_user_selected = False
        self._catalog_has_disk_usage = False
        self._bundle_state = {}
        self.selectionChanged.connect(self.componentSourceChanged)
        self._work = WorkerLane(self, 'vwa-preparation', journal=self.journal)
        self._audition_play = WorkerLane(self, 'vwa-separation-playback')
        self._init_audition()
        self._component_work = WorkerLane(self, 'vwa-component-work', journal=self.journal)
        self._update_work = WorkerLane(self, 'vwa-update-download', journal=self.journal)
        self._handoff_work = WorkerLane(self, 'vwa-handoffs', journal=self.journal)
        self._log_read = WorkerLane(self, 'vwa-preparation-log', journal=self.journal)
        self._tuning_work = WorkerLane(self, 'vwa-tuning', journal=self.journal, needs_scipy=True)
        self._mixdown_work = WorkerLane(self, 'vwa-mixdown', journal=self.journal)
        self._delivery_work = WorkerLane(self, 'vwa-delivery', journal=self.journal)
        self._catalog = WorkerLane(self, 'vwa-components', journal=self.journal)
        self._read = WorkerLane(self, 'vwa-task-library', journal=self.journal)
        self._details = WorkerLane(self, 'vwa-task-detail', journal=self.journal)
        self._task_work = WorkerLane(self, 'vwa-task-mutations', journal=self.journal)
        # Background flush of the page being left (delivery/tuning drafts). It is
        # intentionally not in ``_activities``: cleanup must never look like a
        # user-facing operation or drive taskbar progress/attention.
        self._navigation_work = WorkerLane(self, 'vwa-navigation-cleanup')
        self._navigation_work.changed.connect(self._navigation_flush_done)
        self._preset_read = WorkerLane(self, 'vwa-preparation-presets')
        self._dml_adapters_read = WorkerLane(self, 'vwa-dml-adapters')
        self._dml_adapter_choices = [{'label': tr('自动选择'), 'value': 'auto'}]
        self._dml_adapters_requested = False
        self._job_roots_work = WorkerLane(self, 'vwa-task-roots', journal=self.journal)
        self._startup_cleanup = WorkerLane(self, 'vwa-startup-cleanup')
        self._year_recap_lane = WorkerLane(self, 'vwa-year-recap')
        self._year_recap = {'loading': False, 'loaded': False}
        self._work.changed.connect(self.preparationWorkChanged)
        self._component_work.changed.connect(self.componentWorkChanged)
        self._handoff_work.changed.connect(self.handoffWorkChanged)
        self._catalog.changed.connect(self.componentWorkChanged)
        self._catalog.changed.connect(self.componentTaskPlanChanged)
        self.draftChanged.connect(self._component_draft_changed)
        self._read.changed.connect(self.taskChanged)
        self._details.changed.connect(self.taskChanged)
        self._task_work.changed.connect(self.taskChanged)
        self._task_work.changed.connect(self.preparationWorkChanged)
        self._task_work.changed.connect(self.handoffWorkChanged)
        self.taskChanged.connect(self._task_changed_safety)
        self.taskSafetyChanged.connect(self.taskArtifactChanged)
        self.taskSafetyChanged.connect(self.taskPrimaryActionChanged)
        self.handoffWorkChanged.connect(self.taskPrimaryActionChanged)
        self.preparationTaskChanged.connect(self.taskPrimaryActionChanged)
        self.preparationTaskChanged.connect(self.operationActivityChanged)
        from vwa.ui.quick_recovery import QuickRecoveryBridge
        self._recovery = QuickRecoveryBridge(self, None, None)
        self._recovery.toastRequested.connect(self.toastRequested)
        self.preparationTaskChanged.connect(self._schedule_task_safety)
        self.preparationTaskChanged.connect(self._refresh_support_activity)
        self._accelerator = ShellAccelerator()
        self.activityChanged.connect(self.shellStatusChanged)
        self.componentTaskPlanChanged.connect(self.shellStatusChanged)
        self.componentCardsChanged.connect(self._accelerator.invalidate)
        self.componentCardsChanged.connect(self.shellStatusChanged)
        saved_workflow = workflow.read_state()
        self._legacy_workflow = saved_workflow
        self._legacy_workflow_presets = dict(saved_workflow['presets'])
        self._preparation_presets = []
        self._preparation_preset_rows = {}
        self._preparation_preset_payloads = {}
        self._preparation_preset_failure = ''
        self._preparation_presets_requested = False
        self._preparation_presets_pending = False
        self._component_catalog_error = False
        draft = self.state.draft.with_options(saved_workflow['options'], saved_workflow['graph'])
        draft = preparation.restore_draft_settings(draft)
        self.state.set_draft(draft)
        self._component_draft = self._component_draft_key()
        self._saved_preparation_choices = preparation.draft_settings_changes(draft)
        # Monotonic request id for component inspection.  The Components page is
        # created asynchronously; it reads this on mount so an inspection request
        # that arrived before the QML item existed is not lost and still opens
        # the atomic view for the selected component.
        self._component_inspection_revision = 0
        self._preparation_writes = DeferredPreferenceWrites(
            self, lambda changes: save_ui_state(changes, effective_data_root(preparation.ROOT)), self._error)
        self._rows = RowsModel(self, (('componentId', 'id'), ('title', 'title'), ('summary', 'summary'),
                                     ('status', 'status'), ('statusText', 'status_text'),
                                     ('componentGroup', 'component_group')))
        self._component_checks = {}
        self._component_failures = {}
        self._component_category = 'all'
        self._component_rail = VwaListModel(lambda row: row['id'], self)
        self._rail_rows = {}
        self._rail_counts = {}
        self.componentCardsChanged.connect(self._update_component_rail)
        self.selectionChanged.connect(self.componentRailChanged)
        self._tasks = RowsModel(self, tuple((key, key) for key in ('jobId', 'title', 'statusText', 'summary', 'sourceText')))
        self._exit_when_idle = False
        self._pending_update_apply = False
        self._closed = False
        self._warm_cancel = Event()
        self._warm_thread = None
        self._notice = ''
        self._failure_detail = ''
        self._work_task_lock = None
        self._handoff_task_lock = None
        self._task_mutation_job = ''
        self._detail_job_id = ''
        self._next_detail = None
        self._rescan = False
        self._navigation_generation = 0
        self._settled_navigation_generation = 0
        self._pending_navigation = None
        self._task_state_filter = 'all'
        self._task_sort = 'recent'
        self._task_safety_timer = QTimer(self)
        self._task_safety_timer.setSingleShot(True)
        self._task_safety_timer.setInterval(140)
        self._task_safety_timer.timeout.connect(self._refresh_task_safety)
        self._route_refresh_timer = QTimer(self)
        self._route_refresh_timer.setSingleShot(True)
        self._route_refresh_timer.setInterval(75)
        self._route_refresh_timer.timeout.connect(self._refresh_visible_route)
        self._task_safety_cache = {'job': '', 'groups': (), 'blockers': [], 'signature': ()}
        self._dismissed_issue = ''
        self._activities = [
            self._work, self._tuning_work, self._mixdown_work, self._delivery_work,
            self._task_work, self._catalog, self._read, self._details,
            self._component_work, self._update_work, self._handoff_work, self._log_read,
        ]
        self._quiet_lanes = [self._catalog, self._read, self._details, self._log_read]
        self._operation_timer = QTimer(self)
        self._operation_timer.setInterval(1000)
        self._operation_timer.timeout.connect(self.operationActivityChanged)
        for lane in self._activities:
            lane.activityChanged.connect(self._refresh_activity)
        from vwa.ui.quick_song_workspace import QuickSongWorkspace
        self._songs = QuickSongWorkspace(self)
        self._songs.refreshRecent()

    def _observe_panel(self, *signals):
        for signal in signals:
            signal.connect(self._schedule_task_safety)
            signal.connect(self._refresh_support_activity)

    def observe_lane(self, lane):
        self._activities.append(lane)
        lane.activityChanged.connect(self._refresh_activity)

    def loaded_panel(self, name):
        return self.__dict__.get('_' + name)

    def reset_audio_output_sessions(self):
        """Release open WASAPI sessions so device/buffer/exclusive changes apply immediately."""
        chorus = self.loaded_panel('chorus')
        if chorus is not None and (getattr(chorus, '_session', None) is not None or getattr(chorus, '_intent', False)):
            stop = getattr(chorus, '_stop_session', None)
            if callable(stop):
                stop()
                if hasattr(chorus, 'changed'):
                    chorus.changed.emit()
        mixdown = self.loaded_panel('mixdown')
        if mixdown is not None and getattr(mixdown, '_player', None) is not None:
            release = getattr(mixdown, 'release_audio_output', None)
            if callable(release):
                release()

    @cached_property
    def _support(self):
        from vwa.preparation.download_sources import update_source_options
        from vwa.ui.quick_support import QuickSupport
        panel = QuickSupport(self, self._update_work, update_source_options())
        panel.settingsChanged.connect(self.shellAppearanceChanged)
        panel.settingsChanged.connect(self._accelerator.invalidate)
        panel.settingsChanged.connect(self.shellStatusChanged)
        panel.startupChanged.connect(self._offer_update_reminder)
        panel.startupChanged.connect(self.shellStatusChanged)
        panel.startupChanged.connect(self.shellUpdateBannerChanged)
        panel.workChanged.connect(self.shellUpdateBannerChanged)
        QTimer.singleShot(0, self.shellUpdateBannerChanged.emit)
        panel.settingsChanged.connect(self._sync_component_mirror)
        panel.diagnosticsChanged.connect(self.shellDiagnosticsChanged)
        panel.feedback.dialogChanged.connect(self.shellFeedbackChanged)
        panel.feedback.ticketsChanged.connect(self.shellFeedbackChanged)
        QTimer.singleShot(0, self.shellFeedbackChanged.emit)
        for lane in (panel.storage_lane, panel.preset_lane, panel.inspect_lane, panel.discovery, panel.audio_probe_lane):
            self.observe_lane(lane)
        self._quiet_lanes.extend((panel.inspect_lane, panel.discovery))
        return panel

    @Property('QVariantMap', notify=shellUpdateBannerChanged)
    def shellUpdateBanner(self):
        support = self.loaded_panel('support')
        if support is None: return {'render_fallback_active': True} if environment_value('VWA_RENDER_FALLBACK') == '1' else {}
        return {**support.startup, 'work_busy': support.workBusy, 'render_fallback_active': support.renderFallbackActive}

    def _sync_component_mirror(self):
        source = self._support.settings.get('download_source', 'auto')
        if source != self.state.default_source:
            self.state.default_source = source
            self.componentSourceChanged.emit()

    @Property(str, notify=componentSourceChanged)
    def sharedDownloadSourceLabel(self):
        from vwa.preparation.download_sources import update_source_options
        labels = {value: label for label, value in update_source_options()}
        return tr(labels.get(self.state.default_source, '自动选择'))

    @Property('QVariantMap', notify=selectionChanged)
    def componentHardware(self):
        row = next((row for row in self.state.rows if row['id'] == 'roformer_onnx'), {})
        return dict((row.get('health') or {}).get('recommendation') or {})

    @Property('QVariantList', notify=componentCardsChanged)
    def componentCards(self):
        rows = []
        for row in self.state.component_browser_rows:
            health = row.get('health', {})
            volume = health.get('volume', {})
            free, required = volume.get('free_bytes'), health.get('reserve_bytes')
            if row['id'] == 'chinese' and type(required) is int:
                required = max(0, required - row.get('installed_bytes', 0))
            key = self._component_check_key(row['id'], self.state.runtime, self.state.onnx_precision)
            rows.append({**{key: value for key, value in row.items() if key != 'search_files'},
                         'last_check': self._component_checks.get(key, {}),
                         'has_shared_failure': key in self._component_failures or row.get('status') == 'error',
                         'volume_path': volume.get('path', ''), 'free_space': free, 'reserve_space': required,
                         'low_space': type(free) is int and type(required) is int and free < required})
        return rows

    @Property('QVariantList', notify=componentCardsChanged)
    def componentBundles(self):
        from vwa.app.component_bundles import project_bundles
        return project_bundles(self.componentCards)

    @Property('QVariantMap', notify=componentCardsChanged)
    def coreStarterSetup(self):
        from vwa.app.component_bundles import needs_core_starter, project_starter_bundles
        rows = self.componentCards
        return {'needed': needs_core_starter(rows), 'bundles': project_starter_bundles(rows)}

    @Property(int, notify=componentInspectionRequested)
    def componentInspectionRevision(self):
        return self._component_inspection_revision

    @Property('QVariantMap', notify=componentWorkChanged)
    def activeBundleOperation(self):
        state = self._bundle_state or {}
        if not state.get('id'):
            return {'active': False, 'id': '', 'title': '', 'step': 0, 'total': 0}
        return {
            'active': True,
            'id': state['id'],
            'title': tr(state['title']),
            'step': int(state.get('step') or 0),
            'total': int(state.get('total') or 0),
        }

    @Property(QObject, constant=True)
    def componentRailModel(self):
        return self._component_rail

    @Property('QVariantMap', notify=componentRailChanged)
    def componentRail(self):
        current = self._rail_rows.get(self.state.selected_id) or next(iter(self._rail_rows.values()), {})
        return {'category': self._component_category, 'counts': self._rail_counts,
                'current': current, 'facts': [tr(line) for line in COMPONENT_FACTS.get(current.get('id'), ())]}


    @Property('QVariantMap', notify=selectionChanged)
    def componentInstalledBytes(self):
        totals = {'all': 0}
        for row in self.state.rows:
            category = row.get('category', '')
            size = row.get('disk_bytes', 0)
            totals[category] = totals.get(category, 0) + size
            totals['all'] += size
        return totals


    def _refresh_support_activity(self):
        panel = self.loaded_panel('support')
        if panel is not None:
            panel.refreshActivity()

    def begin_optional_startup(self):
        # The settings controller is unnecessary until an update check or genuine restore.
        if self._closed:
            return
        from vwa.app.cache_manager import CacheManager
        from vwa.app.vwa_config import load_preferences, tour_due
        from vwa.app.vwa_io import cleanup_stale_temp_files
        from vwa.state.workspace_settings import load_update_recovery

        data_root = effective_data_root(ROOT)

        def _startup_cleanup_work(stop, _send):
            cleanup_stale_temp_files((data_root, data_root / 'cache'), check=stop.is_set)
            if not stop.is_set():
                with suppress(OSError):
                    CacheManager(data_root).enforce_all()

        self._startup_cleanup.start('startup-cleanup', _startup_cleanup_work, lambda _v, _e: None)
        if tour_due(load_preferences(data_root)):
            self.quickGuideRequested.emit()
        if load_config(False).get('check_for_updates', True) or any(load_update_recovery(data_root).values()):
            self.support.begin_startup()
        if os.environ.get('VWA_TESTING') != '1':
            self._maybe_emit_new_year_greeting(data_root)

    def _maybe_emit_new_year_greeting(self, data_root=None):
        from vwa.state.year_recap import NEW_YEAR_GREETING_ACTION, consume_new_year_greeting
        if text := consume_new_year_greeting(effective_data_root(ROOT) if data_root is None else Path(data_root)):
            self.toastActionRequested.emit(tr(text), 'info', tr('查看 2026 小记'), NEW_YEAR_GREETING_ACTION)

    def _offer_update_reminder(self):
        support = self.loaded_panel('support')
        if not (support and support.startup.get('update_open') and support.startup.get('version')
                and not support.startup.get('pending_banner_visible')):
            return
        if self.state.route == 'updates' and self._settings_tab == 'about':
            support.state.update['update_open'] = False
            return
        self.updateReminderRequested.emit()

    @Slot()
    def showQuickGuide(self):
        self.quickGuideRequested.emit()

    @Slot()
    def showUserManual(self):
        self.userManualRequested.emit()

    def _read_manual_markdown(self, *, full=False):
        import re as _re
        order = ('docs/UserGuide.zh-CN.md', 'docs/QuickStart.zh-CN.md') if full else ('docs/QuickStart.zh-CN.md', 'docs/UserGuide.zh-CN.md')
        for rel in order:
            candidate = ROOT / rel
            if candidate.is_file():
                text = candidate.read_text(encoding='utf-8', errors='replace')
                text = _re.sub(r'<!--\s*section:[^>]*-->\s*', '', text)
                # Strip markdown image references whose local files are not present in minimal hotfix installs
                def _keep_or_drop_img(m):
                    img_rel = m.group(1).strip()
                    if (candidate.parent / img_rel).is_file():
                        return ''  # Keep in-app text compact & fast; full screenshots display on GitHub / online guide
                    return ''
                text = _re.sub(r'!\[[^\]]*\]\(([^)]+)\)\s*', _keep_or_drop_img, text)
                return text.strip()
        return tr('未找到本地使用指南文档，请点击下方按钮前往在线文档。')

    @Slot(bool, bool, result=str)
    def userManualHtml(self, dark=True, full=False):
        from PySide6.QtGui import QTextDocument
        import re as _re
        doc = QTextDocument()
        doc.setMarkdown(self._read_manual_markdown(full=bool(full)))
        link_color = '#a78bfa' if dark else '#4f46e5'
        html = doc.toHtml()
        html = _re.sub(
            r'(<a\b[^>]*>\s*<span style=")([^"]*)(")',
            lambda m: m.group(1) + _re.sub(r'color\s*:[^;]+;?', '', m.group(2)) + f' color:{link_color};' + m.group(3),
            html,
        )
        return html

    @Slot(bool)
    def finishQuickGuide(self, chosen):
        from vwa.app.vwa_config import finish_tour, load_preferences, tour_due
        try:
            data_root = effective_data_root(ROOT)
            if tour_due(load_preferences(data_root)):
                finish_tour(data_root, 'completed' if chosen else 'skipped')
        except (OSError, ValueError):
            self.pushToast(tr('无法保存引导状态，请检查设置目录。'), 'warning')

    @cached_property
    def _ux(self):
        from vwa.ui.quick_ux_hub import QuickUxHub
        return QuickUxHub(self)

    def _observe_recent(self, name, panel):
        self._ux.observe_panel(name, panel)

    @cached_property
    def _preparation_preset_library(self):
        from vwa.state.preset_store import PresetStore
        return PresetStore(effective_data_root(ROOT) / 'user-presets')

    @cached_property
    def _tuning(self):
        from vwa.ui.quick_tuning import QuickTuning
        panel = QuickTuning(self, self._tuning_work)
        self._observe_panel(panel.changed)
        panel.presetLibraryChanged.connect(self._refresh_mixdown_presets)
        panel.catalogChanged.connect(self.taskStyleProfileChanged)
        panel.catalogChanged.connect(self.preparationStyleProfileChanged)
        self._observe_recent('tuning', panel)
        return panel

    def _refresh_mixdown_presets(self):
        panel = self.loaded_panel('mixdown')
        if panel is not None:
            panel.refresh_presets()

    @cached_property
    def _mixdown(self):
        from vwa.ui.quick_mixdown import QuickMixdown
        panel = QuickMixdown(self, self._mixdown_work)
        self.observe_lane(panel.audio_release_lane)
        self._quiet_lanes.append(panel.audio_release_lane)
        self._observe_panel(panel.viewChanged, panel.tracksChanged)
        panel.viewChanged.connect(self._mix_transport_changed)
        self.observe_lane(panel.support_lane)
        self._recovery.attach_mixdown(panel)
        self._observe_recent('mixdown', panel)
        return panel

    @cached_property
    def _chorus(self):
        from vwa.ui.quick_chorus import QuickChorus
        panel = QuickChorus(self)
        panel.mixdownHandoffReady.connect(self._open_chorus_mixdown)
        self._observe_panel(panel.tracksChanged, panel.worker.changed)
        panel.changed.connect(self.shellStatusChanged)
        self.observe_lane(panel.worker)
        self._recovery.attach_chorus(panel)
        self._observe_recent('chorus', panel)
        return panel

    @cached_property
    def _converter(self):
        from vwa.ui.quick_convert import QuickConvert
        panel = QuickConvert(self)
        panel.tuningHandoffRequested.connect(self._open_converted_in_tuning)
        panel.chorusScoreHandoffRequested.connect(self._open_converted_in_chorus)
        self._observe_panel(panel.worker.changed)
        self.observe_lane(panel.worker)
        self._observe_recent('converter', panel)
        return panel

    @cached_property
    def _history(self):
        from vwa.ui.quick_history import QuickHistory
        return QuickHistory(self)

    @cached_property
    def _delivery(self):
        from vwa.ui.quick_delivery import QuickDelivery
        panel = QuickDelivery(self, self._delivery_work)
        self._observe_panel(panel.changed)
        return panel

    @cached_property
    def _sources(self):
        from vwa.ui.quick_preparation_sources import QuickPreparationSources
        return QuickPreparationSources(self, self._work)

    @Property(bool)
    def mixPreviewLoading(self):
        panel = self.loaded_panel('mixdown')
        return bool(panel is not None and panel.view.get('loading'))

    @Property(bool)
    def chorusHasUnsavedChanges(self):
        panel = self.loaded_panel('chorus')
        return bool(panel is not None and panel.dirty)

    @Property(bool, notify=operationActivityChanged)
    def hasActiveOperations(self):
        # Quiet catalog reads and the automatic startup check may finish while
        # closing. Only operations initiated by the user need the exit choice.
        return any(lane.kind for lane in self._activities if lane not in self._quiet_lanes)

    def _finalize_support_update(self, support):
        return support._finalize_pending_update_apply()

    def _refresh_activity(self):
        # Quiet reads (task scan/detail, catalog, log, discovery) must not keep the
        # 1s taskbar pulse alive; still emit so UI bindings always see the change.
        busy = any(lane.kind for lane in self._activities if lane not in self._quiet_lanes)
        if busy and not self._operation_timer.isActive():
            self._operation_timer.start()
        elif not busy:
            self._operation_timer.stop()
        self.operationActivityChanged.emit()
        if not self.hasActiveOperations and self._exit_when_idle and not self._closed:
            if self._pending_update_apply and (support := self.loaded_panel('support')) is not None:
                if not self._finalize_support_update(support):
                    self._exit_when_idle = False
            else:
                self.closeReady.emit()

    def report_problem(self, kind, error, *, route='', code='', raw='', exit_code=None, phase='', stderr_tail=None):
        self.journal.problem(
            kind, error, route=route, code=code, raw=raw,
            exit_code=exit_code, phase=phase, stderr_tail=stderr_tail,
        )
        self.operationActivityChanged.emit()

    @Slot(str)
    def pauseActiveOperation(self, identifier):
        for lane in self._activities:
            row = lane.activity
            if row.get('id') != identifier:
                continue
            if row.get('kind') == 'preparation' and row.get('canPause') and not row.get('pausing') and not row.get('cancelling'):
                self.pausePreparation()
            return

    @Slot(str)
    def cancelActiveOperation(self, identifier):
        for lane in self._activities:
            row = lane.activity
            if row.get('id') != identifier:
                continue
            kind = row['kind']
            if not _can_cancel(kind) or row['cancelling']:
                return
            handler = next(
                (fn for keys, is_prefix, fn in _CANCEL_HANDLERS
                 if (kind.startswith(keys) if is_prefix else kind in keys)),
                lambda _b, active_lane: active_lane.cancel(),
            )
            handler(self, lane)
            return

    @Property('QVariantList', notify=operationActivityChanged)
    def activeOperations(self):
        return self._operation_rows()

    @Property('QVariantList', notify=operationActivityChanged)
    def taskbarOperations(self):
        """User-facing operations only: quiet background lanes are excluded."""
        return self._operation_rows(user_facing_only=True)

    def _operation_rows(self, *, user_facing_only=False):
        from vwa.state.task_store import format_size
        active = []
        for lane in self._activities:
            user_facing = lane not in self._quiet_lanes
            if user_facing_only and not user_facing:
                continue
            row = lane.activity
            if not row:
                continue
            detail = row['detail']
            kind = row['kind']
            row['label'] = tr(_ACTIVITY_LABELS.get(kind, row['label']))
            row['detail'] = tr(detail) if detail else row['label']
            if kind == 'component':
                verb = tr('校验模型') if row.get('action') == 'verify' else tr('模型下载')
                name = next((item.get('title', '') for item in self.state.rows
                             if item.get('id') == row.get('component')), '')
                row['label'] = f'{verb} · {tr(name)}' if name else verb
            elif kind == 'preparation':
                task = self.state.preparation_task
                current = task.get('current') or row.get('phase')
                stages = task.get('stages') or []
                match = next(((index, step) for index, step in enumerate(stages, 1)
                              if step['key'] == current), None)
                if match:
                    index, step = match
                    row['stepCount'] = f'{index}/{len(stages)}'
                    row['stepTitle'] = tr(_PREPARATION_STEP_LABELS.get(current, step.get('label', '')))
            row['canCancel'] = _can_cancel(kind)
            row['canPause'] = bool(row.get('canPause') and kind == 'preparation')
            row['timing'] = tr('已用时 {0}', clock_text(row['elapsed']))
            if row['cancelling']:
                row['detail'] = tr('正在取消，等待安全收尾…')
            elif row.get('pausing'):
                row['detail'] = tr('正在等待安全断点并暂停…')
            elif row['quiet'] >= 15 and row['phase'] == 'waiting':
                row['timing'] = tr('正在等外部编辑器导出 · 已等待 {0}', clock_text(row['elapsed']))
            elif row['quiet'] >= 15:
                row['timing'] = tr('等待下一次进度 · 已等待 {0}', clock_text(row['elapsed']))
            row['userFacing'] = user_facing
            if row.get('total'):
                row['fraction'] = row['done'] / row['total']
                unit = row['unit']
                row['count'] = (f'{format_size(row["done"])} / {format_size(row["total"])}' if unit == 'bytes'
                                else f'{row["done"]:g} / {row["total"]:g}' if unit == 'items'
                                else f'{row["fraction"]:.0%}')
            else:
                row['count'] = ''
            if 0 < row.get('fraction', 0) < 1 and row['stageElapsed'] > 3 and not row['cancelling']:
                estimate = row['stageElapsed'] * (1.0 / row['fraction'] - 1.0)
                row['remaining'] = tr('本步预计还需 {0}' if kind == 'preparation' else '预计还需 {0}',
                                      clock_text(estimate))
            active.append(row)
        return active

    @Property('QVariantMap', notify=operationActivityChanged)
    def latestOperationIssue(self):
        issue = self.journal.latest_failure(self._dismissed_issue)
        if not issue:
            return {}
        label, _ = describe(issue.get('kind', ''))
        title, hint = error_text(issue.get('code'))
        details = self._failure_detail if issue.get('kind') == 'workspace' else ''
        return {**issue, 'title': f'{tr(label)} · {tr(title)}', 'hint': tr(hint), 'details': details}

    @Slot(str)
    def dismissOperationIssue(self, identifier):
        if identifier:
            self._dismissed_issue = identifier
        self._notice = ''
        self.operationActivityChanged.emit()
        self.activityChanged.emit()

    def _error(self, error):
        self._failure_detail = str(error)[:1600] or error.__class__.__name__
        self._notice = '操作未完成，请查看本机诊断。'
        if not any(lane.completing_failure for lane in self._activities):
            self.report_problem('workspace', error, route=self.state.route)
        self.activityChanged.emit()

    def _task_reference_groups(self, *, hard_only=True):
        mixdown, tuning, delivery, chorus = (
            self.loaded_panel(name) for name in ('mixdown', 'tuning', 'delivery', 'chorus'))
        tracks = mixdown.tracks if mixdown is not None else []
        preparation = self.state.preparation_task if self.preparationBusy else {}
        operations = []
        operations.extend(lock for lock in (self._work_task_lock, self._handoff_task_lock) if lock)
        if not hard_only and self._detail_job_id:
            operations.append({'label': '任务文件 · 正在核验', 'paths': (self._detail_job_id,)})
        if self._task_mutation_job:
            operations.append({'label': '任务记录操作 · 进行中', 'paths': (self._task_mutation_job,)})
        tuning_kind = tuning.worker.kind if tuning is not None else ''
        tuning_job = str(getattr(tuning, '_selected_tuning_task', '') or '')
        if tuning_job and tuning_kind in ('task-picker-detail', 'task-picker-load'):
            operations.append({'label': '调音 · 正在核验所选任务', 'paths': (tuning_job,)})
        if delivery is not None:
            view = delivery.view
            delivery_active = bool(view.get('busy') or getattr(delivery, 'pending', None))
            if not hard_only or delivery_active:
                operations.append({
                    'label': ('交付 · 正在处理' if view.get('busy')
                              else '交付 · 有未保存修改' if delivery_active
                              else '交付 · 已打开的文件'),
                    'paths': tuple(view.get(key) for key in (
                        'job', 'mix_audio_path', 'video_path', 'cover_path', 'last_mp4_path', 'last_pack_dir')),
                })
        chorus_paths = ()
        if chorus is not None:
            chorus_view = chorus.view if isinstance(getattr(chorus, 'view', None), dict) else {}
            chorus_active = bool(
                getattr(chorus, 'dirty', False)
                or getattr(chorus.worker, 'kind', '')
                or getattr(chorus, '_intent', False)
                or chorus_view.get('playing')
            )
            if not hard_only or chorus_active:
                chorus_paths = chorus.source_paths
        return _task_reference_groups(
            mixdown=mixdown, mixdown_tracks=tracks, tuning=tuning, preparation=preparation,
            operations=operations, chorus_paths=chorus_paths, hard_only=hard_only,
        )

    def _release_idle_references(self, jobs):
        """Release idle panel references to jobs being permanently deleted so Windows file handles close cleanly."""
        from vwa.state.task_actions_service import release_idle_references
        release_idle_references(self.loaded_panel, self.songs, jobs)

    def _task_blockers(self, job, *, canonical=False):
        try:
            return quick_results.task_reference_blockers(
                job, self._task_reference_groups(hard_only=True), canonical=canonical)
        except Exception as exc:
            return quick_results.task_projection_failure(job, exc)

    @staticmethod
    def _task_safety_signature(job, groups, blockers):
        return (str(job or ''), tuple((row.get('label', ''), tuple(row.get('paths', ())))
                                     for row in groups), tuple((row.get('label', ''),
                                                               tuple(row.get('paths', ()))) for row in blockers))

    def _invalidate_task_safety(self, *, emit=True):
        self._task_safety_cache.update(job='', groups=(), blockers=[], signature=None)
        if emit and self.state.route == 'results':
            self.taskSafetyChanged.emit()

    def _task_changed_safety(self):
        self._invalidate_task_safety()

    def _task_blockers_cached(self, job):
        cache = self._task_safety_cache
        if cache.get('job') == job and cache.get('signature') is not None:
            return [dict(row) for row in cache.get('blockers', ())]
        groups = self._task_reference_groups()
        blockers = quick_results.task_reference_blockers(job, groups)
        cache.update(job=job, groups=groups, blockers=blockers,
                     signature=self._task_safety_signature(job, groups, blockers))
        return [dict(row) for row in blockers]

    def _schedule_task_safety(self, *_args):
        if self._closed or self.state.route != 'results':
            return
        if not self._task_safety_timer.isActive():
            self._task_safety_timer.start()

    def _refresh_task_safety(self):
        if self._closed or self.state.route != 'results':
            return
        job = self.state.selected_task_id
        groups = self._task_reference_groups()
        blockers = quick_results.task_reference_blockers(job, groups)
        signature = self._task_safety_signature(job, groups, blockers)
        cache = self._task_safety_cache
        if cache.get('signature') == signature and cache.get('job') == job:
            return
        cache.update(job=job, groups=groups, blockers=blockers, signature=signature)
        self.taskSafetyChanged.emit()

    def _set_work_task_lock(self, label, *paths):
        values = tuple(str(path) for path in paths if path)
        self._work_task_lock = {'label': label, 'paths': values} if values else None
        self._invalidate_task_safety()

    def _job_is_mutating(self, job):
        target = Path(job).resolve()
        preparing = self.state.preparation_task.get('job') if self.preparationBusy else None
        return any(active and Path(active).resolve() == target for active in (preparing, self._task_mutation_job))

    def _set_handoff_task_lock(self, label, *paths):
        self._handoff_task_lock = {'label': label, 'paths': paths}
        self.handoffWorkChanged.emit()
        self._invalidate_task_safety()

    def _clear_handoff_task_lock(self):
        if self._handoff_task_lock is not None:
            self._handoff_task_lock = None
            self.handoffWorkChanged.emit()
            self._invalidate_task_safety()

    def _clear_work_task_lock(self):
        if self._work_task_lock is not None:
            self._work_task_lock = None
            self._invalidate_task_safety()

    def _mutation_job(self, expected_job, capability, action):
        job = self.state.selected_task_id
        detail = self.state.task_detail
        if self._closed or not job or expected_job != job or detail.get('jobId') != job:
            self._error(ValueError('任务已变化，请重新选择后确认。'))
            return None
        blockers = self._task_blockers(job, canonical=True)
        if blockers:
            self._error(ValueError(quick_results.task_mutation_error(action, blockers)))
            self._invalidate_task_safety()
            return None
        if self._detail_job_id == job:
            self._error(ValueError('任务文件正在核验，请等待完成后再修改。'))
            return None
        if self._task_work.kind:
            self._error(ValueError('另一项任务记录操作仍在进行，请等待完成。'))
            return None
        if not detail.get(capability):
            self._error(ValueError('当前任务状态不允许' + action + '。'))
            return None
        return job

    def _start_task_mutation(self, kind, job, message, work, finish):
        self._task_mutation_job = job
        self._notice = message
        self.activityChanged.emit()
        self._invalidate_task_safety()

        def complete(value, error):
            self._task_mutation_job = ''
            if self._notice == message:
                self._notice = ''
                self.activityChanged.emit()
            self._invalidate_task_safety()
            finish(value, error)

        if not self._task_work.start(kind, work, complete):
            self._task_mutation_job = ''
            if self._notice == message:
                self._notice = ''
            self._invalidate_task_safety()
            self._error(ValueError('任务记录操作未能启动，请稍后重试。'))
            return False
        return True

    @Property(QObject, constant=True)
    def support(self): return self._support
    @Property(QObject, constant=True)
    def tuning(self): return self._tuning
    @Property(QObject, constant=True)
    def preparationSources(self): return self._sources
    @Property(QObject, constant=True)
    def mixdown(self): return self._mixdown
    @Property(QObject, constant=True)
    def chorus(self): return self._chorus
    @Property(QObject, constant=True)
    def history(self): return self._history
    @Property(QObject, constant=True)
    def delivery(self): return self._delivery

    @Property(QObject, constant=True)
    def converter(self): return self._converter

    @Property(QObject, constant=True)
    def recovery(self): return self._recovery

    @Property(QObject, constant=True)
    def ux(self): return self._ux

    @Slot(str)
    def triggerToastAction(self, action_id):
        from vwa.state.year_recap import NEW_YEAR_GREETING_ACTION
        if action_id == NEW_YEAR_GREETING_ACTION:
            self.openYearRecap()
            return
        tuning = self.loaded_panel('tuning')
        if tuning and action_id and action_id == getattr(tuning, '_undo_action', None):
            tuning.undo()

    @Property(bool, constant=True)
    def yearRecapBannerVisible(self):
        from vwa.state.year_recap import is_recap_banner_window
        return is_recap_banner_window()

    @Property('QVariantMap', notify=yearRecapChanged)
    def yearRecap(self): return dict(self._year_recap)

    @Slot()
    def openYearRecap(self):
        self.yearRecapRequested.emit()
        if self._closed or self._year_recap_lane.kind:
            return
        self._year_recap = {**self._year_recap, 'loading': True}
        self.yearRecapChanged.emit()
        from vwa.state.year_recap import build_year_recap
        def finish(result, error):
            if not self._closed:
                self._year_recap = ({**result, 'loading': False, 'loaded': True}
                                    if error is None and isinstance(result, dict)
                                    else {**self._year_recap, 'loading': False})
                self.yearRecapChanged.emit()
        self._year_recap_lane.start('year-recap', lambda stop, _send: build_year_recap(check=stop.is_set), finish)

    @Slot(result=bool)
    def copyYearRecapShare(self):
        text = str(self._year_recap.get('share_text') or '').strip()
        from PySide6.QtGui import QGuiApplication
        if text and (clipboard := QGuiApplication.clipboard()) is not None:
            clipboard.setText(text)
            self.pushToast('已复制 2026 创作小记，快去分享吧～', 'success')
            return True
        return False

    @Slot(str)
    @Slot(str, str)
    def pushToast(self, message, kind='info'):
        text = str(message or '').strip()
        if text:
            self.toastRequested.emit(tr(text), str(kind or 'info'))

    @Property(str, notify=operationActivityChanged)
    def operationKind(self):
        return next((lane.kind for lane in (self._task_work, self._work, self._component_work,
                                            self._handoff_work, self._update_work) if lane.kind), '')

    @Property(str, notify=settingsTabChanged)
    def settingsTab(self):
        return self._settings_tab

    @Slot(str)
    def openSettingsTab(self, tab):
        if tab not in ('general', 'hardware', 'storage', 'agent', 'presets', 'about'):
            return
        if tab != self._settings_tab:
            self._settings_tab = tab
            self.settingsTabChanged.emit()
        self.navigate('updates')

    @Property(QObject, constant=True)
    def songs(self): return self._songs

    @Slot(str, result=bool)
    def isStageTool(self, route):
        return route == 'components'

    @Slot(str, str)
    def openStageTool(self, tool, page):
        if self.isStageTool(tool):
            self.navigate(tool)
            self.state.return_route = page

    @Property('QVariantMap', notify=shellAppearanceChanged)
    def shellAppearance(self):
        support = self.loaded_panel('support')
        return support.settings if support is not None else self._appearance

    @Property(bool, notify=shellDiagnosticsChanged)
    def shellDiagnosticsOpen(self):
        support = self.loaded_panel('support')
        return bool(support and support.diagnostics.get('open'))

    @Property(bool, notify=shellFeedbackChanged)
    def shellFeedbackOpen(self):
        support = self.loaded_panel('support')
        return bool(support and support.feedback.dialogOpen)

    @Property(int, notify=shellFeedbackChanged)
    def shellFeedbackUnread(self):
        support = self.loaded_panel('support')
        return int(support.feedback.unreadCount) if support is not None else 0

    @Slot()
    def warmPanelModules(self):
        if not self._closed and self._warm_thread is None:
            self._warm_thread = Thread(target=_warm_panel_modules, args=(self._warm_cancel,),
                                       name='vwa-panel-warmup', daemon=True)
            self._warm_thread.start()

    def _mix_transport_changed(self):
        view = self._mixdown.view
        transport = bool(view.get('playing')), bool(view.get('loading'))
        if transport != getattr(self, '_last_mix_transport', (False, False)):
            self._last_mix_transport = transport
            self.shellStatusChanged.emit()

    def _shell_accelerator(self):
        return self._accelerator.get(self.state, self.loaded_panel('support'))

    @Property('QVariantMap', notify=shellStatusChanged)
    def shellStatus(self):
        mixdown = self.loaded_panel('mixdown')
        chorus = self.loaded_panel('chorus')
        support = self.loaded_panel('support')
        mix = mixdown.view if mixdown is not None else {}
        chorus_view = chorus.view if chorus is not None else {}
        startup = support.state if support is not None else None
        pending_reviews = len(chorus_view.get('issues') or ())
        accel = self._shell_accelerator()
        return {
            'catalogLoaded': self.state.rows_runtime is not None,
            'catalogError': self._component_catalog_error,
            'missingRequired': bool(self.state.rows and self.state.component_plan['missingIds']),
            'optionalMissing': any(row.get('status') in ('missing', 'not_installed')
                                   for row in self.state.rows if isinstance(row, dict)),
            'accelerator': accel['label'],
            'acceleratorBadge': accel['badge'],
            'acceleratorGpu': bool(accel['gpu_active']),
            'acceleratorGpuName': accel['gpu_name'],
            'mixPlaying': bool(mix.get('playing')),
            'mixLoading': bool(mix.get('loading')),
            'chorusDirty': bool(chorus is not None and chorus.dirty),
            'chorusPlaying': bool(chorus_view.get('playing')),
            'chorusReviews': pending_reviews,
            'updateReadyInSession': bool(startup and startup.silent_download_state == 'ready'
                                         and startup.update_plan is not None and not startup.recovered_pending),
            'silentDownloading': bool(startup and startup.silent_download_state == 'downloading'),
        }

    @Slot()
    def pauseBackgroundMix(self):
        panel = self.loaded_panel('mixdown')
        if panel is not None and panel.view.get('playing'):
            panel.togglePlay()

    @Slot()
    def cancelBackgroundMixPreview(self):
        panel = self.loaded_panel('mixdown')
        if panel is not None and panel.view.get('loading'):
            panel.cancel_background_preview()

    @Slot()
    def pauseBackgroundChorus(self):
        panel = self.loaded_panel('chorus')
        if panel is not None and panel.view.get('playing'):
            panel.togglePlay()

    @Slot(result='QVariantMap')
    def backgroundPlaybackState(self):
        """Return lightweight on-demand playback telemetry for the floating mini transport."""
        song_title = str((self._songs.current or {}).get('title') or '').strip()
        mix = self.loaded_panel('mixdown')
        if mix is not None and mix.view.get('playing'):
            pos_ms = max(0, int(mix.position or 0))
            dur_ms = max(0, int(mix.view.get('duration') or 0))
            return {
                'active': True,
                'kind': 'mixdown',
                'title': song_title,
                'positionSec': pos_ms / 1000.0,
                'durationSec': dur_ms / 1000.0,
                'fraction': min(1.0, max(0.0, pos_ms / dur_ms)) if dur_ms > 0 else 0.0,
            }
        chorus = self.loaded_panel('chorus')
        if chorus is not None and chorus.view.get('playing'):
            pos_s = max(0.0, float(chorus.position or 0.0))
            proj = getattr(chorus, 'project', None)
            dur_s = max(0.0, float(getattr(proj, 'end', 0.0) or 0.0))
            return {
                'active': True,
                'kind': 'chorus',
                'title': song_title,
                'positionSec': pos_s,
                'durationSec': dur_s,
                'fraction': min(1.0, max(0.0, pos_s / dur_s)) if dur_s > 0 else 0.0,
            }
        return {'active': False, 'kind': '', 'title': song_title, 'positionSec': 0.0, 'durationSec': 0.0, 'fraction': 0.0}

    @Slot(float)
    def seekBackgroundPlayback(self, fraction):
        """Seek active background playback (mixdown or chorus) to a normalized [0, 1] fraction."""
        frac = min(1.0, max(0.0, float(fraction)))
        mix = self.loaded_panel('mixdown')
        if mix is not None and mix.view.get('playing'):
            dur_ms = max(0, int(mix.view.get('duration') or 0))
            if dur_ms > 0 and hasattr(mix, 'seek'):
                mix.seek(int(round(frac * dur_ms)))
            return
        chorus = self.loaded_panel('chorus')
        if chorus is not None and chorus.view.get('playing'):
            proj = getattr(chorus, 'project', None)
            dur_s = max(0.0, float(getattr(proj, 'end', 0.0) or 0.0))
            if dur_s > 0 and hasattr(chorus, 'seek'):
                chorus.seek(frac * dur_s)

    def restore_song_preparation(self, project, *, base_draft=None):
        from vwa.preparation.preparation_commands import PreparationDraft
        saved = self._legacy_workflow
        draft = base_draft
        if draft is None:
            draft = preparation.restore_draft_settings(PreparationDraft().with_options(saved['options'], saved['graph']))
        source = project.get('source', {})
        media = source.get('media_path', '')
        origin = source.get('origin_ref', '')
        if source.get('kind') in ('bilibili', 'bv') and origin:
            draft = draft.edit('input_mode', 'bilibili').edit('source', origin)
        elif media and Path(media).is_file():
            from dataclasses import replace
            draft = replace(draft, music_path=media)
        if self.state.set_draft(draft):
            self.draftChanged.emit()

    def focus_song_task(self, job):
        if self.state.focus_task(job):
            self.taskChanged.emit()
            self._request_detail(job)

    def restore_shell(self, route, *, defer_song_apply=False):
        if route == 'tuning_workshop':
            self.setTuningTab(1)
            route = 'tuning'
        if route != self.route:
            self.state.navigate(route)
        if not defer_song_apply:
            self.apply_restored_song()

    def apply_restored_song(self):
        if not self._closed:
            self.songs.apply_to_page(self.route, preparation_draft=self.state.draft)

    def save_window_state(self, changes):
        self._preparation_writes.schedule(changes)

    @Property(str, notify=navigationChanged)
    def route(self):
        return self.state.route

    @Property(int, notify=navigationChanged)
    def navigationGeneration(self):
        """Monotonic id of the last accepted route; stale async work must match it."""
        return self._navigation_generation

    @Property('QVariantList', constant=True)
    def routes(self):
        icons = {
            'processing': 'nav_processing',
            'tuning': 'nav_tuning',
            'chorus': 'nav_chorus',
            'audio_mixdown': 'nav_mixdown',
            'video_mixdown': 'nav_video',
            'publishing': 'nav_publishing',
            'project_convert': 'nav_convert',
            'components': 'nav_components',
            'results': 'nav_results',
            'updates': 'nav_settings',
        }
        return [{'pageId': spec.page_id, 'title': tr('设置与支持' if spec.page_id == 'updates' else spec.title),
                 'short': tr({'processing': '准备', 'tuning': '校对', 'chorus': '修音',
                              'audio_mixdown': '混音',
                              'video_mixdown': 'PV', 'publishing': '投稿', 'project_convert': '互转',
                              'components': '组件', 'results': '任务', 'updates': '设置'}[spec.page_id]),
                 'icon': icons.get(spec.page_id, '')}
                for spec in self.state.routes]

    @Property('QVariantMap', notify=draftChanged)
    def preparation(self):
        return self.state.draft_view

    @Property('QVariantList', constant=True)
    def preparationLanguages(self):
        return [{'label': tr(profile.label), 'value': code} for code, profile in PROFILES.items()]
    @Property('QVariantList', notify=dmlAdapterChoicesChanged)
    def dmlAdapterChoices(self):
        if not self._dml_adapters_requested and not self._closed:
            self._dml_adapters_requested = True
            self._refresh_dml_adapter_choices()
        return [dict(row) for row in self._dml_adapter_choices]

    def _refresh_dml_adapter_choices(self):
        from vwa.state import task_actions_service as _task_actions
        if self._closed or self._dml_adapters_read.kind:
            return

        def work(_stop, _send):
            return _task_actions.dml_adapter_choices()

        def finish(rows, error):
            if not self._closed and error is None and isinstance(rows, list) and rows:
                self._dml_adapter_choices = rows
                self.dmlAdapterChoicesChanged.emit()

        self._dml_adapters_read.start('dml-adapters', work, finish)

    @Property('QVariantList', notify=preparationPresetsChanged)
    def preparationPresets(self):
        if not self._preparation_presets_requested:
            self._preparation_presets_requested = True
            QTimer.singleShot(160, self._refresh_preparation_presets)
        return [dict(row) for row in self._preparation_presets]


    @Property('QVariantMap', notify=preparationTaskChanged)
    def preparationTask(self):
        task = self.state.preparation_task
        return {**task, 'stages': [{**step, 'label': tr(_PREPARATION_STEP_LABELS.get(step['key'], step['label']))}
                                   for step in task.get('stages', [])]}

    @Property('QVariantMap', notify=preparationStyleProfileChanged)
    def preparationStyleProfile(self):
        task = self.state.preparation_task
        profile = task.get('styleProfile', {})
        if task.get('state') != 'done' or profile.get('jobId') != task.get('job'):
            return {'available': False}
        tuning = self.loaded_panel('tuning')
        return {**profile, 'saved': bool(tuning and tuning.has_prepared_style(profile.get('recipeId')))}

    @Property('QVariantMap', notify=preparationDiagnosticsChanged)
    def preparationDiagnostics(self):
        task = self.state.preparation_task
        if task.get('state') != 'done' or not task.get('job'):
            return {}
        diag = task.get('diagnostics', {})
        if diag.get('jobId') == task.get('job'):
            return diag
        return {}

    @Property(bool, notify=preparationWorkChanged)
    def preparationBusy(self):
        return self._work.kind == 'preparation'

    @Property(bool, notify=preparationWorkChanged)
    def workBusy(self):
        return bool(self._work.kind or self._task_work.kind)

    @Property(bool, notify=componentWorkChanged)
    def componentBusy(self):
        return bool(self._component_work.kind)

    @Property(bool, notify=handoffWorkChanged)
    def handoffBusy(self):
        return bool(self._handoff_work.kind or self._handoff_task_lock)

    @Property(bool, notify=taskChanged)
    def taskMutationBusy(self):
        return bool(self._task_work.kind)

    @Property(QObject, constant=True)
    def componentModel(self):
        return self._rows

    @Property('QVariantMap', notify=selectionChanged)
    def selected(self):
        row = dict(self.state.selected)
        if row:
            key = self._component_check_key(row['id'], self.state.runtime, self.state.onnx_precision)
            row['last_check'] = self._component_checks.get(key, {})
        return row

    @staticmethod
    def _component_check_key(component_id, runtime, precision=''):
        return component_id, (runtime if component_id == 'roformer' else precision if component_id == 'roformer_onnx' else '')

    @Property('QVariantMap', notify=componentTaskPlanChanged)
    def componentTaskPlan(self):
        data = self.state.draft
        draft = data.fields
        plan = self.state.component_plan
        required = plan.get('allRequired') or plan['components']
        separator = next((key for key in required if key in ('duality_kara2', 'roformer_onnx', 'roformer', 'builtin', 'uvr_inst')), '')
        if not separator:
            lines = [tr('使用导入的分轨')]
        elif separator == 'duality_kara2':
            dev = {'cpu': 'CPU', 'webgpu': 'WebGPU', 'auto': tr('自动选择运行库')}.get(data.roformer_device, 'WebGPU')
            prefix = tr('双段精修和声') if 'roformer_onnx' in required else 'Mel-Band RoFormer'
            lines = [f'{prefix} · {dev}']
        elif separator == 'roformer_onnx':
            lines = ['BS-RoFormer ONNX · ' + {'cpu': 'CPU', 'webgpu': 'WebGPU', 'auto': tr('自动选择运行库')}.get(data.roformer_device, 'WebGPU')]
        elif separator == 'roformer':
            lines = ['BS-RoFormer · ' + {'cpu': 'CPU', 'cuda': 'CUDA', 'auto': tr('自动选择运行库')}.get(data.roformer_device, 'CUDA')]
        else:
            lines = [tr('内置分离')]
        if draft['target'] != 'separation':
            lines.append('Vocal2Midi 2.0')
            if draft['recognize_lyrics']:
                lines.append(tr(PROFILES[draft['language']].recognition_label))
                lines.append('TiFA')
        rows = {row['id']: row for row in self.state.rows}
        missing = list(plan['missingIds'])
        return {**plan, 'missingIds': missing, 'summary': ' · '.join(lines), 'missingComponents': [
            {
                'id': key,
                'title': tr(rows[key]['title']) if key in rows else key,
                'canInstall': bool(rows[key].get('can_install')) if key in rows else False,
                'downloadBytes': int(rows[key].get('download_bytes') or 0) if key in rows else 0,
            }
            for key in missing
        ]}

    @Property(str, notify=selectionChanged)
    def selectedId(self):
        return self.state.selected_id

    @Property(str, notify=queryChanged)
    def query(self):
        return self.state.query

    @Property('QVariantList', notify=componentSourceChanged)
    def downloadSources(self):
        return [{'label': tr(label), 'value': value} for label, value in self.state.source_options]

    @Property(str, notify=componentSourceChanged)
    def downloadSource(self):
        return self.state.source

    @Property(str, notify=optionsChanged)
    def runtime(self): return self.state.runtime
    @Property(str, notify=optionsChanged)
    def onnxPrecision(self): return self.state.onnx_precision

    @Property(bool, notify=componentWorkChanged)
    def busy(self):
        return self.state.active is not None

    @Property(bool, notify=componentWorkChanged)
    def loading(self):
        return bool(self._catalog.kind)

    @Property('QVariantMap', notify=componentWorkChanged)
    def operation(self):
        return dict(self.state.operation)

    @Property(str, notify=activityChanged)
    def notice(self):
        return tr(self._notice)

    @Property(QObject, constant=True)
    def taskModel(self):
        return self._tasks

    @Property(str, notify=taskChanged)
    def selectedTaskId(self):
        return self.state.selected_task_id

    @Property(str, notify=taskListChanged)
    def taskQuery(self):
        return self.state.task_query

    @Property(str, notify=taskListChanged)
    def taskStateFilter(self):
        return self._task_state_filter

    @Property(str, notify=taskListChanged)
    def taskSort(self):
        return self._task_sort

    @Property('QVariantMap', notify=taskSafetyChanged)
    def taskDetail(self):
        detail = dict(self.state.task_detail)
        job = detail.get('jobId') or self.state.selected_task_id
        return quick_results.protect_task_detail(detail, self._task_blockers_cached(job))

    @Property('QVariantMap', notify=taskStyleProfileChanged)
    def taskStyleProfile(self):
        detail = self.state.task_detail
        if detail.get('jobId') != self.state.selected_task_id:
            return {'available': False}
        profile = detail.get('styleProfile', {'available': False})
        tuning = self.loaded_panel('tuning')
        return {**profile, 'saved': bool(tuning and tuning.has_prepared_style(profile.get('recipeId')))}

    @Property('QVariantMap', notify=preparedStyleActionChanged)
    def preparedStyleAction(self):
        return self._prepared_style_action


    @Property('QVariantMap', notify=taskPrimaryActionChanged)
    def taskPrimaryAction(self):
        job = self.state.selected_task_id
        running_here = bool(job and self.preparationBusy and self.state.preparation_task.get('job') == job)
        return quick_results.task_primary_action(self.state.task_detail, running_here=running_here,
                                                 work_busy=self.handoffBusy or self.taskLoading or running_here)

    @Property(bool, notify=taskChanged)
    def taskLoading(self):
        return bool(self._read.kind or self._details.kind or self._task_work.kind)

    @Slot(str, result=str)
    def text(self, source):
        return tr(source)

    @Slot(str)
    def navigate(self, destination, *, tuning_source=None, skip_song_apply=False):
        """Accept a route now (fast feedback); flush/hydrate on the next event-loop tick."""
        return self.begin_navigation(destination, tuning_source=tuning_source, skip_song_apply=skip_song_apply)

    @Slot()
    def returnToPreparation(self):
        self.navigate(self.state.return_route)

    @Property(int, notify=tuningTabChanged)
    def tuningTab(self):
        return self._tuning_tab

    @Slot(int)
    def setTuningTab(self, index):
        if index in (0, 1) and index != self._tuning_tab:
            self._tuning_tab = index
            self.tuningTabChanged.emit()


    @Property(QUrl, notify=jobFolderChanged)
    def jobFolderUrl(self):
        try:
            directory = output_directory()
        except (OSError, ValueError):
            directory = effective_jobs_root(ROOT)
        return QUrl.fromLocalFile(strip_extended_prefix(directory))


    @Property('QVariantMap', notify=componentTaskPlanChanged)
    def preparationEngine(self):
        engine = self.state.draft.separator_model
        by_id = {row['id']: row for row in self.state.rows}
        bundle_id = ''
        if engine == 'dual':
            key = 'builtin'
        elif engine == 'duality':
            key = 'duality_kara2'
            duality_ready = by_id.get('duality_kara2', {}).get('status') == 'ready'
            foxjoy_ready = by_id.get('dereverb_foxjoy', {}).get('status') == 'ready'
            if not duality_ready and not foxjoy_ready and self.state.draft.fields.get('analysis_dereverb', True):
                bundle_id = 'hq_separation'
        elif engine == 'duality_karaoke':
            duality_ready = by_id.get('duality_kara2', {}).get('status') == 'ready'
            onnx_ready = by_id.get('roformer_onnx', {}).get('status') == 'ready'
            if not duality_ready and not onnx_ready:
                bundle_id = 'harmony_refine'
                key = 'duality_kara2'
            else:
                key = 'roformer_onnx' if duality_ready else 'duality_kara2'
        else:
            key = engine
        row = by_id.get(key, {})
        installable = bool(row.get('can_install') and row.get('status') != 'ready')
        dl_bytes = int(row.get('download_bytes') or 0)
        if bundle_id:
            from vwa.app.component_bundles import project_bundles
            b = next((x for x in project_bundles(self.state.rows) if x['id'] == bundle_id), None)
            if b and b['can_install']:
                installable = True
                dl_bytes = int(b['download_bytes'] or 0)
        return {'id': key, 'bundle_id': bundle_id, 'installable': installable, 'bytes': dl_bytes}

    @Property('QVariantMap', notify=componentTaskPlanChanged)
    def preparationDereverb(self):
        row = next((row for row in self.state.rows if row['id'] == 'dereverb_foxjoy'), {})
        status = row.get('status') or ''
        return {
            'known': bool(row),
            'installed': status == 'ready',
            'installable': bool(row.get('can_install') and status != 'ready'),
            'bytes': int(row.get('download_bytes') or 0),
        }


    @Slot(result=bool)
    def saveAllAndFlush(self):
        return self._save_all_and_flush(notify=True)

    @Slot(result=bool)
    def flushDraftsForClose(self):
        return self._save_all_and_flush(notify=False)

    def _save_all_and_flush(self, *, notify=False):
        deadline = monotonic() + SHUTDOWN_TIMEOUT
        ok = self._preparation_writes.flush(SHUTDOWN_TIMEOUT)
        if (support := self.loaded_panel('support')) is not None and not support.flushSettings(max(0, deadline - monotonic())):
            ok = False
        if (tn := self.loaded_panel('tuning')) is not None:
            try:
                if not tn.flush_draft():
                    ok = False
            except Exception:
                ok = False
        if (ch := self.loaded_panel('chorus')) is not None and ch.dirty:
            if not ch.saveProjectAuto():
                ok = False
        try:
            if self._recovery.flush_all() is False:
                ok = False
        except Exception:
            ok = False
        if (dlv := self.loaded_panel('delivery')) is not None:
            try:
                if dlv.flush() is False:
                    ok = False
            except Exception:
                ok = False
        if notify:
            self.pushToast(tr('已安全保存当前全部进度。') if ok else tr('部分进度保存时出现提示，请检查工作区状态。'),
                           'success' if ok else 'warning')
        return ok

    @Slot(result=bool)
    def safeSaveAndClose(self):
        """Save all active workspace drafts/projects, cleanly stop running work, and exit."""
        if not self._save_all_and_flush(notify=False):
            self._exit_when_idle = self._pending_update_apply = False
            set_app_closing(False)
            self.pushToast(tr('保存失败，未关闭窗口，请检查文件权限或磁盘空间。'), 'error')
            return False
        self._exit_when_idle = True
        set_app_closing(True)
        # Cooperatively pause preparation if running so work is resumable on next launch
        if self.preparationBusy:
            self.pausePreparation()
        if (mix := self.loaded_panel('mixdown')) is not None:
            mix.leave()
            mix.cancel()
        if (ch := self.loaded_panel('chorus')) is not None:
            ch.leave()
            ch.cancel()
        if (support := self.loaded_panel('support')) is not None:
            support.cancelUpdate()
        for name in ('tuning', 'converter', 'delivery'):
            if (panel := self.loaded_panel(name)) is not None:
                panel.cancel()
        for lane in self._activities:
            if lane is not self._work or not self.preparationBusy:
                lane.cancel()
        if not self.hasActiveOperations and not self.mixPreviewLoading:
            if self._pending_update_apply and (support := self.loaded_panel('support')) is not None:
                if not self._finalize_support_update(support):
                    self._exit_when_idle = False
                    return False
                return True
            self.closeReady.emit()
        return True

    @Slot(result=bool)
    def discardChorusAndConfirmClose(self):
        """Finalize an explicit user discard from the Chorus exit dialog (including pending update apply)."""
        if self._pending_update_apply and (support := self.loaded_panel('support')) is not None:
            self._preparation_writes.flush(SHUTDOWN_TIMEOUT)
            support.flushSettings(SHUTDOWN_TIMEOUT)
            self._finalize_support_update(support)
            return False
        return True

    @Slot()
    def cancelPendingExit(self):
        """Clear sticky exit-when-idle intent after user cancels an exit confirmation."""
        self._exit_when_idle = self._pending_update_apply = False
        set_app_closing(False)

    @Slot()
    def cancelAndClose(self):
        self._exit_when_idle = True
        set_app_closing(True)
        self.cancelOperation()
        self.cancelPreparation()
        if (support := self.loaded_panel('support')) is not None:
            support.cancelUpdate()
        for name in ('tuning', 'mixdown', 'chorus', 'converter', 'delivery'):
            if (panel := self.loaded_panel(name)) is not None:
                panel.cancel()
        for lane in self._activities:
            lane.cancel()
        if not self.hasActiveOperations and not self.mixPreviewLoading:
            self.closeReady.emit()

    def close(self, timeout=SHUTDOWN_TIMEOUT):
        if self._closed:
            return False
        self._closed = True
        self._warm_cancel.set()
        set_app_closing(True)
        self.stopSeparationAudition()
        self._audition_player.cleanup()
        self.audio_focus.close()
        self.piano_tone.stop()
        deadline = monotonic() + max(0.0, float(timeout))
        warm = getattr(self, '_warm_thread', None)
        if warm is not None and warm.is_alive():
            warm.join(timeout=max(0.0, min(2.0, deadline - monotonic())))
        self._task_safety_timer.stop()
        self._route_refresh_timer.stop()
        self._operation_timer.stop()
        # Let an already-running navigation draft flush finish its atomic write
        # before lanes are force-closed (and before panels flush synchronously).
        self._navigation_work.close(timeout=max(0.0, min(1.0, deadline - monotonic())))
        lanes = self.findChildren(WorkerLane)
        for lane in lanes:
            lane.begin_close()
        self._preparation_writes.begin_close()
        support = self.loaded_panel('support')
        if support is not None:
            support.begin_close()
        if (mixdown := self.loaded_panel('mixdown')) is not None:
            with QSignalBlocker(mixdown):
                mixdown.begin_close()
        for name in ('tuning', 'chorus', 'converter', 'delivery', 'history', 'sources'):
            if (panel := self.loaded_panel(name)) is not None:
                with QSignalBlocker(panel):
                    panel.close(timeout=max(0.0, deadline - monotonic()))
        self._songs.close(timeout=max(0.0, deadline - monotonic()))
        self._recovery.close()
        wait_for_lanes(lanes, max(0.0, deadline - monotonic()))
        if mixdown is not None:
            mixdown.wait_closed(max(0.0, deadline - monotonic()))
        self._preparation_writes.wait_closed(max(0.0, deadline - monotonic()))
        if support is not None:
            support.wait_closed(max(0.0, deadline - monotonic()))
        from vwa.app.compute_worker import shutdown_compute_worker
        shutdown_compute_worker()
        had_stragglers = any(lane.has_straggler for lane in lanes) or self._preparation_writes.has_straggler
        if (chorus := self.loaded_panel('chorus')) is not None and getattr(chorus, 'has_stragglers', False):
            had_stragglers = True
        if mixdown is not None and getattr(mixdown, 'has_stragglers', False):
            had_stragglers = True
        if support is not None and getattr(support._appearance_writes, 'has_straggler', False):
            had_stragglers = True
        return had_stragglers
