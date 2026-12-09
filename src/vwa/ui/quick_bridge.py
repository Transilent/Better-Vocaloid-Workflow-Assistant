"""Qt projections of the shared workspace, task library and worker commands."""

import os
from functools import cached_property
from pathlib import Path
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QAbstractListModel, QModelIndex, QObject, Property, QSignalBlocker, Qt, QUrl, Signal, Slot, QTimer
from PySide6.QtGui import QDesktopServices, QGuiApplication

from vwa.app import component_operations as components
from vwa.app.common import (
    DATA_ROOT,
    DEFAULT_JOBS_ROOT,
    ROOT,
    load_config,
    output_directory,
    register_job_folder,
    remember_job,
    reset_output_directory,
    save_output_directory,
    unregister_job_root,
    validate_job_root,
)
from vwa.preparation.download_sources import update_source_options
from vwa.app.i18n import tr
from vwa.app.operation_diagnostics import clock_text, describe, error_text, failure_fields, journal_for, operation_event, phase
from vwa.preparation import preparation_commands as preparation
from vwa.preparation.preparation_languages import PROFILES
from vwa.ui import quick_results
from vwa.ui.quick_list_model import VwaListModel
from vwa.ui.quick_media_handoff import artifact_identity, verify_task_artifact
from vwa.ui.quick_audio_focus import AudioFocusCoordinator
from vwa.ui.quick_piano_tone import PianoTonePreview
from vwa.ui.quick_work import DeferredPreferenceWrites, SHUTDOWN_TIMEOUT, WorkerLane, wait_for_lanes
from vwa.state import task_actions_service as _task_actions
from vwa.state.workspace_controller import WorkspaceController
from vwa.state.workspace_settings import component_source_preferences, save_component_source_preferences
from vwa.state.ui_state import save_ui_state
from vwa.app.vwa_paths import effective_data_root, effective_jobs_root, strip_extended_prefix
from vwa.preparation import workflow


_CANCELLABLE_TUNING = _task_actions._CANCELLABLE_TUNING


def _can_cancel(kind):
    return kind in ('lyrics', 'artifact-check', 'mixdown-handoff', 'preparation-log') or _task_actions.can_cancel(kind)


_PREPARATION_STEP_LABELS = {
    'metadata': '读取歌曲资料', 'download': '下载或导入素材', 'audio': '读取音频',
    'separation': '分离人声与伴奏', 'midi': '扒谱与写入歌词',
    'subtitles': '生成歌词文件', 'exports': '导出文件',
}
_ACTIVITY_LABELS = {
    'preparation': '准备歌曲', 'delivery-align': '计算音画对齐',
    'delivery-export': '封装导出 MP4', 'project-convert-inspect': '读取虚拟歌手工程',
    'project-convert-run': '互转虚拟歌手工程', 'component-remove': '卸载组件',
}


_TASK_STATE_FILTERS = frozenset(('all', 'done', 'pending', 'failed', 'running'))
_TASK_SORTS = frozenset(('recent', 'title'))
_PENDING_TASK_STATES = frozenset(('ready', 'partial', 'paused', 'cancelled', 'interrupted'))
_COMPONENT_CATEGORIES = ('separation', 'lyrics', 'analysis', 'runtime')


class RowsModel(QAbstractListModel):
    _first = int(Qt.ItemDataRole.UserRole) + 1

    def __init__(self, parent, roles, *, key_field=None):
        super().__init__(parent)
        self.roles = tuple(roles)
        self.rows = ()
        self._key_field = key_field or (roles[0][1] if roles else None)

    def _row_key(self, row):
        if isinstance(row, dict):
            for candidate in (self._key_field, 'jobId', 'id', 'path', 'key', 'title'):
                if candidate and candidate in row and row[candidate] not in (None, ''):
                    return row[candidate]
        return None

    def replace_rows(self, rows):
        from vwa.app.list_diff import compute_list_diff

        incoming = tuple(rows)
        if incoming == self.rows:
            return
        ops = compute_list_diff(self.rows, incoming, self._row_key)
        if not ops:
            return
        if len(ops) == 1 and ops[0].kind == 'reset':
            self.beginResetModel()
            self.rows = incoming
            self.endResetModel()
            return
        working = list(self.rows)
        for op in ops:
            if op.kind == 'remove':
                self.beginRemoveRows(QModelIndex(), op.first, op.last)
                del working[op.first : op.last + 1]
                self.rows = tuple(working)
                self.endRemoveRows()
            elif op.kind == 'insert':
                self.beginInsertRows(QModelIndex(), op.first, op.last)
                for idx in range(op.first, op.last + 1):
                    working.insert(idx, incoming[idx])
                self.rows = tuple(working)
                self.endInsertRows()
            elif op.kind == 'update':
                for idx in range(op.first, op.last + 1):
                    working[idx] = incoming[idx]
                self.rows = tuple(working)
                self.dataChanged.emit(self.index(op.first, 0), self.index(op.last, 0))

    def roleNames(self):
        return {self._first + index: name.encode() for index, (name, _) in enumerate(self.roles)}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return row['title']
        if self._first <= role < self._first + len(self.roles):
            return row.get(self.roles[role - self._first][1])
        return None


def _qurl_to_local(value):
    if isinstance(value, QUrl):
        return value.toLocalFile() if value.isLocalFile() else ''
    return None


def _component_result(request, stop, send): return _task_actions.component_result(request, stop, send)
def _preparation_style_result(view):
    job = view.get('job')
    done = bool(job and view.get('state') == 'done')
    profile = quick_results.load_prepared_style(job) if done else {}
    diagnostics = quick_results.prepared_diagnostics(job) if done else {}
    return {**view, 'styleProfile': quick_results.prepared_style_view(job, profile), 'diagnostics': diagnostics}


def _run_preparation(draft, existing, retry_cpu, stop, send, *, pause=None, reuse_job='', reprocess=''):
    return _preparation_style_result(_task_actions.run_preparation(
        draft, existing, retry_cpu, stop, send, pause=pause, reuse_job=reuse_job, reprocess=reprocess,
    ))
def _controller_view(controller): return _task_actions.controller_view(controller)
def _reference_paths(values): return _task_actions.reference_paths(values, url_to_local_fn=_qurl_to_local)
def _task_reference_groups(**kwargs): return _task_actions.task_reference_groups(**kwargs, url_to_local_fn=_qurl_to_local)


class QuickBridge(QObject):
    verify_task_artifact = staticmethod(verify_task_artifact)

    navigationChanged = Signal()
    draftChanged = Signal()
    selectionChanged = Signal()
    componentTaskPlanChanged = Signal()
    componentCardsChanged = Signal()
    componentRailChanged = Signal()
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
    closeReady = Signal()
    shellAppearanceChanged = Signal()
    shellStatusChanged = Signal()
    shellUpdateBannerChanged = Signal()
    jobFolderChanged = Signal()
    shellDiagnosticsChanged = Signal()
    settingsTabChanged = Signal()
    tuningTabChanged = Signal()
    quickGuideRequested = Signal()
    updateReminderRequested = Signal()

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
        self.selectionChanged.connect(self.componentSourceChanged)
        self._work = WorkerLane(self, 'vwa-preparation', journal=self.journal)
        self._component_work = WorkerLane(self, 'vwa-component-work', journal=self.journal)
        self._update_work = WorkerLane(self, 'vwa-update-download', journal=self.journal)
        self._handoff_work = WorkerLane(self, 'vwa-handoffs', journal=self.journal)
        self._log_read = WorkerLane(self, 'vwa-preparation-log', journal=self.journal)
        self._tuning_work = WorkerLane(self, 'vwa-tuning', journal=self.journal, needs_scipy=True)
        self._mixdown_work = WorkerLane(self, 'vwa-mixdown', journal=self.journal, needs_scipy=True)
        self._delivery_work = WorkerLane(self, 'vwa-delivery', journal=self.journal)
        self._catalog = WorkerLane(self, 'vwa-components', journal=self.journal)
        self._read = WorkerLane(self, 'vwa-task-library', journal=self.journal)
        self._details = WorkerLane(self, 'vwa-task-detail', journal=self.journal)
        self._task_work = WorkerLane(self, 'vwa-task-mutations', journal=self.journal)
        self._preset_read = WorkerLane(self, 'vwa-preparation-presets')
        self._dml_adapters_read = WorkerLane(self, 'vwa-dml-adapters')
        self._dml_adapter_choices = [{'label': tr('自动选择'), 'value': 'auto'}]
        self._dml_adapters_requested = False
        self._job_roots_work = WorkerLane(self, 'vwa-task-roots', journal=self.journal)
        self._startup_cleanup = WorkerLane(self, 'vwa-startup-cleanup')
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
        self.activityChanged.connect(self.shellStatusChanged)
        self.componentTaskPlanChanged.connect(self.shellStatusChanged)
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
        self._preparation_writes = DeferredPreferenceWrites(
            self, lambda changes: save_ui_state(changes, preparation.ROOT), self._error)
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
        self._closed = False
        self._notice = ''
        self._failure_detail = ''
        self._work_task_lock = None
        self._handoff_task_lock = None
        self._task_mutation_job = ''
        self._detail_job_id = ''
        self._next_detail = None
        self._rescan = False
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

    def _observe_lane(self, lane):
        self._activities.append(lane)
        lane.activityChanged.connect(self._refresh_activity)

    def loaded_panel(self, name):
        return self.__dict__.get('_' + name)

    @cached_property
    def _support(self):
        from vwa.ui.quick_support import QuickSupport
        panel = QuickSupport(self, self._update_work, update_source_options())
        panel.settingsChanged.connect(self.shellAppearanceChanged)
        panel.startupChanged.connect(self._offer_update_reminder)
        panel.startupChanged.connect(self.shellStatusChanged)
        panel.startupChanged.connect(self.shellUpdateBannerChanged)
        panel.workChanged.connect(self.shellUpdateBannerChanged)
        QTimer.singleShot(0, self.shellUpdateBannerChanged.emit)
        panel.settingsChanged.connect(self._sync_component_mirror)
        panel.diagnosticsChanged.connect(self.shellDiagnosticsChanged)
        for lane in (panel.storage_lane, panel.preset_lane, panel.inspect_lane, panel.discovery, panel.audio_probe_lane):
            self._observe_lane(lane)
        self._quiet_lanes.extend((panel.inspect_lane, panel.discovery))
        return panel

    @Property('QVariantMap', notify=shellUpdateBannerChanged)
    def shellUpdateBanner(self):
        support = self.loaded_panel('support')
        return {**support.startup, 'work_busy': support.workBusy} if support is not None else {}

    def _sync_component_mirror(self):
        source = self._support.settings.get('download_source', 'auto')
        if source != self.state.default_source:
            self.state.default_source = source
            self.componentSourceChanged.emit()

    @Property(str, notify=componentSourceChanged)
    def sharedDownloadSourceLabel(self):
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

    @Property(QObject, constant=True)
    def componentRailModel(self):
        return self._component_rail

    @Property('QVariantMap', notify=componentRailChanged)
    def componentRail(self):
        return {'category': self._component_category, 'counts': self._rail_counts,
                'current': self._rail_rows.get(self.state.selected_id) or next(iter(self._rail_rows.values()), {})}

    @Slot(str)
    def setComponentCategory(self, category):
        if category != self._component_category and category in ('all', *_COMPONENT_CATEGORIES):
            self._component_category = category
            self._update_component_rail()

    def _update_component_rail(self):
        category = self._component_category
        categories = _COMPONENT_CATEGORIES if category == 'all' else (category,)
        groups = {key: [] for key in categories}
        for row in self.componentCards:
            if row.get('category') in groups:
                groups[row['category']].append(row)
        ordered = []
        for group in groups.values():
            group.sort(key=lambda row: row.get('managed_kind') != 'builtin_core')
            ordered.extend({**row, 'startsGroup': category == 'all' and index == 0}
                           for index, row in enumerate(group))
        self._rail_rows = {row['id']: row for row in ordered}
        self._rail_counts = {key: len(group) for key, group in groups.items()}
        self._component_rail.sync_rows(ordered, replace_dense_projection=True)
        self.componentRailChanged.emit()

    @Slot(str)
    def copyComponentFailure(self, component_id):
        row = next((row for row in self.state.rows if row['id'] == component_id), None)
        if not row or component_id not in components.COMPONENT_IDS:
            return
        key = self._component_check_key(component_id, self.state.runtime, self.state.onnx_precision)
        failure = self._component_failures.get(key)
        if not failure and row.get('status') == 'error':
            failure = {'action': 'health', 'phase': 'check',
                       'code': failure_fields(raw=row.get('detail') or '', code='dependency')['code']}
        if not failure:
            return
        # Only structured enums and numeric codes. Never copy messages, paths, URLs,
        # traces, credentials, or any of the component's local manifest contents.
        text = '\n'.join(['VWA component diagnostic', f'component: {component_id}',
                          *(f'{key}: {value}' for key, value in failure.items())])
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(text)
        ok = clipboard.text() == text
        self.pushToast('已复制诊断摘要。' if ok else '未能复制诊断摘要。', 'success' if ok else 'warning')

    @Slot(str)
    def retryComponentFrom(self, source):
        if not self.componentBusy and not self.loading and any(value == source for _, value in self.state.source_options):
            self._start_component('install', force=self.state.selected.get('status') == 'ready', source=source)

    @Slot()
    def setSelectedDefault(self):
        if not self.componentBusy and self.state.use_component(navigate=False):
            self._update_draft(lambda: True, persist=True)
            self._notice = f'已选用 {self.state.selected.get("title", "")}'
            self.activityChanged.emit()

    @Property('QVariantMap', notify=selectionChanged)
    def componentInstalledBytes(self):
        totals = {'all': 0}
        for row in self.state.rows:
            category = row.get('category', '')
            size = row.get('disk_bytes', 0)
            totals[category] = totals.get(category, 0) + size
            totals['all'] += size
        return totals

    @Slot(str)
    def openComponentDirectory(self, component_id):
        try:
            path = components.component_directory(component_id, self.state.rows)
            if path is not None:
                self._open_local(path)
        except (OSError, ValueError) as exc:
            self._error(exc)

    @Slot(str)
    def uninstallComponent(self, component_id):
        if self.componentBusy or self.preparationBusy or self.loading or not any(row['id'] == component_id and row.get('can_remove')
                                                   for row in self.state.rows):
            return
        runtime, precision = self.state.runtime, self.state.onnx_precision
        def work(stop, _send):
            if not stop.is_set():
                components.uninstall(component_id, runtime=runtime, precision=precision)
        def finish(_value, error):
            key = self._component_check_key(component_id, runtime, precision)
            self._component_checks.pop(key, None)
            if error is None:
                self._component_failures.pop(key, None)
            else:
                self._component_failures[key] = {'action': 'remove', 'phase': 'finalize',
                                                 'code': failure_fields(error)['code']}
            self.componentCardsChanged.emit()
            self.selectionChanged.emit()
            self.pushToast('已卸载组件。' if error is None else '未能卸载，请关闭正在使用此组件的窗口后重试。',
                           'success' if error is None else 'warning')
            self._sources.invalidate_component_check()
            self.refresh()
        self._component_work.start('component-remove', work, finish, route='components')

    @Slot()
    def returnFromConversion(self):
        self.navigate(self._convert_return)

    def _refresh_support_activity(self):
        panel = self.loaded_panel('support')
        if panel is not None:
            panel.refreshActivity()

    def begin_optional_startup(self):
        # The settings controller is unnecessary until an update check or genuine restore.
        if self._closed:
            return
        from vwa.app.vwa_config import load_preferences, tour_due
        from vwa.app.vwa_io import cleanup_stale_temp_files

        data_root = effective_data_root(ROOT)
        self._startup_cleanup.start(
            'startup-cleanup',
            lambda stop, _send: cleanup_stale_temp_files((data_root, data_root / 'cache'), check=stop.is_set),
            lambda _value, _error: None,
        )
        from vwa.state.workspace_settings import load_update_recovery
        if tour_due(load_preferences(data_root)):
            self.quickGuideRequested.emit()
        if load_config(False).get('check_for_updates', True) or load_update_recovery(data_root):
            self.support.begin_startup()

    def _offer_update_reminder(self):
        support = self.loaded_panel('support')
        if (support is not None and support.startup.get('update_open')
                and support.startup.get('version')
                and not support.startup.get('pending_banner_visible')):
            # Already viewing Settings -> About/Updates: inline action buttons
            # are right on screen, so don't cover them with a "go to Settings" modal.
            if self.state.route == 'updates' and self._settings_tab == 'about':
                support.state.update['update_open'] = False
                return
            self.updateReminderRequested.emit()

    @Slot()
    def showQuickGuide(self):
        self.quickGuideRequested.emit()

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
        self._observe_lane(panel.audio_release_lane)
        self._quiet_lanes.append(panel.audio_release_lane)
        self._observe_panel(panel.viewChanged, panel.tracksChanged)
        panel.viewChanged.connect(self.shellStatusChanged)
        self._observe_lane(panel.support_lane)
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
        self._observe_lane(panel.worker)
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
        self._observe_lane(panel.worker)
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

    def _refresh_activity(self):
        busy = any(lane.kind for lane in self._activities)
        if busy and not self._operation_timer.isActive():
            self._operation_timer.start()
        elif not busy:
            self._operation_timer.stop()
        self.operationActivityChanged.emit()
        if not self.hasActiveOperations and self._exit_when_idle and not self._closed:
            self.closeReady.emit()

    def report_problem(self, kind, error, *, route=''):
        self.journal.problem(kind, error, route=route)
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
            if kind == 'component':
                self.cancelOperation()
            elif kind == 'preparation':
                self.cancelPreparation()
            elif kind == 'update-download':
                self._support.cancelUpdate()
            elif kind.startswith(('delivery-', 'style-board-')):
                lane.cancel()
            elif kind.startswith('chorus-'):
                self._chorus.cancel()
            elif kind.startswith(('convert-', 'project-convert-')):
                self._converter.cancel()
            elif kind.startswith('tuning-'):
                self._tuning.cancel()
            elif kind in ('mixdown-export', 'mixdown-install', 'mixdown-support-probe'):
                self._mixdown.cancel()
            else:
                lane.cancel()
            return

    @Property('QVariantList', notify=operationActivityChanged)
    def activeOperations(self):
        from vwa.state.task_store import format_size
        active = []
        for lane in self._activities:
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

    def _task_reference_groups(self):
        mixdown, tuning, delivery, chorus = (
            self.loaded_panel(name) for name in ('mixdown', 'tuning', 'delivery', 'chorus'))
        tracks = mixdown.tracks if mixdown is not None else []
        preparation = self.state.preparation_task if self.preparationBusy else {}
        operations = []
        operations.extend(lock for lock in (self._work_task_lock, self._handoff_task_lock) if lock)
        if self._detail_job_id:
            operations.append({'label': '任务文件 · 正在核验', 'paths': (self._detail_job_id,)})
        if self._task_mutation_job:
            operations.append({'label': '任务记录操作 · 进行中', 'paths': (self._task_mutation_job,)})
        tuning_kind = tuning.worker.kind if tuning is not None else ''
        tuning_job = str(getattr(tuning, '_selected_tuning_task', '') or '')
        if tuning_job and tuning_kind in ('task-picker-detail', 'task-picker-load'):
            operations.append({'label': '调音 · 正在核验所选任务', 'paths': (tuning_job,)})
        if delivery is not None:
            view = delivery.view
            operations.append({'label': '交付 · 正在处理' if view['busy'] else '交付 · 已打开的文件',
                               'paths': tuple(view.get(key) for key in (
                                   'mix_audio_path', 'video_path', 'cover_path', 'last_mp4_path', 'last_pack_dir'))})
        return _task_reference_groups(
            mixdown=mixdown, mixdown_tracks=tracks, tuning=tuning, preparation=preparation,
            operations=operations, chorus_paths=chorus.source_paths if chorus is not None else (),
        )

    def _task_blockers(self, job, *, canonical=False):
        try:
            return quick_results.task_reference_blockers(
                job, self._task_reference_groups(), canonical=canonical)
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
            self._invalidate_task_safety()
            finish(value, error)

        if not self._task_work.start(kind, work, complete):
            self._task_mutation_job = ''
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
        if tab not in ('general', 'hardware', 'storage', 'about'):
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

    @Property('QVariantMap', notify=shellStatusChanged)
    def shellStatus(self):
        mixdown = self.loaded_panel('mixdown')
        chorus = self.loaded_panel('chorus')
        support = self.loaded_panel('support')
        mix = mixdown.view if mixdown is not None else {}
        startup = support.state if support is not None else None
        pending_reviews = (sum(1 for index, review in enumerate(chorus._suggestions)
                               if review.review and index not in chorus._resolved) if chorus is not None else 0)
        return {
            'catalogLoaded': self.state.rows_runtime is not None,
            'catalogError': self._component_catalog_error,
            'missingRequired': bool(self.state.rows and self.state.component_plan['missingIds']),
            'optionalMissing': any(row.get('status') in ('missing', 'not_installed')
                                   for row in self.state.rows if isinstance(row, dict)),
            'accelerator': 'NVIDIA CUDA' if self.state.runtime == 'cuda' else 'CPU',
            'mixPlaying': bool(mix.get('playing')),
            'mixLoading': bool(mix.get('loading')),
            'chorusDirty': bool(chorus is not None and chorus.dirty),
            'chorusPlaying': bool(chorus is not None and chorus._intent),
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
        if panel is not None and panel._intent:
            panel.togglePlay()

    @Slot(result='QVariantMap')
    def backgroundPlaybackState(self):
        """Return lightweight on-demand playback telemetry for the floating mini transport."""
        song_title = str((self._songs.current or {}).get('title') or '').strip()
        mix = self.loaded_panel('mixdown')
        if mix is not None and mix.view.get('playing'):
            pos_ms = max(0, int(mix.position or 0))
            dur_ms = max(0, int(mix._state.duration or mix.view.get('duration') or 0))
            return {
                'active': True,
                'kind': 'mixdown',
                'title': song_title,
                'positionSec': pos_ms / 1000.0,
                'durationSec': dur_ms / 1000.0,
                'fraction': min(1.0, max(0.0, pos_ms / dur_ms)) if dur_ms > 0 else 0.0,
            }
        chorus = self.loaded_panel('chorus')
        if chorus is not None and chorus._intent:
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
            dur_ms = max(0, int(mix._state.duration or mix.view.get('duration') or 0))
            if dur_ms > 0 and hasattr(mix, 'seek'):
                mix.seek(int(round(frac * dur_ms)))
            return
        chorus = self.loaded_panel('chorus')
        if chorus is not None and chorus._intent:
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

    @Property('QVariantList', constant=True)
    def routes(self):
        icons = {
            'processing': 'nav_processing',
            'tuning': 'nav_tuning',
            'tuning_workshop': 'nav_workshop',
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
                 'short': tr({'processing': '准备', 'tuning': '调音', 'tuning_workshop': '工坊', 'chorus': '修音',
                              'audio_mixdown': '混音',
                              'video_mixdown': '视频', 'publishing': '发布', 'project_convert': '互转',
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

    def _refresh_preparation_presets(self):
        if self._closed:
            return
        self._preparation_presets_requested = True
        if self._preset_read.kind:
            self._preparation_presets_pending = True
            return
        legacy = dict(self._legacy_workflow_presets)

        def work(stop, _send):
            snapshot = None
            if os.environ.get('VWA_TESTING') != '1' or os.environ.get('VWA_FORCE_COMPUTE_WORKER') == '1':
                try:
                    from vwa.app.compute_worker import compute_worker_enabled, get_compute_worker
                    if compute_worker_enabled():
                        snapshot = get_compute_worker().call(
                            'preset_scan',
                            {'directory': str(self._preparation_preset_library.root), 'payload_type': 'preparation'},
                            stop_event=stop,
                        )
                except (OSError, ValueError, RuntimeError, TimeoutError):
                    snapshot = None
            if snapshot is None:
                snapshot = self._preparation_preset_library.snapshot(payload_type='preparation')
            return preparation.preset_catalog(snapshot, legacy), snapshot['payloads']

        def finish(result, error):
            if self._preparation_presets_pending:
                self._preparation_presets_pending = False
                self._refresh_preparation_presets()
                return
            if error is None:
                entries, self._preparation_preset_payloads = result
                self._preparation_preset_failure = ''
            else:
                self._preparation_preset_payloads = {}
                entries = preparation.fallback_preset_catalog(legacy)
                self._preparation_preset_failure = str(error)[:1600] or error.__class__.__name__
            if entries != self._preparation_presets:
                self._preparation_presets = entries
                self._preparation_preset_rows = {row['key']: dict(row) for row in entries}
                self.preparationPresetsChanged.emit()

        self._preset_read.start('preparation-presets', work, finish)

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
        required = plan['components']
        separator = next((key for key in required if key in ('builtin', 'roformer', 'roformer_onnx')), '')
        lines = [tr('使用导入的分轨') if not separator else
                 'BS-RoFormer ONNX · ' + {'cpu': 'CPU', 'webgpu': 'WebGPU', 'auto': tr('自动选择运行库')}.get(data.roformer_device, 'WebGPU')
                 if separator == 'roformer_onnx' else
                 'BS-RoFormer · ' + {'cpu': 'CPU', 'cuda': 'CUDA', 'auto': tr('自动选择运行库')}.get(data.roformer_device, 'CUDA')
                 if separator == 'roformer' else tr('内置分离')]
        if draft['target'] != 'separation':
            lines.append('Vocal2Midi 2.0')
            if draft['recognize_lyrics']:
                lines.append(tr(PROFILES[draft['language']].recognition_label))
                lines.append('TiFA')
        rows = {row['id']: row for row in self.state.rows}
        missing = list(plan['missingIds'])
        if plan['ready']:
            core = ['ffmpeg']
            if draft['target'] != 'separation':
                core.append('rmvpe')
                if draft['project_formats']:
                    core.append('export_engine')
                if draft['recognize_lyrics']:
                    core.append('tifa')
                    if draft['language'] == 'ja':
                        core.extend(('romaji_asr', 'kashi_g2p'))
            missing.extend(key for key in core if key in rows and rows[key]['status'] in ('missing', 'partial', 'damaged'))
        return {**plan, 'missingIds': missing, 'summary': ' · '.join(lines), 'missingComponents': [
            {'id': key, 'title': tr(rows[key]['title']) if key in rows else key} for key in missing]}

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

    @Slot(str, str, str, result='QVariantMap')
    def savePreparedStyle(self, job_id, name, tags):
        name = name.strip()
        if not 1 <= len(name) <= 80:
            return {'ok': False, 'error': tr('风格名称应为 1 到 80 个字符。')}
        return self._start_prepared_style_action(job_id, name, tags)

    @Slot(str, result='QVariantMap')
    def openPreparedStyleInWorkshop(self, job_id):
        return self._start_prepared_style_action(job_id)

    def _start_prepared_style_action(self, job_id, name=None, tags=''):
        from copy import deepcopy
        from vwa.state.task_store import known_job
        from vwa.tuning.tuning_timeline import stop_check

        tuning = self._tuning
        board = tuning.styleBoard
        if board.worker.kind or (name is None and tuning.worker.kind not in ('', 'tuning-loading', 'tuning-load', None)):
            return {'ok': False, 'error': tr('请等待当前操作完成后再试。')}
        route = self.route
        action = 'save' if name is not None else 'workshop'
        self._prepared_style_action = {'jobId': job_id, 'action': action, 'busy': True}

        def work(stop, _send):
            job = known_job(job_id)
            profile = quick_results.load_prepared_style(job)
            if not profile:
                raise ValueError('原唱风格已不可用，请重新导出准备结果。')
            stop_check(stop)
            if name is None:
                return str(job), profile
            document = deepcopy(profile['recipe'])
            document['metadata']['name'] = name
            document['metadata']['tags'] = list(dict.fromkeys(
                value.strip()[:40] for value in tags.replace('，', ',').split(',') if value.strip()
            ))[:16]
            snapshot = board.library.snapshot()
            if not any(row['id'] == document['id'] for row in snapshot['entries']):
                board.library.put_document(document, expected_revision=snapshot['revision'],
                                           style_sources=[quick_results.prepared_style_measurement(profile)])
                snapshot = board.library.snapshot()
            return snapshot

        def finish(value, error):
            if self._exit_when_idle:
                return
            if error is None and name is not None:
                board.refreshBoardLibrary(value)
                self.pushToast('已保存唱腔风格。', 'success')
            elif error is None and self.route == route:
                job, profile = value
                self.navigate('tuning', skip_song_apply=True)
                if not tuning.open_prepared_workshop(job, profile):
                    error = ValueError('请等待当前操作完成后再试。')
            self._prepared_style_action = {
                'jobId': job_id, 'action': action, 'busy': False, 'ok': error is None,
                'error': tr(str(error)) if error else '',
            }
            self.preparedStyleActionChanged.emit()

        started = board.worker.start('style-board-prepared-' + action, work, finish, route='tuning', facts={'job': job_id})
        if not started:
            self._prepared_style_action = {}
            return {'ok': False, 'error': tr('请等待当前操作完成后再试。')}
        self.preparedStyleActionChanged.emit()
        return {'ok': True}

    @Property(str, notify=taskArtifactChanged)
    def selectedTaskArtifactId(self):
        return self.state.selected_task_artifact_id

    @Property('QVariantMap', notify=taskArtifactChanged)
    def selectedTaskArtifact(self):
        return dict(self.state.selected_task_artifact)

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
        if destination == 'tuning_workshop':
            self.setTuningTab(1)
            destination = 'tuning'
        if destination == 'project_convert' and self.route != destination:
            self._convert_return = self.state.return_route if self.route == 'components' else self.route
        previous = self.state.route
        if not self.state.navigate(destination):
            if tuning_source is not None and destination == previous == 'tuning':
                self.songs.apply_to_page('tuning', tuning_source=tuning_source)
            return
        if previous != self.state.route:
            if previous == 'audio_mixdown' and (mix := self.loaded_panel('mixdown')) is not None:
                mix.leave()
            elif previous == 'chorus' and (ch := self.loaded_panel('chorus')) is not None:
                ch.leave()
            elif previous in ('video_mixdown', 'publishing') and (dlv := self.loaded_panel('delivery')) is not None:
                dlv.flush()
            elif previous == 'tuning' and (tn := self.loaded_panel('tuning')) is not None:
                tn.stopReviewAudio()
                tn._flush_draft()
        self.navigationChanged.emit()
        if skip_song_apply:
            self.songs.mark_applied(self.state.route)
        else:
            self.songs.apply_to_page(self.state.route, tuning_source=tuning_source)
        if self.state.route == 'audio_mixdown':
            self._mixdown.enter()
        elif self.state.route == 'results':
            self._invalidate_task_safety(emit=False)
            self._schedule_task_safety()
        self._route_refresh_timer.start()

    def _refresh_visible_route(self):
        route = self.state.route
        if route == 'results':
            if not self._read.kind:
                self.refreshTasks()
        elif route == 'components' and not self._catalog_has_disk_usage:
            self.refresh()
        elif route == 'tuning':
            self._tuning.refresh_presets()
        elif route == 'audio_mixdown':
            self._mixdown.refresh_presets()
        elif route == 'processing':
            self._refresh_preparation_presets()
        elif route == 'updates' and self._support.presetLibrary['loaded']:
            self._support.refreshPresetLibrary()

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

    def _update_draft(self, call, *, persist=False):
        try:
            changed = call()
            if self._notice:
                self._notice = ''
                self.activityChanged.emit()
            if changed:
                if persist:
                    changes = preparation.draft_settings_changes(self.state.draft)
                    if changes and changes != self._saved_preparation_choices:
                        self._saved_preparation_choices = changes
                        self._preparation_writes.schedule(changes)
                self.draftChanged.emit()
        except (OSError, ValueError, TypeError) as exc:
            self._error(exc)

    @Slot(QUrl)
    def chooseMusic(self, url):
        if url.isEmpty() or url.isLocalFile():
            path = url.toLocalFile()
            if path != self.state.draft.music_path:
                self.resetPreparationResult()
            self._update_draft(lambda: self.state.set_music(path))

    @Slot()
    def clearMusic(self):
        self.chooseMusic(QUrl())

    @Slot(str, QUrl)
    def chooseStem(self, key, url):
        if url.isEmpty() or url.isLocalFile():
            self._update_draft(lambda: self.state.set_draft(self.state.draft.set_stem(key, url.toLocalFile())))

    def _run_job_root_change(self, work, finish):
        def complete(value, error):
            if isinstance(error, ValueError):
                self.pushToast(str(error), 'warning')
            elif error is not None:
                self._error(error)
            else:
                finish(value)

        self._job_roots_work.start('job-root-change', lambda _stop, _send: work(), complete)

    @Property(QUrl, notify=jobFolderChanged)
    def jobFolderUrl(self):
        try:
            directory = output_directory()
        except (OSError, ValueError):
            directory = effective_jobs_root(ROOT)
        return QUrl.fromLocalFile(str(directory))

    @Slot(QUrl)
    def chooseOutput(self, url):
        if not url.isLocalFile():
            return
        value = url.toLocalFile()

        def choose():
            directory = validate_job_root(value)
            try:
                active = output_directory()
            except ValueError:
                active = None
            return '' if directory == active else str(directory)

        self._run_job_root_change(choose, lambda value: self.setPreparationField('output_directory', value))

    @Slot()
    def resetPreparationOutput(self):
        if self.state.draft.view.get('output_directory'):
            self.setPreparationField('output_directory', '')

    def _default_output_changed(self, path):
        if (support := self.loaded_panel('support')) is not None:
            support.set_output(str(path))
        self.jobFolderChanged.emit()
        self.resetPreparationOutput()
        if not self._exit_when_idle:
            self.refreshTasks()

    def set_default_output_directory(self, url):
        if not url.isLocalFile():
            return
        value = url.toLocalFile()

        def save():
            path = validate_job_root(value)
            if not path.is_dir():
                raise ValueError('请选择存在的任务目录。')
            return save_output_directory(path)

        def finished(path):
            self._default_output_changed(path)
            self.pushToast(tr('默认工程目录已更新，历史目录仍保留在登记列表中。'), 'success')

        self._run_job_root_change(save, finished)

    @Slot()
    def resetDefaultOutputDirectory(self):
        def finished(path):
            self._default_output_changed(path)
            self.pushToast(tr('已恢复默认工程目录；此前自定义目录中的任务仍保留可见。'), 'info')

        self._run_job_root_change(reset_output_directory, finished)

    @Slot(QUrl)
    def registerJobFolder(self, url):
        if not url.isLocalFile():
            return
        value = url.toLocalFile()

        def finished(info):
            if (support := self.loaded_panel('support')) is not None:
                support.job_roots_changed()
            if not self._exit_when_idle:
                self.refreshTasks()
            if info['kind'] == 'job':
                self.pushToast(tr('已登记任务目录，已加入任务列表。'), 'success')
            else:
                self.pushToast(tr('已登记工程目录，发现 {0} 个任务。', info['found']), 'success')

        self._run_job_root_change(lambda: register_job_folder(value), finished)

    @Slot(str)
    def unregisterJobRoot(self, path):
        def remove():
            removed = unregister_job_root(path)
            return output_directory() if removed else None

        def finished(output):
            if output is None:
                return
            support = self.loaded_panel('support')
            if support is not None:
                if support.settings['output_directory'] != str(output):
                    self._default_output_changed(output)
                else:
                    support.job_roots_changed()
                    if not self._exit_when_idle:
                        self.refreshTasks()
            elif not self._exit_when_idle:
                self.refreshTasks()
            self.pushToast(tr('已从登记列表移除（未删除磁盘上的任何文件）。'), 'info')

        self._run_job_root_change(remove, finished)

    @Slot(str, 'QVariant')
    def setPreparationField(self, name, value):
        self._update_draft(lambda: self.state.set_preparation_field(name, value), persist=True)

    @Slot(str, str, bool)
    def setPreparationExportFormat(self, field, format_id, selected):
        self._update_draft(lambda: self.state.set_draft(
            self.state.draft.with_export_format(field, format_id, selected)), persist=True)

    @Slot(str)
    def setPreparationMusicPath(self, path):
        value = str(path).strip().strip('"')
        self._update_draft(lambda: self.state.set_music(value))

    @Slot(str)
    def applyPreparationPreset(self, key):
        row = self._preparation_preset_rows.get(str(key))
        if not row:
            return
        try:
            if row['source'] == 'library':
                payload = self._preparation_preset_payloads[row['id'], row['version']]
            elif row['source'] == 'legacy':
                payload = self._legacy_workflow_presets[row['preset_name']]
            else:
                payload = workflow.builtins()[row['preset_name']]
            draft = preparation.apply_preset(self.state.draft, payload)
        except Exception as exc:
            self._error(exc)
            return
        self._update_draft(lambda: self.state.set_draft(draft), persist=True)
        self.pushToast(tr('已应用准备方案：{0}', row['name']), 'success')

    @Slot(str, result=bool)
    def savePreparationPreset(self, name):
        if self.workBusy:
            return False
        try:
            preparation.append_preset(self._preparation_preset_library, self.state.draft, name)
            self._refresh_preparation_presets()
        except Exception as exc:
            self._error(exc)
            return False
        self.pushToast(tr('已保存准备方案：{0}', name), 'success')
        return True

    @Slot(str, result=bool)
    def removePreparationPreset(self, key):
        row = self._preparation_preset_rows.get(str(key))
        if not row:
            return False
        if not row.get('removable'):
            self._error(ValueError('内置预设不可删除；可以另存为自定义预设。'))
            return False
        try:
            if row['source'] == 'library':
                preparation.remove_preset(
                    self._preparation_preset_library, row['id'], row['version'])
            elif row['source'] == 'legacy':
                presets = dict(self._legacy_workflow_presets)
                presets.pop(row['preset_name'], None)
                selected = self._legacy_workflow.get('preset', '自定义')
                if selected == row['preset_name']:
                    selected = '自定义'
                workflow.save_state(
                    self._legacy_workflow['graph'], self._legacy_workflow['options'],
                    presets, selected)
                self._legacy_workflow_presets = presets
                self._legacy_workflow = {
                    **self._legacy_workflow, 'presets': presets, 'preset': selected}
            else:
                raise ValueError('该预设不可删除。')
            self._refresh_preparation_presets()
        except Exception as exc:
            self._error(exc)
            return False
        self._notice = '自定义准备预设已移除；本机历史文件仍保留。'
        self.activityChanged.emit()
        return True

    @Slot(str, QUrl)
    def importLyrics(self, voice, url):
        if voice not in ('lead', 'backing') or not url.isLocalFile():
            return
        from vwa.preparation.lyrics_sources import from_file
        self._fetch_lyrics(voice, lambda: from_file(url.toLocalFile()), 'local' if voice == 'lead' else None)

    def _fetch_lyrics(self, voice, lookup, mode):
        if self.handoffBusy:
            return
        revision = self.state.draft.revision

        def work(stop, _send):
            reference = lookup() if not stop.is_set() else None
            if stop.is_set():
                raise InterruptedError
            return reference

        def finish(reference, error):
            if isinstance(error, InterruptedError):
                return
            if error is not None:
                self._error(error)
                return
            if revision != self.state.draft.revision:
                self._error(ValueError('草稿已修改，请重新获取歌词。'))
                return
            def update():
                draft = self.state.draft.apply_lyrics(voice, reference)
                return self.state.set_draft(draft.edit('reference_mode', mode) if mode else draft)
            self._update_draft(update)

        self._handoff_work.start('lyrics', work, finish)

    @Slot('QVariantList')
    def acceptPreparationFiles(self, urls):
        from vwa.ui.quick_ux_hub import _to_local_path
        allowed = {'.wav', '.mp3', '.flac', '.m4a', '.mp4', '.mkv', '.mov', '.aac', '.ogg', '.webm'}
        paths = list(dict.fromkeys(path for value in urls if (path := _to_local_path(value))
                                  and Path(path).suffix.casefold() in allowed and Path(path).is_file()))
        if not paths or self.workBusy:
            return
        self.setPreparationField('input_mode', 'local')
        if self.state.draft.voice_mode == 'import':
            self.setPreparationField('voice_mode', 'dual')
        self.chooseMusic(QUrl.fromLocalFile(paths[0]))
        if len(paths) > 1:
            queued = {str(Path(row.get('music_path') or '').resolve()).casefold()
                      for row in self.ux.prepQueue if row.get('music_path')}
            first_key = str(Path(paths[0]).resolve()).casefold()
            for path in paths[1:]:
                key = str(Path(path).resolve()).casefold()
                if key != first_key and key not in queued:
                    self.ux.enqueuePreparation(path)
                    queued.add(key)

    @Slot()
    def resetPreparationResult(self):
        if not self.preparationBusy and self.state.preparation_task.get('state') == 'done':
            self.state.preparation_task.update(state='idle', job='', id='', can_retry=False, message='',
                                               styleProfile={}, diagnostics={})
            self.preparationTaskChanged.emit()

    @Slot()
    def resetPreparationOptions(self):
        from vwa.preparation.preparation_commands import PreparationDraft, default_separator_model
        defaults = PreparationDraft().with_options(workflow.DEFAULT_OPTIONS, workflow.default_graph())
        self._update_draft(lambda: self.state.set_draft(
            self.state.draft.with_options(defaults.preferences(), workflow.default_graph())
            .edit('separator_model', default_separator_model()).edit('project_formats', ['svp', 'ustx'])), persist=True)

    @Property('QVariantMap', notify=componentTaskPlanChanged)
    def preparationEngine(self):
        engine = self.state.draft.separator_model
        key = 'builtin' if engine == 'dual' else engine
        row = next((row for row in self.state.rows if row['id'] == key), {})
        return {'id': key, 'installable': bool(row.get('can_install') and row.get('status') != 'ready'),
                'bytes': int(row.get('download_bytes') or 0)}

    @Slot(str)
    def installPreparationComponent(self, component):
        if component not in ('roformer', 'roformer_onnx', 'chinese', 'expression'):
            return
        previous = self.state.query
        if previous:
            self.setQuery('')
        self.selectComponent(component)
        if self.state.selected_id == component:
            self.installSelected()
        if previous:
            self.setQuery(previous)

    @Slot()
    def openPreparationFolder(self):
        job = self.state.preparation_task.get('job', '')
        if job and Path(job).is_dir():
            self._open_local(Path(job))

    @Slot(str)
    def openPreparedIn(self, route):
        self._open_prepared(route)

    @Slot()
    def openPreparedReview(self):
        self._open_prepared('tuning', open_review=True)

    def _open_prepared(self, route, *, open_review=False):
        job = self.state.preparation_task.get('job', '')
        if (route not in ('tuning', 'chorus', 'audio_mixdown') or not job
                or self.handoffBusy or self.state.preparation_task.get('state') != 'done' or self._job_is_mutating(job)):
            return
        if route == 'chorus' and self.chorusHasUnsavedChanges:
            self.pushToast('请先保存人声修音，再打开新素材。', 'warning')
            return
        def work(stop, _send):
            detail = quick_results.detail(job, stop.is_set)
            available = {row['id']: row for row in detail['artifacts'] if row['available']}
            if route == 'chorus':
                vocal = [row for row in available.values() if row.get('role') == 'audio'
                         and Path(row['path']).stem.casefold() in ('lead', 'backing', 'vocals')]
                split = [row for row in vocal if Path(row['path']).stem.casefold() in ('lead', 'backing')]
                rows = split or vocal
            elif route == 'tuning' and open_review:
                review_id = detail['preparationDiagnostics'].get('reviewArtifactId')
                rows = [available[review_id]] if review_id in available else [
                    available[key] for key in detail['studioTargets'].get(route, ()) if key in available
                ]
            else:
                rows = [available[key] for key in detail['studioTargets'].get(route, ()) if key in available]
            if not rows:
                raise ValueError('找不到可打开的文件。')
            return rows
        def finish(rows, error):
            self._clear_handoff_task_lock()
            if self._closed or isinstance(error, InterruptedError):
                return
            if error is not None:
                self.pushToast('没有找到可打开的文件，请检查当前歌曲的产物。', 'warning')
                return
            if route == 'tuning' and open_review:
                self.setTuningTab(0)
            self.navigate(route, skip_song_apply=True)
            if route == 'tuning':
                if open_review:
                    self._tuning.accept_task(job, rows[0], openReview=True)
                else:
                    self._tuning.accept_task(job, rows[0])
            elif route == 'chorus':
                self._chorus.openPreparedJob(job)
            else:
                self._mixdown.accept_task(job, rows)
        self._set_handoff_task_lock('任务产物 · 正在核验', job)
        if not self._handoff_work.start('artifact-check', work, finish, route='processing'):
            self._clear_handoff_task_lock()

    @Slot()
    def startPreparation(self):
        self._start_preparation()

    @Slot(bool)
    def retryPreparation(self, use_cpu):
        job = self.state.preparation_task['job']
        if job and self.state.preparation_task.get('can_retry'):
            self._start_preparation(job, use_cpu)

    def _start_preparation(self, existing=None, retry_cpu=False, *, reprocess=''):
        if self.workBusy or self._closed:
            return
        self._preparation_writes.flush()
        draft = self.state.draft
        reuse_job = '' if existing or reprocess else self._sources.reusable_job()
        target = existing or reprocess or reuse_job
        if target and self._handoff_task_lock:
            resolved = Path(target).resolve()
            if any(Path(path).resolve() == resolved for path in self._handoff_task_lock['paths']):
                return
        out_dir = draft.view['output_directory'].strip()
        if not out_dir or (not Path(out_dir).exists() and not Path(out_dir).parent.exists()):
            draft = draft.edit('output_directory', str(output_directory()))
        draft = preparation.configured_hardware(draft, load_config(False))
        key = uuid4().hex
        task = self.state.preparation_task
        task.update(id=key, state='running', job=existing or '', message='正在准备任务…',
                    completed=0, total=0, current='', elapsed=0, can_retry=False,
                    stages=[], stage_progress={}, styleProfile={}, diagnostics={}, log_tail='', recovery_title='', recovery_action='',
                    recovery_message='')
        self.state.handoff = {}
        self._notice = ''
        if existing or reprocess:
            self._set_work_task_lock('准备任务 · 正在运行', existing or reprocess)
        self.preparationTaskChanged.emit()
        self.navigate('processing')
        registered = False

        def register_job():
            nonlocal registered
            if registered or not task['job']:
                return
            registered = True
            try:
                remember_job(task['job'])
            except (OSError, ValueError) as exc:
                self._error(exc)

        def progress(value):
            if task['id'] != key:
                return
            if task['state'] in ('cancelling', 'pausing'):
                value = {name: value[name] for name in ('job', 'completed', 'total', 'elapsed') if name in value}
            else:
                value = {**value, 'state': 'running'}
            task.update(value)
            if value.get('job'):
                self._set_work_task_lock('准备任务 · 正在运行', value['job'])
            was_registered = registered
            register_job()
            self.preparationTaskChanged.emit()
            if registered and not was_registered and self.state.route == 'results' and not self._exit_when_idle:
                self.refreshTasks()

        def finish(value, error):
            self._clear_work_task_lock()
            if task['id'] != key:
                return
            if error is not None:
                from vwa.app.vwa_io import PausedError
                state = 'paused' if isinstance(error, PausedError) else ('cancelled' if isinstance(error, InterruptedError) else 'failed')
                value = {'state': state, 'message': str(error)[:1600]}
            task.update(value)
            task['can_retry'] = bool(task['job'] and task['state'] in ('failed', 'cancelled', 'paused', 'partial', 'interrupted'))
            register_job()
            self.preparationTaskChanged.emit()
            if not self._exit_when_idle and self.state.route == 'results':
                self.refreshTasks()

        def outcome(value):
            state = value.get('state')
            return ('succeeded' if state == 'done' else state or 'failed', value.get('message', ''))

        started = self._work.start('preparation', lambda stop, send, pause: _run_preparation(
            draft, existing, retry_cpu, stop, send, pause=pause, reuse_job=reuse_job, reprocess=reprocess), finish, progress,
            label='正在准备任务…', outcome=outcome, supports_pause=True)
        if not started:
            self._clear_work_task_lock()

    @Slot()
    def pausePreparation(self):
        if self.preparationBusy and self.state.preparation_task['state'] == 'running':
            self.state.preparation_task.update(state='pausing', message='正在等待安全断点并暂停，已完成的中间步骤会保留。')
            self._work.pause()
            self.preparationTaskChanged.emit()

    @Slot()
    def cancelPreparation(self):
        if self.preparationBusy and self.state.preparation_task['state'] in ('running', 'pausing'):
            self.state.preparation_task.update(state='cancelling', message='正在取消，已完成的阶段会保留。')
            self._work.cancel()
            self.preparationTaskChanged.emit()

    @Slot()
    def viewPreparationResult(self):
        job = self.state.preparation_task['job']
        if not job:
            return
        self.state.focus_task(job)
        self.setTaskQuery('')
        if self.state.route == 'results':
            self._invalidate_task_safety(emit=False)
            self._schedule_task_safety()
            self.refreshTasks()
        else:
            self.navigate('results')

    def _update_rows(self):
        self._rows.replace_rows(self.state.component_browser_rows)
        self.componentCardsChanged.emit()
        self.selectionChanged.emit()
        self.componentTaskPlanChanged.emit()

    def _component_draft_key(self):
        draft = self.state.draft
        fields = draft.fields
        return (draft.voice_mode, draft.separator_model, draft.roformer_device, fields['target'],
                fields['recognize_lyrics'], fields['language'], bool(fields['project_formats']))

    def _component_draft_changed(self):
        key = self._component_draft_key()
        if key == self._component_draft:
            return
        self._component_draft = key
        if self.state.rows:
            self._rows.replace_rows(self.state.component_browser_rows)
            self.componentCardsChanged.emit()
        self.componentTaskPlanChanged.emit()

    @Slot(str)
    def setQuery(self, query):
        selected = self.state.selected
        if self.state.set_query(query):
            self._rows.replace_rows(self.state.component_browser_rows)
            self.componentCardsChanged.emit()
            if self.state.selected is not selected:
                self.selectionChanged.emit()
            self.queryChanged.emit()

    @Slot(str)
    def selectComponent(self, component_id):
        if self.state.select(component_id):
            self.selectionChanged.emit()

    @Slot(str)
    def setRuntime(self, runtime):
        if not self.componentBusy and not self.loading and self.state.set_runtime(runtime):
            self._runtime_user_selected = True
            self.optionsChanged.emit()
            self.refresh()
    @Slot(str)
    def setOnnxPrecision(self, precision):
        if not self.componentBusy and not self.loading and self.state.set_onnx_precision(precision):
            self._precision_user_selected = True
            self.optionsChanged.emit()
            self.refresh()

    @Slot(str)
    def setDownloadSource(self, source):
        if self.componentBusy or self.loading:
            return
        try:
            if self.state.set_download_source(source, save=save_component_source_preferences):
                self.componentSourceChanged.emit()
        except OSError as exc:
            self._error(exc)
            self.componentSourceChanged.emit()

    @Slot()
    def useComponent(self):
        if not self.componentBusy and not self.loading and self.state.use_component():
            self.draftChanged.emit()
            self.navigationChanged.emit()

    @Slot()
    def useBuiltinComponent(self):
        if not self.componentBusy and not self.loading and self.state.use_builtin_component():
            self._update_draft(lambda: True, persist=True)
            self.navigationChanged.emit()

    @Slot()
    def refresh(self):
        if self.loading or self.state.active or self._closed:
            return
        first_catalog = not self.state.rows
        runtime = 'auto' if first_catalog and not self._runtime_user_selected else self.state.runtime
        precision = 'auto' if first_catalog and not self._precision_user_selected else self.state.onnx_precision
        disk_usage = self.state.route == 'components'
        self._notice = ''

        def finish(rows, error):
            if isinstance(error, InterruptedError):
                return
            self._component_catalog_error = error is not None
            if error is None:
                health = {row['id']: row.get('health', {}) for row in rows}
                target_runtime = health.get('roformer', {}).get('target_runtime', self.state.runtime)
                target_precision = health.get('roformer_onnx', {}).get('target_precision', self.state.onnx_precision)
                runtime_changed = self.state.set_runtime(target_runtime) if runtime == 'auto' else False
                precision_changed = self.state.set_onnx_precision(target_precision) if precision == 'auto' else False
                self.state.set_catalog(self.state.runtime, rows, onnx_precision=self.state.onnx_precision)
                self._catalog_has_disk_usage = disk_usage
                missing = self.state.component_plan['missingIds']
                if first_catalog and missing:
                    self.state.select(missing[0])
                if runtime_changed or precision_changed:
                    self.optionsChanged.emit()
            else:
                self.state.set_catalog(self.state.runtime, (), onnx_precision=self.state.onnx_precision)
                self.state.rows_runtime = None
                self._error(error)
            self._update_rows()
            if error is None and not disk_usage and self.state.route == 'components':
                self.refresh()

        self._catalog.start(
            'component-scan',
            lambda stop, _send: components.catalog(runtime, check=stop.is_set, onnx_precision=precision,
                                                    include_disk_usage=disk_usage),
            finish,
        )

    @Slot()
    def installSelected(self):
        self._start_component('install', force=self.state.selected.get('status') == 'ready')

    @Slot()
    def verifySelected(self):
        self._start_component('verify')

    def _start_component(self, action, *, force=False, source=None):
        if self.componentBusy or self.loading or self._closed:
            return
        request = self.state.begin(action, force=force)
        if request is None:
            return
        if source is not None:
            from dataclasses import replace
            request = replace(request, source=source)
            self.state.active = request
        self._notice = ''

        latest_phase = 'verify' if action == 'verify' else 'download'
        known_sources = {'auto', *(value for _, value in self.state.source_options)}

        def progress(value):
            nonlocal latest_phase
            latest_phase = phase(value.get('phase')) or latest_phase
            if self.state.progress(value['operation_id'], value['done'], value['total'], value['message']):
                self.componentWorkChanged.emit()

        def finish(value, error):
            if error is not None:
                status = 'cancelled' if isinstance(error, InterruptedError) else 'failed'
                message = str(error)[:1600]
                value = status, message, {'state': status, 'errors': [{'message': message}]} if status == 'failed' else None
            status, message, report = value
            key = self._component_check_key(request.component_id, request.runtime, request.precision)
            if status == 'failed':
                explicit = 'checksum' if report and report.get('state') == 'corrupt' else ''
                fields = failure_fields(error, raw=message, code=explicit)
                diagnostic = {'action': action, 'phase': latest_phase, 'code': fields['code']}
                if action == 'install' and request.source in known_sources:
                    diagnostic['requested_source'] = request.source
                diagnostic.update((name, fields[name]) for name in ('http', 'winerror', 'errno') if name in fields)
                self._component_failures[key] = diagnostic
            elif status == 'succeeded':
                self._component_failures.pop(key, None)
            if request.action == 'verify' and report is not None:
                self._component_checks[key] = {**components.verification_summary(report), 'message': message}
            elif request.action == 'install':
                self._component_checks.pop(key, None)
                self._sources.invalidate_component_check()
            self.state.complete(request.operation_id, status, message)
            self.componentCardsChanged.emit()
            self.selectionChanged.emit()
            if not self._exit_when_idle:
                self.refresh()

        started = self._component_work.start('component', lambda stop, send: _component_result(request, stop, send), finish, progress,
                         label='正在准备组件…', facts={'component': request.component_id, 'runtime': request.runtime
                             if request.component_id == 'roformer' else '', 'action': request.action,
                             'source': request.source if request.action == 'install' else ''},
                         outcome=lambda value: value[:2])
        if not started:
            self.state.complete(request.operation_id, 'failed', '已有正在执行的组件操作，请稍候。')
            self.componentWorkChanged.emit()

    @Slot()
    def cancelOperation(self):
        if self.state.cancel():
            self._component_work.cancel()
            self.componentWorkChanged.emit()

    def _task_rows(self):
        selected_filter = self._task_state_filter
        states = {'done': ('done', 'completed'), 'pending': _PENDING_TASK_STATES,
                  'failed': ('failed',), 'running': ('running',)}.get(selected_filter)
        return self.state.find_tasks(self._task_sort, states)

    def _update_task_list(self):
        self._tasks.replace_rows(self._task_rows())
        self.taskListChanged.emit()

    @Slot()
    def refreshTasks(self):
        if self._closed:
            return
        if self._read.kind:
            self._rescan = True
            return

        def finish(rows, error):
            rescan, self._rescan = self._rescan, False
            if error is not None:
                if not isinstance(error, InterruptedError):
                    self._error(error)
                return
            self.state.set_task_rows(rows)
            visible_ids = {row['jobId'] for row in rows}
            if self.state.handoff and self.state.handoff['jobId'] not in visible_ids:
                self.state.handoff = {}
            if self.state.selected_task_id not in visible_ids:
                self.state.focus_task(rows[0]['jobId'] if rows else '')
            self._update_task_list()
            self.taskChanged.emit()
            if self.state.selected_task_id:
                self._request_detail(self.state.selected_task_id)
            if rescan:
                self.refreshTasks()

        initial = not self.state.task_rows

        def work(stop, send):
            if initial:
                send(quick_results.cached_scan())
            return quick_results.scan(stop.is_set)

        def cached(rows):
            if rows and not self.state.task_rows:
                self.state.set_task_rows(rows)
                self._update_task_list()

        self._read.start('scan', work, finish, cached)

    @Slot(str)
    def setTaskQuery(self, query):
        if query != self.state.task_query:
            self.state.task_query = query
            self._update_task_list()

    @Slot(str)
    def setTaskStateFilter(self, value):
        value = str(value or 'all')
        if value not in _TASK_STATE_FILTERS:
            return
        if value != self._task_state_filter:
            self._task_state_filter = value
            self._update_task_list()

    @Slot(str)
    def setTaskSort(self, value):
        value = str(value or 'recent')
        if value not in _TASK_SORTS:
            return
        if value != self._task_sort:
            self._task_sort = value
            self._update_task_list()

    @Slot(str)
    def selectTask(self, job_id):
        if self.state.selected_task_id == job_id or not self.state.select_task(job_id):
            return
        self.taskChanged.emit()
        self._request_detail(job_id)

    def _request_detail(self, job_id):
        if self._details.kind:
            self._next_detail = job_id
            self._details.cancel()
            return

        def finish(value, error):
            self._detail_job_id = ''
            if error is None:
                self.state.set_task_detail(job_id, value)
            elif not isinstance(error, InterruptedError) and self.state.selected_task_id == job_id:
                self.state.set_task_detail(job_id, {})
                self._error(error)
            next_job, self._next_detail = self._next_detail, None
            if next_job is not None:
                self._request_detail(next_job)

        self._detail_job_id = job_id
        def work(stop, _send):
            return quick_results.detail(job_id, stop.is_set, include_history=True)

        if not self._details.start('detail', work, finish):
            self._detail_job_id = ''

    @Slot(str)
    def selectTaskArtifact(self, artifact_id):
        if self.route == 'results' and self.state.select_task_artifact(artifact_id):
            self.taskArtifactChanged.emit()

    @Slot()
    def runTaskPrimaryAction(self):
        if self._closed or self.route != 'results':
            return
        action = self.taskPrimaryAction
        if not action['enabled']:
            return
        kind = action['kind']
        if kind == 'progress':
            self.inspectTaskProgress(self.state.selected_task_id)
        elif kind == 'retry':
            self.resumeSelectedTask()
        elif kind == 'tuning':
            self._checked_artifact(action['artifactId'], route=kind, expected_action=action)
        elif kind in ('audio_mixdown', 'video_mixdown', 'publishing'):
            self._checked_artifact(None, route=kind, expected_action=action)
        elif kind == 'delivery':
            self._checked_artifact(None, expected_action=action)

    @Slot()
    def resumeSelectedTask(self):
        if self.state.task_detail.get('canResume'):
            self._start_preparation(self.state.selected_task_id)

    @Slot(str)
    def reprocessSelectedTask(self, expected_job):
        if (expected_job and expected_job == self.state.selected_task_id == self.state.task_detail.get('jobId')
                and self.state.task_detail.get('canReprocess')):
            self._start_preparation(reprocess=expected_job)

    @Slot(str)
    def inspectTaskProgress(self, expected_job):
        if not expected_job or expected_job != self.state.selected_task_id:
            return
        if self.preparationBusy and self.state.preparation_task['job'] == expected_job:
            self.navigate('processing')
            return
        if self.workBusy:
            return

        def work(stop, _send):
            return _preparation_style_result(_task_actions.inspect_task_progress_work(expected_job, stop))

        def finish(view, error):
            self._clear_work_task_lock()
            if self.state.selected_task_id != expected_job:
                return
            if error is not None:
                self._error(error)
                return
            self.state.preparation_task.update(id='', recovery_action='', recovery_title='', recovery_message='', log_tail='')
            self.state.preparation_task.update(view)
            self.state.preparation_task['can_retry'] = view['state'] in ('failed', 'cancelled', 'interrupted', 'partial')
            self.preparationTaskChanged.emit()
            self.navigate('processing')

        self._set_work_task_lock('任务进度 · 正在读取', expected_job)
        if not self._work.start('preparation-inspect', work, finish):
            self._clear_work_task_lock()

    @Slot()
    def refreshPreparationLog(self):
        task = self.state.preparation_task
        job, revision = task.get('job'), task.get('id')
        if not job or self._log_read.kind:
            return

        def finish(text, error):
            if isinstance(error, InterruptedError) or (task.get('id'), task.get('job')) != (revision, job):
                return
            task['log_tail'] = str(error) if error else text
            self.preparationTaskChanged.emit()

        def work(stop, _send):
            text = preparation.read_log_tail(quick_results.task_log(job))
            if stop.is_set():
                raise InterruptedError
            return text

        self._log_read.start('preparation-log', work, finish)

    @Slot()
    def openSelectedTaskFolder(self):
        job = self.state.selected_task_id
        if job and self.state.task_detail.get('jobId') == job and Path(job).is_dir():
            self._open_local(Path(job))

    @Slot()
    def openSelectedTaskLog(self):
        job = self.state.selected_task_id
        if not job or self.state.task_detail.get('jobId') != job:
            return
        try:
            self._open_local(quick_results.task_log(job))
        except (OSError, ValueError) as exc:
            self._error(exc)

    @Slot(str, QUrl)
    def registerSelectedTaskVideo(self, expected_job, url):
        job = self._mutation_job(expected_job, 'canRegisterVideo', '登记已有成品视频')
        if job is None:
            return
        if not url.isLocalFile():
            self._error(ValueError('只能登记本机视频文件。'))
            return
        source = url.toLocalFile()
        self._notice = '正在检查视频并关联到当前歌曲…'
        self.activityChanged.emit()

        def work(stop, _send):
            return quick_results.register_existing_video(job, source, check=stop.is_set)

        def finish(artifact_id, error):
            if isinstance(error, InterruptedError):
                return
            if error is not None:
                self._error(error)
                return
            self._notice = (
                f'已登记独立成品视频 {str(artifact_id)[:8]}…；未推断 Mixdown 或其他上游依赖。'
            )
            self.state.handoff = {}
            self.activityChanged.emit()
            self.refreshTasks()

        self._start_task_mutation('task-video-register', job, '正在检查视频并关联到当前歌曲…', work, finish)

    @Slot(str, str, QUrl)
    def registerSelectedTaskFile(self, expected_job, kind, url):
        capability = {'project': 'canRegisterProject', 'mixdown': 'canRegisterMixdown'}.get(kind)
        if not capability:
            self._error(ValueError('未知的工程登记类型。'))
            return
        job = self._mutation_job(expected_job, capability, '登记工程' if kind == 'project' else '登记 Mixdown')
        if job is None:
            return
        if url.isEmpty() or not url.isLocalFile():
            self._error(ValueError('只能登记本机工程或 Mixdown 文件。'))
            return
        detail = self.state.task_detail
        bindings = detail.get('bindings') if isinstance(detail.get('bindings'), dict) else {}
        binding = bindings.get(kind) if isinstance(bindings.get(kind), dict) else {}
        expected_id = str(binding.get('id') or '')
        expected_revision = str(binding.get('revision') or '')
        source = url.toLocalFile()
        label = '工程' if kind == 'project' else 'Mixdown'
        self._notice = f'正在检查 {label} 并关联到当前歌曲…'
        self.activityChanged.emit()

        def work(stop, _send):
            return quick_results.register_external(
                job, kind, source, expected_binding_id=expected_id,
                expected_binding_revision=expected_revision, check=stop.is_set)

        def finish(artifact_id, error):
            if isinstance(error, InterruptedError):
                return
            if error is not None:
                self._error(error)
                return
            self._notice = (
                f'已登记并核验 {label} {str(artifact_id)[:8]}…；原文件仍保留在原位置，'
                '并已记录当前上游修订。'
            )
            self.state.handoff = {}
            self.activityChanged.emit()
            self.refreshTasks()

        self._start_task_mutation('task-artifact-register', job, f'正在检查 {label} 并关联到当前歌曲…', work, finish)

    @Slot(str, str, str, str)
    def unlinkSelectedTaskBinding(self, expected_job, kind, expected_binding_id,
                                  expected_binding_revision):
        capability = {
            'project': 'canUnbindProject', 'mixdown': 'canUnbindMixdown',
            'video': 'canUnbindVideo',
        }.get(kind)
        if not capability:
            self._error(ValueError('未知的人工登记类型。'))
            return
        job = self._mutation_job(expected_job, capability, '取消人工登记')
        if job is None:
            return
        detail = self.state.task_detail
        bindings = detail.get('bindings') if isinstance(detail.get('bindings'), dict) else {}
        binding = bindings.get(kind) if isinstance(bindings.get(kind), dict) else {}
        if (not expected_binding_id or str(binding.get('id') or '') != expected_binding_id
                or str(binding.get('revision') or '') != expected_binding_revision):
            self._error(ValueError('任务的人工登记已变化，请重新核对后再取消。'))
            return
        had_publication = bool(detail.get('hasPublication'))
        self._notice = '正在移除文件关联…'
        self.activityChanged.emit()

        def work(stop, _send):
            return quick_results.unlink_external(
                job, kind, expected_binding_id=expected_binding_id,
                expected_binding_revision=expected_binding_revision, check=stop.is_set)

        def finish(artifact_id, error):
            if isinstance(error, InterruptedError):
                return
            if error is not None:
                self._error(error)
                return
            self._notice = (
                f'已取消人工登记 {str(artifact_id)[:8]}…；外部文件未被删除或修改。'
                + (' 成品视频对应的发布关联也已取消。' if kind == 'video' and had_publication else '')
            )
            self.state.handoff = {}
            self.activityChanged.emit()
            self.refreshTasks()

        self._start_task_mutation('task-artifact-unlink', job, '正在移除文件关联…', work, finish)

    @Slot(str, str)
    def rebuildSelectedTaskArtifacts(self, expected_job, expected_index_revision):
        job = self._mutation_job(expected_job, 'canRebuildArtifacts', '重建文件清单')
        if job is None:
            return
        detail = self.state.task_detail
        if str(detail.get('artifactIndexRevision') or '') != expected_index_revision:
            self._error(ValueError('任务文件清单已变化，请重新打开确认后再重建。'))
            return
        self._notice = '正在重新检查工程文件…'
        self.activityChanged.emit()

        def work(stop, _send):
            return quick_results.rebuild_artifacts(
                job, expected_index_revision=expected_index_revision, check=stop.is_set)

        def finish(backup, error):
            if isinstance(error, InterruptedError):
                return
            if error is not None:
                self._error(error)
                return
            suffix = ('；旧清单已备份为 ' + Path(backup).name) if backup else ''
            self._notice = '已重新检查工程文件' + suffix + '。外部文件未被修改。'
            self.state.handoff = {}
            self.activityChanged.emit()
            self.refreshTasks()

        self._start_task_mutation('task-artifact-rebuild', job, '正在重新检查工程文件…', work, finish)

    @Slot(str)
    def openArtifact(self, artifact_id):
        self._checked_artifact(artifact_id)

    @Slot(str)
    def tuneArtifact(self, artifact_id):
        self._checked_artifact(artifact_id, route='tuning')

    @Slot(str)
    def reviewTaskNotes(self, expected_job):
        if expected_job == self.state.selected_task_id:
            target = self.state.task_detail.get('preparationDiagnostics', {}).get('reviewArtifactId')
            if target:
                self._checked_artifact(target, route='tuning', open_review=True)

    @Slot()
    def mixTaskStems(self):
        self._checked_artifact(None, route='audio_mixdown')

    @Slot()
    def composeTaskVideo(self):
        self._checked_artifact(None, route='video_mixdown')

    @Slot()
    def prepareTaskPublication(self):
        self._checked_artifact(None, route='publishing')

    @Slot()
    def dispatchTaskHandoff(self):
        detail = self.state.task_detail
        if detail.get('canDispatch'):
            route = {'mixdown_ready': 'video_mixdown', 'video_ready': 'publishing',
                     'awaiting_upload': 'publishing', 'awaiting_publish': 'publishing'}.get(detail.get('handoff'))
            self._checked_artifact(None, route=route if route in detail.get('studioTargets', {}) else None)

    def _accept_media(self, route, job, rows):
        if not rows or not self._delivery.accept_handoff(route, job, rows):
            return False
        self.navigate(route, skip_song_apply=True)
        return True

    def open_registered_mix(self, job, artifact_id, path, sha256):
        if self.handoffBusy or not job or not artifact_id or self._job_is_mutating(job):
            return

        def work(stop, _send):
            detail = quick_results.detail(job, stop.is_set)
            by_id = {row['id']: row for row in detail['artifacts'] if row['available']}
            rows = [by_id[key] for key in detail['studioTargets'].get('video_mixdown', ()) if key in by_id]
            if not rows or (rows[0]['id'], rows[0]['path'], rows[0]['sha256']) != (artifact_id, path, sha256):
                raise ValueError('登记的混音已变更，请在任务与结果中重新核对。')
            return rows

        def finish(rows, error):
            self._clear_handoff_task_lock()
            if self._exit_when_idle or isinstance(error, InterruptedError):
                return
            if error:
                self._error(error)
            else:
                self._accept_media('video_mixdown', job, rows)

        self._set_handoff_task_lock('任务产物 · 正在核验', job)
        if not self._handoff_work.start('artifact-check', work, finish):
            self._clear_handoff_task_lock()

    def _hold_tuning_handoff_lock(self, job):
        """Keep a handoff lock until Tuning exposes the same loaded task."""
        if not self._handoff_task_lock or self._closed:
            self._clear_handoff_task_lock()
            return
        try:
            loaded = str(getattr(self._tuning, 'job', '') or '') == str(job)
        except (RuntimeError, TypeError, ValueError):
            loaded = False
        if loaded or self._tuning_work.kind not in ('tuning-loading', 'tuning-load'):
            self._clear_handoff_task_lock()
            return
        QTimer.singleShot(100, lambda: self._hold_tuning_handoff_lock(job))
    def _open_chorus_mixdown(self, payload):
        """Receive same-origin stems from the Pitch & Timing workbench and open Simple Mixdown."""
        chorus = self._chorus
        vocal = next((track.path for track in chorus.project.tracks if track.role == 'vocal'), None)
        job = self.songs.existing_song_for(chorus._path or vocal)
        self.navigate('audio_mixdown', skip_song_apply=True)
        self._mixdown.accept_chorus_handoff(payload, job=job)

    @Slot(str, str)
    def open_independent_mix(self, path, sha256):
        """Send one verified standalone WAV to Video without claiming a task."""
        if self.handoffBusy:
            return
        try:
            candidate, expected = _task_actions.validate_independent_mix_candidate(
                path, sha256, self._delivery.view,
            )
        except (OSError, TypeError, ValueError) as error:
            self._error(error)
            return

        def work(stop, _send):
            return _task_actions.verify_independent_mix_work(candidate, expected, stop)

        def finish(verified, error):
            if self._exit_when_idle or isinstance(error, InterruptedError):
                return
            if error is not None:
                self._error(error)
                return
            try:
                target = _task_actions.validate_independent_mix_commit(verified, self._delivery.view)
                self._delivery.pick('mix_audio_path', QUrl.fromLocalFile(str(target)))
                selected = str(self._delivery.view.get('mix_audio_path') or '')
                if not selected or Path(selected).expanduser().resolve() != target:
                    raise ValueError('未能把混音文件带入交付页。')
            except (OSError, TypeError, ValueError) as failure:
                self._error(failure)
                return
            self.navigate('video_mixdown', skip_song_apply=True)

        self._handoff_work.start('mixdown-handoff', work, finish)

    def _checked_artifact(self, artifact_id, *, route=None, expected_action=None, open_review=False):
        job = self.state.selected_task_id
        if self.handoffBusy or not job or self.route != 'results' or self._job_is_mutating(job):
            return
        shown = self.state.task_detail
        shown_rows = {row['id']: row for row in shown.get('artifacts', ())}
        wanted = _task_actions.wanted_artifact_ids(shown, artifact_id, route)
        expected = [artifact_identity(shown_rows[key]) for key in wanted
                    if key in shown_rows and shown_rows[key]['available']]
        if not expected or len(expected) != len(wanted):
            return

        def finish(detail, error):
            if route != 'tuning':
                self._clear_handoff_task_lock()
            if self._exit_when_idle or isinstance(error, InterruptedError):
                self._clear_handoff_task_lock()
                return
            if error is not None:
                self._clear_handoff_task_lock()
                self._error(error)
                return
            if self.state.selected_task_id != job or self.route != 'results':
                self._clear_handoff_task_lock()
                return
            self.state.set_task_detail(job, detail)
            self.taskChanged.emit()
            try:
                plan = _task_actions.resolve_checked_artifact_plan(
                    shown, detail, job, artifact_id, route, expected, expected_action,
                )
                if open_review and detail['preparationDiagnostics']['reviewArtifactId'] != artifact_id:
                    raise ValueError('当前交付已变化，请核对后再继续。')
            except (OSError, ValueError) as failure:
                self._clear_handoff_task_lock()
                self._error(failure)
                return
            kind = plan['action']
            if kind == 'tuning':
                row = plan['row']
                if not quick_results.is_tuning_project(row):
                    self._clear_handoff_task_lock()
                    self._error(ValueError('请选择调音工作台支持且已核验的工程。'))
                    return
                if open_review:
                    self.setTuningTab(0)
                self.navigate('tuning', skip_song_apply=True)
                if open_review:
                    self._tuning.accept_task(job, row, openReview=True)
                else:
                    self._tuning.accept_task(job, row)
                self._hold_tuning_handoff_lock(job)
            elif kind == 'open_local':
                self._open_local(plan['path'])
            elif kind == 'accept_media':
                self._accept_media(plan['route'], job, plan['rows'])
            elif kind == 'audio_mixdown':
                self.navigate('audio_mixdown', skip_song_apply=True)
                self._mixdown.accept_task(job, plan['rows'])
            elif kind == 'dispatch':
                row = plan['row']
                self.state.handoff = plan['handoff']
                self.taskChanged.emit()
                if plan['handoff_kind'] == 'awaiting_tuning' and quick_results.is_tuning_project(row):
                    self._set_handoff_task_lock('调音工程 · 正在载入', job)
                    self.navigate('tuning', skip_song_apply=True)
                    self._tuning.accept_task(job, row)
                    self._hold_tuning_handoff_lock(job)
                elif plan['handoff_kind'] == 'audio_ready':
                    self.navigate('audio_mixdown', skip_song_apply=True)
                    self._mixdown.accept_task(job, plan['rows'])
                else:
                    self._open_local(plan['destination'])

        label = '调音工程 · 正在核验' if route == 'tuning' else '任务产物 · 正在核验'
        self._set_handoff_task_lock(label, job)
        def work(stop, _send):
            return quick_results.detail(job, stop.is_set, include_history=True)

        if not self._handoff_work.start('artifact-check', work, finish):
            self._clear_handoff_task_lock()

    def _open_local(self, path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(path))):
            self._error(ValueError('系统无法打开此文件或目录。'))

    @Slot(str)
    @Slot(str, str)
    def renameSelectedTask(self, name, expected_id=''):
        self._mutate_task('canRename', expected_id, lambda job: quick_results.rename(job, name), '重命名任务')

    @Slot(str)
    def deleteSelectedTask(self, expected_id):
        if expected_id:
            self._mutate_task('canDelete', expected_id, quick_results.delete, '删除任务')

    def _mutate_task(self, capability, expected_id, command, action):
        job = self._mutation_job(expected_id, capability, action)
        if job is None:
            return

        def finish(_value, error):
            if error is not None:
                self._error(error)
            if not self._exit_when_idle:
                self.refreshTasks()

        self._start_task_mutation('task-edit', job, action + '…', lambda _stop, _send: command(job), finish)

    def _open_converted_in_tuning(self, path_str):
        if self._closed or not path_str:
            return
        self.navigate('tuning', skip_song_apply=True)
        self._tuning.chooseProject(QUrl.fromLocalFile(str(path_str)))

    def _open_converted_in_chorus(self, path_str):
        if self._closed or not path_str:
            return
        self.navigate('chorus', skip_song_apply=True)
        self._chorus.importScore(QUrl.fromLocalFile(str(path_str)))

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
                if not tn._flush_draft():
                    ok = False
            except Exception:
                ok = False
        if (ch := self.loaded_panel('chorus')) is not None and ch.dirty:
            if not ch.saveProjectAuto():
                ok = False
        try:
            self._recovery.flush_all()
        except Exception:
            ok = False
        if (dlv := self.loaded_panel('delivery')) is not None:
            try:
                dlv.flush()
            except Exception:
                ok = False
        if notify:
            self.pushToast('已安全保存当前全部进度。' if ok else '部分进度保存时出现提示，请检查工作区状态。',
                           'ready' if ok else 'warning')
        return ok

    @Slot()
    def safeSaveAndClose(self):
        """Save all active workspace drafts/projects, cleanly stop running work, and exit."""
        self._save_all_and_flush(notify=False)
        self._exit_when_idle = True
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
            self.closeReady.emit()

    @Slot()
    def cancelPendingExit(self):
        """Clear sticky exit-when-idle intent after user cancels an exit confirmation."""
        self._exit_when_idle = False

    @Slot()
    def cancelAndClose(self):
        self._exit_when_idle = True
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
        from vwa.app.process_control import set_app_closing
        set_app_closing(True)
        self.audio_focus.close()
        self.piano_tone.stop()
        deadline = monotonic() + max(0.0, float(timeout))
        self._task_safety_timer.stop()
        self._route_refresh_timer.stop()
        self._operation_timer.stop()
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
