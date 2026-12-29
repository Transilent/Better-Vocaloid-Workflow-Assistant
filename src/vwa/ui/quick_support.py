"""Qt projection for settings, updates and the first-use tour."""

from pathlib import Path
import getpass
import logging
import platform
import shutil
import sys
import threading
from time import monotonic
from datetime import datetime, timezone

from PySide6.QtCore import QIODevice, QObject, Property, QSaveFile, QTimer, QUrl, Signal, Slot, qVersion
from PySide6.QtGui import QDesktopServices, QGuiApplication

from vwa.app import vwa_config as startup_preferences
from vwa.state import storage, mcp_setup_helper as mcp
from vwa.app import updater
from vwa.app.updater_errors import classify_update_error, format_update_error
from vwa import INSTALL_ROOT
from vwa.app.common import DATA_ROOT, DEFAULT_JOBS_ROOT, ROOT, environment_value, output_directory, registered_job_roots, resolve_component_path
from vwa.app.i18n import tr
from vwa.app.operation_diagnostics import (
    LOG_DIR, clock_text, export_diagnostic_bundle, issue_diagnostics, issue_note_problem,
    issue_package_bytes, journal_for, support_lines,
)
from vwa.ui.quick_work import DeferredPreferenceWrites, SHUTDOWN_TIMEOUT, WorkerLane, wait_for_lanes
from vwa.app.support_info import (
    QQ_GROUP,
    WEBSITE_URL,
    build_feedback_url,
    build_structured_failure_title,
    compact_os_tag,
    feedback_category_for_failure,
    infer_feedback_area,
    infer_feedback_host,
    normalize_feedback_backend,
)
from vwa.state.task_store import format_size
from vwa.app.vwa_paths import effective_data_root, strip_extended_prefix
from vwa.state.workspace_settings import SettingsState, load_update_recovery

MAX_PRESET_INSPECT_CHARS = 256 * 1024
_LOG = logging.getLogger(__name__)


def _existing_directory(value):
    try: path = Path(value)
    except (TypeError, ValueError): return None
    for c in (path, *path.parents):
        try:
            if c.is_dir(): return c
        except OSError: continue
    return None


def _new_preset_library():
    """Construct the shared library lazily; construction alone writes nothing."""
    from vwa.state.preset_store import PresetStore

    return PresetStore()


def _preset_preview(path, library=None):
    """Validate one selected preset without writing to the user library."""
    from vwa.tuning.preset_documents import decode_document, document_digest, read_regular_bytes

    source = Path(path)
    raw = read_regular_bytes(source)
    document = decode_document(raw, allow_builtin=True)
    metadata = document.get('metadata') if isinstance(document.get('metadata'), dict) else {}
    name = metadata.get('name')
    if not isinstance(name, str) or not name.strip():
        name = document['id']
    copy_required = document['id'].startswith('builtin.')
    comparison = tr('这是库中没有的版本，导入后会加入现有列表。')
    importable = True
    if copy_required:
        comparison = tr('这是内置预设。可以另存一份，原来的预设会保留。')
    elif library is not None:
        existing = next((row for row in library.snapshot()['entries']
                         if (row['id'], row['version']) == (document['id'], document['version'])), None)
        if existing is not None:
            old = library.get_document(document['id'], document['version'])
            affected = []
            if old.get('metadata') != document.get('metadata'):
                affected.append(tr('名称或标签'))
            if old.get('payload') != document.get('payload'):
                affected.append(tr('声音或处理设置'))
            if old.get('binding_slots') != document.get('binding_slots') or old.get('requires') != document.get('requires'):
                affected.append(tr('适用条件'))
            if affected:
                copy_required = True
                comparison = tr('本机已有同名同版本。差异：{0}。可另存一份，保留原预设。', '、'.join(affected))
            else:
                importable = False
                comparison = tr('本机已有相同内容。')
    return {
        'comparison': comparison,
        'importable': importable,
        'path': str(source),
        'source_name': source.name,
        'sha256': document_digest(raw),
        'id': document['id'],
        'version': document['version'],
        'type': document['type'],
        'name': name,
        'builtin': document['id'].startswith('builtin.'),
        'copy_required': copy_required,
        'bytes': len(raw),
    }


def _scan_storage(output_path=None, *, check=None):
    """Return the Widgets storage service's protected, disposable cache view."""
    rows = storage.candidates(include_protected=True, check=check)
    directory = _existing_directory(output_path or output_directory())
    free = shutil.disk_usage(directory).free if directory is not None else None
    return {
        'rows': [{
            'kind': str(row['kind']),
            'title': str(row['title']),
            'path': str(row['path']),
            'bytes': int(row['bytes']),
            'size': format_size(row['bytes']),
            'protected': str(row.get('protected', '')),
        } for row in rows],
        'free': free,
        'free_label': format_size(free) if free is not None else tr('输出盘不可用'),
    }


def _operation_label(kind):
    if kind == 'preparation':
        return '音乐处理'
    if kind == 'component':
        return '组件安装'
    if kind.startswith('tuning-'):
        return '调音'
    if kind.startswith('mixdown-'):
        return '简易混音'
    if kind.startswith('video-'):
        return '视频处理'
    if kind.startswith('publication-'):
        return '发布准备'
    if kind == 'artifact-check':
        return '任务文件核验'
    if kind.startswith('task-'):
        return '任务修改'
    if kind == 'storage-clean':
        return '缓存管理'
    if kind == 'update-download':
        return '更新下载'
    return '后台操作'


def _view_busy(controller):
    try:
        value = controller.view
        return bool(isinstance(value, dict) and value.get('busy'))
    except (AttributeError, RuntimeError, TypeError):
        return False


class QuickSupport(QObject):
    settingsChanged = Signal()
    registeredJobRootsChanged = Signal()
    startupChanged = Signal()
    workChanged = Signal()
    diagnosticsChanged = Signal()
    issueChanged = Signal()
    storageChanged = Signal()
    presetLibraryChanged = Signal()

    def __init__(self, owner, worker, sources):
        super().__init__(owner)
        self.owner = owner
        self.worker = worker
        self.journal = getattr(owner, 'journal', None) or journal_for()
        self._audio_focus = getattr(owner, 'audio_focus', None)
        self._mcp_lane = WorkerLane(self, 'vwa-mcp-check')
        self._mcp_result = {}
        self.audio_probe_lane = WorkerLane(self, 'vwa-audio-probe', journal=self.journal)
        if self._audio_focus is not None:
            self._audio_focus.register('settings_probe', self._stop_audio_probe)
        self.discovery = WorkerLane(self, 'vwa-update-discovery', journal=self.journal)
        self.silent_update_lane = WorkerLane(self, 'vwa-silent-update')
        self.storage_lane = WorkerLane(self, 'vwa-storage-management', journal=self.journal)
        self._roots_lane = WorkerLane(self, 'vwa-registered-roots')
        self._roots_revision = 0
        self._closed = False
        self.preset_lane = WorkerLane(self, 'vwa-preset-library', journal=self.journal)
        self.inspect_lane = WorkerLane(self, 'vwa-preset-inspect', journal=self.journal)
        self._diagnostic_lane = WorkerLane(self, 'vwa-diagnostic-reader')
        self.state = SettingsState(sources)
        self._appearance_writes = DeferredPreferenceWrites(
            self, startup_preferences.save_config_changes, self._error)
        self.state.restore_update_recovery(load_update_recovery(effective_data_root(ROOT)))
        self._registered_job_roots = None
        self.sources = sources
        self.version = updater.current_version()
        self._can_apply_updates = self.state.installed_quick_frontend()
        self.worker.changed.connect(self.workChanged)
        self.discovery.changed.connect(self.workChanged)
        self.storage_lane.changed.connect(self.workChanged)
        self.preset_lane.changed.connect(self.workChanged)
        self.inspect_lane.changed.connect(self.workChanged)
        self._auto_check = False
        self._silent_yield = threading.Event()
        self._pending_silent_release = None
        self._silent_resume_timer = QTimer(self)
        self._silent_resume_timer.setSingleShot(True)
        self._silent_resume_timer.setInterval(4000)
        self._silent_resume_timer.timeout.connect(self._try_resume_silent_download)
        if hasattr(owner, 'operationActivityChanged'):
            owner.operationActivityChanged.connect(self._on_owner_activity_changed)
        self._last_operation_names = ()
        self._monitor_active = False
        self._activity_timer = QTimer(self)
        self._activity_timer.setSingleShot(True)
        self._activity_timer.setInterval(60)
        self._activity_timer.timeout.connect(self._refresh_activity_now)
        self._restart_timer = QTimer(self)
        self._restart_timer.setInterval(1000)
        self._restart_timer.timeout.connect(self._tick_auto_restart)
        self._diagnostics = {'open': False, 'text': '', 'busy': False, 'message': '', 'bundlePath': ''}
        self._last_opened_url = ''
        from vwa.ui.quick_feedback import QuickFeedbackBridge
        self._feedback = QuickFeedbackBridge(self)
        self._issue_snapshot = None
        self._issue_bytes = b''
        self._issue_message = ''
        self._storage_view = {
            'busy': False,
            'scanned': False,
            'rows': [],
            'free': None,
            'free_label': '',
            'message': '点击“扫描占用”查看磁盘和可清理缓存。',
            'error': '',
            'freed': 0,
            'freed_label': '',
            'generation': 0,
        }
        self._preset_library = None
        self._preset_pending_import = None
        self._preset_request = None
        self._preset_view = {
            'busy': False,
            'loaded': False,
            'revision': None,
            'entries': [],
            'message': '正在读取本机预设库…',
            'error': '',
            'error_code': '',
            'conflict': False,
            'import_preview': {},
            'last_entry_key': '',
            'inspect_busy': False,
            'inspect_key': '',
            'inspect_text': '',
            'inspect_error': '',
        }

    @Property('QVariantMap', notify=settingsChanged)
    def settings(self):
        return dict(self.state.values)

    @Property('QVariantMap', notify=startupChanged)
    def startup(self):
        return self.state.startup_view

    @Property(str, constant=True)
    def qqGroup(self): return QQ_GROUP
    @Property(QObject, constant=True)
    def feedback(self): return self._feedback
    @Property(str, constant=True)
    def currentVersion(self): return self.version
    @Property(str, constant=True)
    def currentChannel(self): return self.state.installed_channel
    @Property(str, constant=True)
    def currentVersionDisplay(self):
        label = tr('内测版') if self.currentChannel == 'beta' else tr('正式版')
        return f'{self.version} · {label}'
    @Property(bool, constant=True)
    def canApplyProgramUpdates(self): return self._can_apply_updates
    @Property(bool, notify=workChanged)
    def workBusy(self): return bool(self._last_operation_names if self._monitor_active else self._active_operation_names())
    @Property('QStringList', notify=workChanged)
    def operationBlockers(self): return list(self._last_operation_names if self._monitor_active else self._active_operation_names())

    def _loaded_panel(self, name):
        lookup = getattr(self.owner, 'loaded_panel', None)
        return lookup(name) if lookup else getattr(self.owner, name, getattr(self.owner, '_' + name, None))

    def _active_operation_names(self):
        names = []
        seen = set()

        def add(name):
            label = str(name or '').strip()
            if label and label not in seen:
                seen.add(label)
                names.append(label)

        try:
            kind = str(self.owner.operationKind or '')
        except (AttributeError, RuntimeError, TypeError):
            kind = ''
        if kind:
            add(_operation_label(kind))
        for name in ('_work', '_component_work', '_handoff_work', '_update_work'):
            if (lane := getattr(self.owner, name, None)) is not None and lane.kind:
                add(_operation_label(lane.kind))
        try:
            if bool(self.owner.taskMutationBusy):
                add('任务修改')
        except (AttributeError, RuntimeError, TypeError):
            pass
        if self.storage_lane.kind:
            add('缓存管理')
        if self.preset_lane.kind or self.inspect_lane.kind:
            add('预设库')
        if self.discovery.kind:
            add('更新检查')
        try:
            if _view_busy(self._loaded_panel('tuning')):
                add('调音')
        except (AttributeError, RuntimeError, TypeError):
            pass
        try:
            mixdown = self._loaded_panel('mixdown')
            mixdown_view = mixdown.view
            if isinstance(mixdown_view, dict) and mixdown_view.get('busy'):
                add('简易混音')
            if isinstance(mixdown_view, dict) and (mixdown_view.get('playing') or mixdown_view.get('loading')): add('简易混音试听')
            preview = getattr(mixdown, '_preview', None)
            if preview is not None and (getattr(preview, 'play_intent', False) or not hasattr(preview, 'play_intent')): add('简易混音试听')
            preview_timer = getattr(mixdown, '_preview_timer', None)
            if getattr(mixdown, '_preview_pending', False) or (preview_timer is not None and preview_timer.isActive()): add('简易混音试听准备')
        except (AttributeError, RuntimeError, TypeError):
            pass
        try:
            chorus = self._loaded_panel('chorus')
            if chorus is not None and getattr(getattr(chorus, 'worker', None), 'kind', ''):
                add('修音工作台')
        except (AttributeError, RuntimeError, TypeError):
            pass
        try:
            converter = self._loaded_panel('converter')
            if converter is not None and getattr(getattr(converter, 'worker', None), 'kind', ''):
                add('工程互转')
        except (AttributeError, RuntimeError, TypeError):
            pass
        try:
            delivery = self._loaded_panel('delivery')
            if _view_busy(delivery) and str(delivery.worker.kind).startswith('delivery-'):
                add('交付')
        except (AttributeError, RuntimeError, TypeError):
            pass
        return tuple(names)

    @Slot()
    def refreshActivity(self):
        if not self._monitor_active and not self.state.auto_restart_active:
            return False
        if not self._activity_timer.isActive():
            self._activity_timer.start()
        return True

    @Slot(bool)
    def setMonitorActive(self, active):
        self._monitor_active = bool(active)
        if self._monitor_active: self._refresh_activity_now()
        else:
            self._activity_timer.stop()
            if self._last_operation_names: self._last_operation_names = (); self.workChanged.emit()
        return self._monitor_active

    def _refresh_activity_now(self):
        names = self._active_operation_names()
        if names != self._last_operation_names:
            self._last_operation_names = names
            self.workChanged.emit()
        return bool(names)

    @Slot()
    def refreshActivityNow(self):
        if not self._monitor_active and not self.state.auto_restart_active:
            return False
        return self._refresh_activity_now()

    def _launch_update_helper_and_close(self):
        if self.state.update_plan is None:
            self.state.invalidate_update_plan('更新计划已失效，请重新检查更新。')
            self.startupChanged.emit()
            return False
        if not self.state.installed_quick_frontend():
            self.state.invalidate_update_plan(
                '当前运行入口未声明为 Quick 官方更新目标，请重新检查更新或从发布页获取完整包。')
            self.startupChanged.emit()
            return False
        blockers = self._active_operation_names()
        if blockers:
            self.state.block_manual_restart(blockers)
            self.startupChanged.emit()
            return False
        if environment_value('VWA_TESTING') == '1':
            self.state.update.update(
                update_state='downloaded',
                message='测试模式已阻止重启与安装；更新计划保持不变。',
            )
            self.startupChanged.emit()
            return False
        try:
            updater.restart_to_apply(self.state.update_plan)
        except ValueError as exc:
            _LOG.warning('Update plan was invalidated before apply: %s', exc)
            self._restart_timer.stop()
            self.state.invalidate_update_plan('更新计划已失效，请重新检查更新。')
            self.startupChanged.emit()
            return False
        except OSError as exc:
            # The spawn/launch itself failed (e.g. transient AV lock); keep the valid plan for retry.
            _LOG.warning('Could not start the update helper; keeping the plan for retry: %s', exc)
            self._restart_timer.stop()
            self.state.update.update(
                update_state='downloaded',
                error_code='helper_launch_failed',
                message=format_update_error('helper_launch_failed', stage='apply'),
            )
            self.startupChanged.emit()
            return False
        self.owner.closeReady.emit()
        return True

    def _apply_restart_plan(self, *, from_auto_restart=False):
        if self.state.update_plan is None:
            self.state.invalidate_update_plan('更新计划已失效，请重新检查更新。')
            self.startupChanged.emit()
            return False
        if not self.state.installed_quick_frontend():
            self.state.invalidate_update_plan(
                '当前运行入口未声明为 Quick 官方更新目标，请重新检查更新或从发布页获取完整包。')
            self.startupChanged.emit()
            return False
        blockers = self._active_operation_names()
        if blockers:
            self.state.block_manual_restart(blockers)
            self.startupChanged.emit()
            return False
        if bool(getattr(self.owner, 'chorusHasUnsavedChanges', False)):
            if from_auto_restart:
                self.state.defer_auto_restart('和声工程有未保存修改，已暂缓自动重启安装。')
                self.startupChanged.emit()
                return False
            self.owner._pending_update_apply = True
            self.state.update.update(
                update_state='downloaded',
                message='请先确认是否保存未保存的和声工程修改，再重启安装更新。',
            )
            self.startupChanged.emit()
            if hasattr(self.owner, 'updateExitNeedsDecision'):
                self.owner.updateExitNeedsDecision.emit()
            return False
        save_flush = getattr(self.owner, '_save_all_and_flush', None)
        if callable(save_flush) and save_flush(notify=False) is False:
            self.state.update.update(
                update_state='downloaded',
                message='保存当前草稿失败，已暂停重启安装；请检查磁盘空间或文件权限后重试。',
            )
            self.startupChanged.emit()
            return False
        return QuickSupport._launch_update_helper_and_close(self)

    def _finalize_pending_update_apply(self):
        self.owner._pending_update_apply = False
        return QuickSupport._launch_update_helper_and_close(self)

    def _tick_auto_restart(self):
        if not self.state.auto_restart_active:
            self._restart_timer.stop()
            return False
        names = self._active_operation_names()
        if names != self._last_operation_names:
            self._last_operation_names = names
            self.workChanged.emit()
        apply_now = self.state.tick_auto_restart(names)
        self.startupChanged.emit()
        if self.state.auto_restart_active:
            return False
        self._restart_timer.stop()
        if apply_now:
            self._apply_restart_plan(from_auto_restart=True)
        return apply_now

    @Property('QVariantMap', notify=diagnosticsChanged)
    def diagnostics(self):
        return dict(self._diagnostics)

    @Property('QVariantMap', notify=storageChanged)
    def storage(self):
        return dict(self._storage_view)

    @Property('QVariantMap', notify=presetLibraryChanged)
    def presetLibrary(self):
        return dict(self._preset_view)

    @Property('QVariantList', constant=True)
    def downloadSources(self):
        return [{'label': tr(label), 'value': value} for label, value in self.sources]

    @Slot(str, result=str)
    def text(self, source):
        return tr(source)

    def _error(self, error):
        self.state.update.update(update_state='failed', message=str(error)[:1600])
        self.startupChanged.emit()

    def _update_error(self, error, *, stage=''):
        code = classify_update_error(error)
        rolled_back = bool(getattr(error, 'rolled_back', False))
        version = str(self.state.release.get('version') or self.state.pending_version or '')
        _LOG.warning('Updater %s failed (code=%s rolled_back=%s): %s', stage or 'op', code, rolled_back, error)
        self.state.update.update(
            update_state='failed',
            error_code=code,
            message=format_update_error(code, rolled_back=rolled_back, version=version, stage=stage),
        )
        self.startupChanged.emit()

    def _storage_failed(self, error, prefix):
        self._storage_view.update(
            busy=False,
            message='',
            error=prefix + str(error)[:1600],
        )
        self.storageChanged.emit()

    @Slot()
    def refreshStorage(self):
        if self.storage_lane.kind:
            return
        self._storage_view.update(
            busy=True,
            message='正在扫描磁盘和可清理缓存…',
            error='',
            freed=0,
            freed_label='',
        )
        self.storageChanged.emit()
        output_path = str(self.state.values.get('output_directory', '') or '')

        def work(stop, _send):
            value = _scan_storage(output_path, check=stop.is_set)
            if stop.is_set():
                raise InterruptedError
            return value

        if not self.storage_lane.start('storage-scan', work, self._storage_scanned):
            self._storage_failed(ValueError('缓存扫描已在运行。'), '扫描未开始：')

    def _storage_scanned(self, value, error):
        if isinstance(error, InterruptedError):
            self._storage_view.update(busy=False, message='扫描已取消。')
            self.storageChanged.emit()
            return
        if error is not None:
            self._storage_failed(error, '扫描未完成：')
            return
        try:
            rows = [dict(row) for row in value['rows']]
            generation = int(self._storage_view.get('generation', 0)) + 1
            self._storage_view.update(
                busy=False,
                scanned=True,
                rows=rows,
                free=value.get('free'),
                free_label=str(value.get('free_label', '')),
                message=f'扫描完成：{len(rows)} 项；其中 {sum(bool(row.get("protected")) for row in rows)} 项正在使用，不能清理。',
                error='',
                generation=generation,
            )
        except (KeyError, TypeError, ValueError) as exc:
            self._storage_failed(exc, '缓存列表无效：')
            return
        self.storageChanged.emit()

    @Slot('QVariantList')
    def cleanStorage(self, paths):
        if self.storage_lane.kind:
            return
        if self.worker.kind:
            self._storage_failed(ValueError('请等待当前工作区任务完成。'), '清理未开始：')
            return
        selected = []
        seen = set()
        for value in list(paths or []):
            text = str(value).strip()
            if text and text not in seen:
                seen.add(text)
                selected.append(text)
        if not selected:
            self._storage_view.update(error='请先选择可清理缓存。')
            self.storageChanged.emit()
            return
        self._storage_view.update(
            busy=True,
            message=f'正在清理 {len(selected)} 项；会再次核验引用与运行状态…',
            error='',
            freed=0,
            freed_label='',
        )
        self.storageChanged.emit()

        def work(stop, _send):
            if stop.is_set():
                raise InterruptedError
            return storage.clean(selected)

        if not self.worker.start('storage-clean', work, self._storage_cleaned):
            self._storage_failed(ValueError('缓存清理已在运行。'), '清理未开始：')

    def _storage_cleaned(self, value, error):
        if isinstance(error, InterruptedError):
            self._storage_view.update(busy=False, message='清理已取消。')
            self.storageChanged.emit()
            return
        if error is not None:
            self._storage_failed(error, '清理未完成：')
            return
        freed = int(value or 0)
        generation = int(self._storage_view.get('generation', 0)) + 1
        self._storage_view.update(
            busy=False,
            scanned=False,
            rows=[],
            free=None,
            free_label='',
            freed=freed,
            freed_label=format_size(freed),
            message=f'清理完成，释放 {format_size(freed)}。可再次扫描核对剩余占用。',
            error='',
            generation=generation,
        )
        self.storageChanged.emit()

    def _library(self):
        if self._preset_library is None:
            self._preset_library = _new_preset_library()
        return self._preset_library

    @staticmethod
    def _entry_key(entry):
        if not isinstance(entry, dict):
            return ''
        return f"{entry.get('id', '')}|{entry.get('version', '')}"

    @staticmethod
    def _error_code(error):
        return str(getattr(error, 'code', '') or '')

    def _preset_error_parts(self, error):
        code = self._error_code(error)
        text = str(error)[:1600] or '预设库操作未完成。'
        if code:
            text += f' · {code}'
        if code == 'preset_version_conflict':
            text += '\n同一 ID 与版本已有不同内容；本机已有预设和导入文件均未覆盖。可关闭，或明确创建独立副本后重试。'
        elif code in ('library_stale', 'library_busy'):
            text += '\n预设库状态已变化或正被占用；列表需要刷新后再决定。'
        elif code == 'file_changed':
            text += '\n预览后文件内容发生变化；请重新选择并预览。'
        return code, text

    def _set_preset_error(self, error):
        code, text = self._preset_error_parts(error)
        self._preset_view.update(
            busy=False,
            error=text,
            error_code=code,
            conflict=code == 'preset_version_conflict',
        )
        self.presetLibraryChanged.emit()

    @Slot()
    def refreshPresetLibrary(self):
        if self.preset_lane.kind:
            return
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return
        self._preset_view.update(
            busy=True,
            message='正在读取本机预设库…',
            error='',
            error_code='',
            conflict=False,
            inspect_busy=False,
            inspect_key='',
            inspect_text='',
            inspect_error='',
        )
        self.presetLibraryChanged.emit()
        if not self.preset_lane.start(
                'preset-refresh', lambda _stop, _send: library.snapshot(), self._preset_refreshed,
                route=self._preset_route()):
            self._set_preset_error(ValueError('预设库正在执行其他操作。'))

    @Slot(str, str, result=bool)
    def inspectPreset(self, identifier, version):
        if self.inspect_lane.kind:
            return False
        if not self._preset_view.get('loaded'):
            self._set_preset_error(ValueError('请先载入预设库。'))
            return False
        key = f'{identifier}|{version}'
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return False
        self._preset_view.update(
            inspect_busy=True,
            inspect_key=key,
            inspect_text='',
            inspect_error='',
        )
        self.presetLibraryChanged.emit()

        def work(_stop, _send):
            snapshot = library.get_snapshot(identifier, version)
            raw = snapshot.get('raw')
            if not isinstance(raw, bytes):
                raise ValueError('预设文档内容不可用。')
            text = raw.decode('utf-8-sig')
            return {'key': key, 'text': text[:MAX_PRESET_INSPECT_CHARS],
                    'truncated': len(text) > MAX_PRESET_INSPECT_CHARS, 'bytes': len(raw)}

        def finish(value, error):
            if error is not None:
                self._preset_view.update(
                    inspect_busy=False,
                    inspect_error='无法读取预设内容：' + str(error)[:1600],
                )
            else:
                self._preset_view.update(
                    inspect_busy=False,
                    inspect_key=str(value.get('key') or key),
                    inspect_text=str(value.get('text') or ''),
                    inspect_error=('内容超过查看上限，仅显示前 256 KiB 字符。'
                                   if value.get('truncated') else ''),
                )
            self.presetLibraryChanged.emit()

        if not self.inspect_lane.start('preset-inspect', work, finish, route=self._preset_route()):
            self._preset_view.update(inspect_busy=False, inspect_error='预设查看已在运行。')
            self.presetLibraryChanged.emit()
            return False
        return True

    def _preset_route(self):
        return 'tuning' if getattr(self.parent(), 'route', '') == 'tuning' else ''

    def _preset_refreshed(self, snapshot, error):
        if error is not None:
            self._set_preset_error(error)
            return
        try:
            entries = [dict(entry) for entry in snapshot.get('entries', [])]
            revision = snapshot.get('revision')
        except (AttributeError, TypeError, ValueError) as exc:
            self._set_preset_error(exc)
            return
        self._preset_view.update(
            busy=False,
            loaded=True,
            revision=revision,
            entries=entries,
            message=tr('已载入 {0} 个预设。', len(entries)),
            error='',
            error_code='',
            conflict=False,
            inspect_busy=False,
            inspect_key='',
            inspect_text='',
            inspect_error='',
        )
        self.presetLibraryChanged.emit()

    def _start_preset(self, kind, operation, success):
        if self.preset_lane.kind:
            return False
        if not self._preset_view.get('loaded'):
            self._set_preset_error(ValueError('请先载入预设库。'))
            return False
        revision = self._preset_view.get('revision')
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return False
        self._preset_request = {'kind': kind, 'success': success}
        self._preset_view.update(
            busy=True,
            message='正在执行预设库操作…',
            error='',
            error_code='',
            conflict=False,
        )
        self.presetLibraryChanged.emit()

        def work(_stop, _send):
            result = operation(library, revision)
            return {'result': result, 'snapshot': library.snapshot()}

        if not self.preset_lane.start(kind, work, self._preset_finished, route=self._preset_route()):
            self._preset_request = None
            self._set_preset_error(ValueError('预设库正在执行其他操作。'))
            return False
        return True

    def _preset_finished(self, value, error):
        request = self._preset_request or {}
        self._preset_request = None
        if error is not None:
            code = self._error_code(error)
            keep_import = (
                request.get('kind') == 'import'
                and code in ('preset_version_conflict', 'library_stale', 'library_busy')
            )
            if not keep_import:
                self._preset_pending_import = None
                self._preset_view['import_preview'] = {}
            self._set_preset_error(error)
            return
        try:
            result = value.get('result') if isinstance(value, dict) else {}
            snapshot = value['snapshot']
            entries = [dict(entry) for entry in snapshot.get('entries', [])]
            revision = snapshot.get('revision')
            result = result if isinstance(result, dict) else {}
            entry = result.get('entry') if isinstance(result.get('entry'), dict) else {}
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            self._set_preset_error(exc)
            return
        kind = request.get('kind', '')
        success = str(request.get('success', '预设库已更新。'))
        name = str(entry.get('name', '') or '')
        if kind == 'import':
            if result.get('copied'):
                success = f'已作为独立本机副本附加：{name}'
            elif result.get('already_present'):
                success = f'同一预设版本已存在，未重复写入：{name}'
            else:
                success = f'已附加到本机预设库：{name}'
        elif kind == 'copy':
            success = f'已复制为本机预设：{name}'
        elif kind == 'rename':
            success = f'本机别名已更新：{name}'
        elif kind == 'favorite':
            success = ('已收藏：' if entry.get('favorite') else '已取消收藏：') + name
        self._preset_pending_import = None
        self._preset_view.update(
            busy=False,
            loaded=True,
            revision=revision,
            entries=entries,
            message=success,
            error='',
            error_code='',
            conflict=False,
            import_preview={},
            last_entry_key=self._entry_key(entry),
            inspect_busy=False,
            inspect_key='',
            inspect_text='',
            inspect_error='',
        )
        self.presetLibraryChanged.emit()

    @Slot(QUrl, result=bool)
    def previewPresetImport(self, url):
        if self.preset_lane.kind:
            self._set_preset_error(ValueError('请等待当前预设库操作结束。'))
            return False
        if not url.isLocalFile():
            self._set_preset_error(ValueError('请选择本机预设文件。'))
            return False
        try:
            preview = _preset_preview(url.toLocalFile(), self._library())
        except Exception as exc:
            self._preset_pending_import = None
            self._preset_view['import_preview'] = {}
            self._set_preset_error(exc)
            return False
        self._preset_pending_import = {
            'path': preview['path'],
            'sha256': preview['sha256'],
        }
        self._preset_view.update(
            import_preview=preview,
            message='导入预览已通过校验；尚未写入本机库。',
            error='',
            error_code='',
            conflict=False,
        )
        self.presetLibraryChanged.emit()
        return True

    @Slot()
    def cancelPresetImport(self):
        self._preset_pending_import = None
        self._preset_view['import_preview'] = {}
        self.presetLibraryChanged.emit()

    @Slot(bool, result=bool)
    def importPreset(self, asCopy=False):
        pending = self._preset_pending_import
        if not isinstance(pending, dict):
            self._set_preset_error(ValueError('没有待导入的预设预览。'))
            return False

        def operation(library, revision):
            return library.import_file(
                pending['path'],
                expected_revision=revision,
                expected_sha256=pending['sha256'],
                as_copy=bool(asCopy),
            )

        return self._start_preset('import', operation, '已附加到本机预设库。')

    @Slot(str, str, str, result=bool)
    def copyPreset(self, identifier, version, name):
        label = str(name).strip()
        if not label:
            self._set_preset_error(ValueError('副本名称不能为空。'))
            return False
        return self._start_preset(
            'copy',
            lambda library, revision: library.copy(
                identifier, version, name=label, expected_revision=revision),
            '已复制内置预设。',
        )

    @Slot(str, str, str, result=bool)
    def renamePreset(self, identifier, version, alias):
        label = str(alias).strip()
        return self._start_preset(
            'rename',
            lambda library, revision: library.rename(
                identifier, version, alias=label, expected_revision=revision),
            '本机别名已更新。',
        )

    @Slot(str, str, bool, result=bool)
    def setPresetFavorite(self, identifier, version, favorite):
        return self._start_preset(
            'favorite',
            lambda library, revision: library.set_favorite(
                identifier, version, favorite=bool(favorite), expected_revision=revision),
            '收藏状态已更新。',
        )

    @Slot(str, str, result=bool)
    def removePreset(self, identifier, version):
        return self._start_preset(
            'remove',
            lambda library, revision: library.delete(
                identifier, version, expected_revision=revision),
            '已从本机活动列表移除；不可变文件与上一索引仍保留。',
        )

    @Slot(str, str, QUrl, result=bool)
    def exportPreset(self, identifier, version, url):
        if self.preset_lane.kind:
            return False
        if not url.isLocalFile():
            self._set_preset_error(ValueError('请选择本机导出位置。'))
            return False
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return False
        destination = url.toLocalFile()
        self._preset_request = {'kind': 'export', 'success': '预设已导出。'}
        self._preset_view.update(
            busy=True,
            message='正在导出原始预设文件；不会覆盖已有文件…',
            error='',
            error_code='',
            conflict=False,
        )
        self.presetLibraryChanged.emit()
        if not self.preset_lane.start(
                'preset-export',
                lambda _stop, _send: library.export_file(identifier, version, destination),
                self._preset_exported):
            self._preset_request = None
            self._set_preset_error(ValueError('预设库正在执行其他操作。'))
            return False
        return True

    def _preset_exported(self, destination, error):
        self._preset_request = None
        if error is not None:
            self._set_preset_error(error)
            return
        self._preset_view.update(
            busy=False,
            message=f'已导出原始预设文件：{destination}',
            error='',
            error_code='',
            conflict=False,
        )
        self.presetLibraryChanged.emit()

    @Slot(result=bool)
    def recoverPresetLibrary(self):
        def operation(library, _revision):
            return library.recover_previous()

        # Recovery deliberately ignores the visible revision and requires an
        # explicit UI confirmation before reaching this slot.
        if self.preset_lane.kind:
            return False
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return False
        self._preset_request = {
            'kind': 'recover',
            'success': '已恢复上一份有效索引；预设未自动应用。',
        }
        self._preset_view.update(
            busy=True,
            message='正在恢复并重新核验上一索引…',
            error='',
            error_code='',
            conflict=False,
        )
        self.presetLibraryChanged.emit()

        def work(_stop, _send):
            result = operation(library, None)
            return {'result': result, 'snapshot': library.snapshot()}

        if not self.preset_lane.start('preset-recover', work, self._preset_finished):
            self._preset_request = None
            self._set_preset_error(ValueError('预设库正在执行其他操作。'))
            return False
        return True

    @Property(QObject, constant=True)
    def workspace(self):
        return self.owner

    @Slot()
    def openOutputDirectory(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(self.state.values['output_directory'])))

    @Slot()
    def testConnection(self):
        if self.discovery.kind:
            return
        from vwa.app.vwa_net import direct_urlopen
        source = str(self.state.values.get('download_source') or 'auto')

        def work(stop, _send):
            targets = (
                [('GitHub', 'https://github.com/')] if source == 'direct'
                else [('魔搭镜像', updater.MODELSCOPE_CHANNELS_URL)] if source == 'modelscope'
                else [('魔搭镜像', updater.MODELSCOPE_CHANNELS_URL), ('GitHub', 'https://github.com/')]
            )
            last_error = None
            for label, url in targets:
                if stop.is_set():
                    raise InterruptedError('Connection test cancelled')
                try:
                    with direct_urlopen(url, timeout=6, allow_system_proxy=True, public_download=True) as response:
                        response.read(1)
                    return label
                except OSError as exc:
                    last_error = exc
            raise last_error or OSError('无法连接到更新与模型服务器。')

        def finish(result, error):
            if isinstance(error, InterruptedError):
                return
            if error is None:
                self.owner.pushToast(tr('连接正常（{0} 可用）。', result), 'success')
            else:
                self.owner.pushToast('连接失败，请检查代理地址或切换下载源。', 'warning')

        self.discovery.start('connection-test', work, finish)

    @Slot()
    def testAudioOutput(self):
        if self.audio_probe_lane.kind or self._closed:
            return
        def work(stop, _send):
            from vwa.mixdown.audio_device_recovery import make_wasapi_output
            dll = resolve_component_path('components/native-audio/vwa_native_output.dll')
            if stop.is_set():
                raise InterruptedError('Audio probe cancelled')
            if not dll.is_file():
                import winsound
                winsound.PlaySound('SystemAsterisk', winsound.SND_ALIAS | winsound.SND_NODEFAULT)
                return
            import numpy as np
            time = np.arange(24000, dtype=np.float32) / 48000
            tone = (np.sin(880 * np.pi * time) * np.sin(2 * np.pi * time) ** 2 * .12).astype('float32')
            samples = np.column_stack((tone, tone))
            if stop.is_set():
                raise InterruptedError('Audio probe cancelled')
            with make_wasapi_output(dll, 48000, buffer_frames=32768) as output:
                output.seek(0, epoch=1)
                written = output.write(samples, epoch=1, start_frame=0)
                if written != len(samples):
                    raise RuntimeError(f'Audio probe accepted {written} of {len(samples)} frames')
                output.mark_end(len(samples), epoch=1)
                output.set_playing()
                if stop.wait(.55):
                    raise InterruptedError('Audio probe cancelled')
                output.raise_if_device_failed()
        def finish(_result, error):
            if self._audio_focus is not None:
                self._audio_focus.release('settings_probe')
            if isinstance(error, InterruptedError):
                return
            self.owner.pushToast('测试音已播放。' if error is None else '测试音播放失败，请检查输出设备。',
                                 'success' if error is None else 'warning')
        def start():
            if not self.audio_probe_lane.start('test-audio-output', work, finish) and self._audio_focus is not None:
                self._audio_focus.release('settings_probe')

        if self._audio_focus is None:
            start()
        else:
            self._audio_focus.claim('settings_probe', start)

    def _stop_audio_probe(self):
        self.audio_probe_lane.cancel()
        return not self.audio_probe_lane.kind

    @Property('QVariantMap', notify=settingsChanged)
    def mcpInfo(self):
        values = self.state.values
        return dict(defaultDir=str(mcp.DEFAULT_DIR), exchangeDir=values['mcp_exchange_dir'] or str(mcp.DEFAULT_DIR),
                    clients=list(mcp.CLIENTS),
                    busy=bool(self._mcp_lane.kind), result=self._mcp_result)

    @Slot(str, result=str)
    def mcpConfigSnippet(self, client):
        info = self.mcpInfo
        return mcp.config_snippet(client, info['exchangeDir'])

    @Slot(str)
    def copyMcpConfig(self, client):
        if self.mcpConfigSnippet(client):
            self._run_mcp('copy', client)

    @Slot(str)
    def setMcpExchangeDir(self, path):
        self._mcp_result = {}
        self.setSetting('mcp_exchange_dir', QUrl(path).toLocalFile() if path.startswith('file:') else path)

    @Slot()
    def runMcpSelfCheck(self):
        self._run_mcp('check')

    @Slot()
    def openMcpExchange(self):
        self._run_mcp('open')

    def _run_mcp(self, operation, client=''):
        if self._mcp_lane.kind:
            return
        folder = self.mcpInfo['exchangeDir']

        def finish(value, error):
            if folder == self.mcpInfo['exchangeDir']:
                if error:
                    self.owner.pushToast(tr('请选择本机可写目录。'), 'warning')
                elif operation == 'copy':
                    snippet = self.mcpConfigSnippet(client)
                    clipboard = QGuiApplication.clipboard()
                    clipboard.setText(snippet)
                    if clipboard.text() == snippet:
                        self.owner.pushToast(tr('已复制 MCP 配置。'), 'success')
                elif operation == 'open':
                    QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(str(value))))
                else:
                    self._mcp_result = value
            self.settingsChanged.emit()

        action = mcp.check_mcp_readiness if operation == 'check' else mcp.ensure_exchange
        self._mcp_lane.start('mcp-check', lambda stop, send: action(folder), finish)
        self.settingsChanged.emit()

    @Slot(str, 'QVariant')
    def setSetting(self, name, value):
        if name in ('download_source', 'download_workers') and self._active_operation_names():
            self.state.update.update(message='请等待当前操作结束后再修改下载设置。')
            self.startupChanged.emit()
            return
        try:
            persist = self._appearance_writes.schedule if name in ('theme', 'material', 'accent_palette', 'reduce_motion', 'show_chorus_workspace') else None
            if self.state.save(name, value, persist=persist):
                if name == 'auto_restart_updates' and value is False and self.state.auto_restart_active:
                    self._restart_timer.stop()
                    self.state.defer_auto_restart('已关闭自动重启。')
                    self.startupChanged.emit()
                if name == 'auto_download_updates' and value is False:
                    self._pending_silent_release = None
                    self._silent_resume_timer.stop()
                    if self.silent_update_lane.kind:
                        self.silent_update_lane.cancel()
                    self.state.silent_download_state = ''
                    self.startupChanged.emit()
                self.settingsChanged.emit()
                if name in ('audio_buffer_profile', 'audio_exclusive_mode'):
                    reset_audio = getattr(self.owner, 'reset_audio_output_sessions', None)
                    if callable(reset_audio):
                        reset_audio()
                if (name == 'update_channel'
                        and environment_value('VWA_TESTING') != '1'
                        and not self.discovery.kind
                        and self.worker.kind != 'update-download'):
                    self.checkForUpdates()
        except (OSError, ValueError, TypeError) as exc:
            self._error(exc)

    @Slot(QUrl)
    def chooseOutput(self, url):
        self.owner.set_default_output_directory(url)

    @Slot()
    def resetOutputDirectory(self):
        self.owner.resetDefaultOutputDirectory()

    @Slot(QUrl)
    def registerJobFolder(self, url):
        self.owner.registerJobFolder(url)

    @Slot(str)
    def unregisterJobRoot(self, path):
        self.owner.unregisterJobRoot(path)

    @Property('QVariantList', notify=registeredJobRootsChanged)
    def registeredJobRoots(self):
        if self._registered_job_roots is None:
            self._registered_job_roots = []
            QTimer.singleShot(0, self._refresh_job_roots)
        return self._registered_job_roots

    @Property(QUrl, notify=settingsChanged)
    def jobFolderUrl(self):
        return QUrl.fromLocalFile(strip_extended_prefix(self.state.values.get('output_directory') or DEFAULT_JOBS_ROOT))

    def _refresh_job_roots(self):
        if self._closed or self._roots_lane.kind:
            return
        revision = self._roots_revision

        def finish(rows, error):
            if revision != self._roots_revision:
                self._refresh_job_roots()
            elif error is None:
                self._registered_job_roots = rows
                self.registeredJobRootsChanged.emit()
            else:
                _LOG.debug('Could not read registered roots: %s', error)

        self._roots_lane.start('job-roots', lambda _stop, _send: registered_job_roots(), finish)

    def job_roots_changed(self):
        self._roots_revision += 1
        self._refresh_job_roots()

    def set_output(self, path):
        self.state.values['output_directory'] = path
        self.settingsChanged.emit()
        self.job_roots_changed()

    def begin_startup(self):
        if self.state.open_recovered_pending():
            self.startupChanged.emit()
        self._auto_check = self.state.values['check_for_updates']
        if self._auto_check:
            delay_ms = 200 if environment_value('VWA_TESTING') == '1' else 8000
            QTimer.singleShot(delay_ms, self._startup_check)
        if environment_value('VWA_TESTING') != '1':
            QTimer.singleShot(9500, self._feedback.startupRefreshOpenTickets)

    def _startup_check(self):
        if not self._auto_check or not self.state.values['check_for_updates']:
            return
        self._auto_check = False
        self._check(startup=True)

    @Slot()
    def checkForUpdates(self):
        self._auto_check = False
        self._check(startup=False)

    def _has_user_workload(self):
        return any(name != '更新检查' for name in self._active_operation_names())

    def _on_owner_activity_changed(self):
        if self._has_user_workload():
            self._silent_yield.set()
            self._silent_resume_timer.stop()
            return
        self._silent_yield.clear()
        if (self._pending_silent_release is not None
                and not self.silent_update_lane.kind
                and self.state.update_plan is None
                and self.state.values.get('auto_download_updates', True)):
            if not self._silent_resume_timer.isActive():
                self._silent_resume_timer.start()

    def _try_resume_silent_download(self):
        release = self._pending_silent_release
        if release is None or self._has_user_workload():
            return
        self._start_silent_download(release, force=self.state.large_update_available)

    def _start_silent_download(self, release, *, force=False):
        if (self.silent_update_lane.kind or self.worker.kind == 'update-download'
                or self.state.update_plan is not None
                or not self.state.installed_quick_frontend()
                or not isinstance(release, dict) or not release.get('available')
                or not isinstance(release.get('update'), dict)):
            return False
        if not force and not self.state.values.get('auto_download_updates', True):
            return False
        self._pending_silent_release = dict(release)
        if self._has_user_workload():
            self.state.silent_download_state = 'paused'
            self.startupChanged.emit()
            return True
        self._silent_yield.clear()
        source = self.state.values['download_source']
        total_bytes = updater.update_download_bytes(release)
        self.state.silent_download_state = 'downloading'
        self.state.silent_download_done = 0
        self.state.silent_download_total = total_bytes
        self.startupChanged.emit()

        def work(stop, send):
            def check_cancel():
                return stop.is_set() or self._silent_yield.is_set()

            def report(done, total, _message):
                send({'done': int(done or 0), 'total': int(total or total_bytes or 0)})

            return updater.prepare_update(
                release, source, report, check=check_cancel, workers=1,
            )

        def on_progress(value):
            if self.state.silent_download_state == 'downloading':
                self.state.silent_download_done = int(value.get('done') or 0)
                self.state.silent_download_total = int(value.get('total') or total_bytes or 0)
                self.startupChanged.emit()

        def complete(plan, error):
            if isinstance(error, InterruptedError):
                if self._silent_yield.is_set() and self._pending_silent_release is not None:
                    self.state.silent_download_state = 'paused'
                else:
                    self.state.silent_download_state = ''
                    self._pending_silent_release = None
                self.startupChanged.emit()
                return
            if error is not None:
                _LOG.debug('Silent update download paused/failed: %s', error)
                self.state.silent_download_state = ''
                self._pending_silent_release = None
                self.startupChanged.emit()
                return
            self._pending_silent_release = None
            if not self.state.set_silent_update_plan(plan, release.get('version')):
                self.startupChanged.emit()
                return
            self.startupChanged.emit()

        return self.silent_update_lane.start(
            'silent-update-download', work, complete, on_progress,
            label='正在后台下载更新…',
        )

    @Slot()
    def dismissPendingBanner(self):
        self.state.dismiss_pending_banner()
        self.startupChanged.emit()

    @Slot(result=bool)
    def startBackgroundUpdateDownload(self):
        if not self.state.can_download_update():
            return False
        return self._start_silent_download(dict(self.state.release), force=True)

    def _check(self, *, startup):
        if self.discovery.kind or self.worker.kind == 'update-download':
            return
        if not startup:
            self.state.update.update(update_state='checking', error_code='', message='正在检查更新…', done=0, total=0)
            self.startupChanged.emit()
        source = self.state.values['download_source']

        def complete(release, error):
            if error is not None:
                if startup:
                    _LOG.debug('Startup update check failed quietly: %s', error)
                    return
                self._update_error(error, stage='check')
                return
            try:
                self.state.set_release(release, startup=startup)
            except (OSError, ValueError, TypeError) as exc:
                if startup:
                    _LOG.debug('Startup update state failed quietly: %s', exc)
                    return
                self._update_error(exc, stage='check')
                return
            self.startupChanged.emit()
            if (startup and self.state.values.get('auto_download_updates', True)
                    and self.state.installed_quick_frontend()
                    and self.state.update_plan is None
                    and updater.is_silent_download_eligible(self.state.release)):
                self._start_silent_download(dict(self.state.release))

        def run_check(stop, _send):
            channel = self.state.values.get('update_channel')
            return updater.check_release(
                source,
                channel=channel,
                check=stop.is_set,
                timeout=5,
            )

        self.discovery.start('update-check', run_check, complete)

    def flushSettings(self, timeout=None):
        return self._appearance_writes.flush(timeout)

    def begin_close(self):
        if self._closed:
            return
        self._closed = True
        self._auto_check = False
        self._pending_silent_release = None
        self._silent_yield.set()
        self._silent_resume_timer.stop()
        self._activity_timer.stop()
        self._restart_timer.stop()
        for lane in self.findChildren(WorkerLane):
            lane.begin_close()
        self._appearance_writes.begin_close()

    def wait_closed(self, timeout=SHUTDOWN_TIMEOUT):
        deadline = monotonic() + timeout
        wait_for_lanes(self.findChildren(WorkerLane), timeout)
        self._appearance_writes.wait_closed(max(0, deadline - monotonic()))

    def close(self, timeout=SHUTDOWN_TIMEOUT):
        self.begin_close()
        self.wait_closed(timeout)

    @Slot(int)
    def deferUpdate(self, seconds):
        try:
            self.state.defer(seconds)
            self.startupChanged.emit()
        except (OSError, ValueError) as exc:
            self._error(exc)

    @Slot()
    def dismissUpdate(self):
        self.deferUpdate(0)

    @Slot()
    def resetUpdateReminder(self):
        try:
            self.state.preferences = startup_preferences.reset_reminder(effective_data_root(ROOT))
            self.state.update.update(message='已恢复版本提醒。')
            self.startupChanged.emit()
        except (OSError, ValueError) as exc:
            self._error(exc)

    @Slot()
    def downloadUpdate(self):
        if not self.state.can_download_update():
            return
        blockers = self._active_operation_names()
        if blockers:
            self.state.block_manual_restart(blockers)
            self.state.update.update(message='请等待' + '、'.join(blockers) + '结束后再下载程序更新。')
            self.startupChanged.emit()
            return
        if not self.state.installed_quick_frontend():
            self.state.update.update(
                update_state='available',
                message='当前运行入口未声明为 Quick 官方更新目标，请从发布页获取适用完整包。',
            )
            self.startupChanged.emit()
            return
        if self.silent_update_lane.kind:
            self._pending_silent_release = None
            self._silent_resume_timer.stop()
            self.silent_update_lane.close()
            self.state.silent_download_state = ''
        release = dict(self.state.release)
        source = self.state.values['download_source']
        self.state.update.update(update_open=False, update_state='downloading', done=0, total=0,
                                 message='正在下载程序更新…')
        self.startupChanged.emit()

        def work(stop, send):
            def progress(done, total, message):
                phase = 'verify' if message.startswith(('正在校验', '下载完成')) else 'download'
                send({'done': done, 'total': total if phase == 'download' else 0,
                      'message': message, 'phase': phase, 'unit': 'bytes'})
            return updater.prepare_update(release, source, progress, check=stop.is_set)

        def progress(value):
            if self.state.update['update_state'] == 'downloading':
                done, total, message = value['done'], value['total'], value['message']
                self.state.update.update(done=done, total=total, message=message)
                self.startupChanged.emit()

        def complete(plan, error):
            if isinstance(error, InterruptedError):
                self.state.update.update(update_state='cancelled', error_code='', message='已取消更新下载。')
            elif error is not None:
                self._update_error(error, stage='download')
                return
            else:
                if not self.state.set_update_plan(plan, release.get('version')):
                    self.startupChanged.emit()
                    return
            if error is None and self.state.values['auto_restart_updates']:
                self.state.begin_auto_restart()
                self._restart_timer.start()
            self.startupChanged.emit()

        self.worker.start('update-download', work, complete, progress,
                          label='正在下载程序更新…', facts={'source': source})

    @Slot()
    def cancelUpdate(self):
        if self.state.auto_restart_active:
            self._restart_timer.stop(); self.state.defer_auto_restart('已暂缓自动安装。')
            self.startupChanged.emit(); return
        if self.worker.kind == 'update-download':
            self.state.update.update(update_state='cancelling', message='正在取消更新下载…')
            self.worker.cancel(); self.startupChanged.emit()

    @Slot()
    def applyUpdate(self):
        if self.state.update_plan is None:
            self._restart_timer.stop()
            self.state.invalidate_update_plan('更新计划已失效，请重新检查更新。')
            self.startupChanged.emit(); return
        self._restart_timer.stop(); self.state.auto_restart_active = False
        self._apply_restart_plan(from_auto_restart=False)

    def _import_legacy_folder(self, folder):
        from vwa.app.data_migration import is_legacy_flat_root, migrate_legacy_data
        from vwa import DATA_ROOT
        if self.storage_lane.kind or self._active_operation_names() or not folder.isLocalFile():
            return
        source, target = Path(folder.toLocalFile()).resolve(), Path(DATA_ROOT).resolve()
        if (source.is_relative_to(target) or target.is_relative_to(source)
                or not is_legacy_flat_root(source)):
            self._storage_view['migrationMessage'] = tr('请选择另一份含歌曲或设置的 VWA 目录。')
            self.storageChanged.emit()
            return
        self._storage_view.update(busy=True, migrationMessage=tr('正在复制旧版歌曲和设置…'))
        self.storageChanged.emit()

        def finish(_receipt, error):
            self._storage_view.update(busy=False, migrationMessage=tr(
                '已迁入旧版数据。可在历史工程中打开歌曲。' if error is None
                else '迁入未完成。请检查源目录和剩余空间后重试。'))
            self.storageChanged.emit()
            if error is None:
                self.owner.songs.refreshRecent()
                if self.owner.route == 'results':
                    self.owner.refreshTasks()

        self.storage_lane.start('user-data-import', lambda _stop, _send: migrate_legacy_data(
            source, target, copy_jobs=True), finish)

    @Slot()
    @Slot(QUrl)
    def startFullMigration(self, folder=None):
        """Import legacy user data via data_migration or open the VWA-Setup release page."""
        if folder is not None:
            self._import_legacy_folder(folder)
            return
        blockers = self._active_operation_names()
        if blockers:
            self.state.block_manual_restart(blockers)
            self.state.update.update(message='请等待' + '、'.join(blockers) + '结束后再启动全量升级。')
            self.startupChanged.emit(); return
        save_flush = getattr(self.owner, '_save_all_and_flush', None)
        if callable(save_flush):
            save_flush(notify=False)
        if environment_value('VWA_TESTING') == '1':
            self.state.update.update(update_open=False, update_state='available', message='测试模式已跳过外部打开下载页。')
            self.startupChanged.emit(); return
        self.openRelease()

    @Slot()
    def acknowledgeJustUpdated(self):
        if self.state.acknowledge_just_updated(effective_data_root(ROOT)):
            self.startupChanged.emit()

    @Slot()
    def openRelease(self):
        version = self.state.release.get('version')
        source = self.state.values.get('download_source', 'auto')
        QDesktopServices.openUrl(QUrl(updater.release_page_url(version, source)))

    def _feedback_host(self):
        tuning = getattr(self.owner, 'loaded_panel', lambda _name: None)('tuning')
        if tuning is not None:
            view = getattr(tuning, 'view', None)
            if isinstance(view, dict):
                fmt = str(view.get('format') or '')
                if fmt:
                    return infer_feedback_host(
                        fmt, svp_version='sv2_native' if view.get('sv2Native') else 'sv1_compat'
                    )
        prep = getattr(self.owner, 'preparation', None)
        if isinstance(prep, dict):
            fmts = prep.get('project_formats') or ()
            if fmts:
                return infer_feedback_host(str(fmts[0]), svp_version=str(prep.get('svp_version') or ''))
        return ''

    def _feedback_backend(self):
        accel = str((getattr(self.owner, 'shellStatus', {}) or {}).get('accelerator') or '')
        return normalize_feedback_backend(accel)

    def _open_external_url(self, url: str) -> bool:
        self._last_opened_url = url
        if environment_value('VWA_TESTING') == '1':
            return True
        opened = False
        try:
            opened = bool(QDesktopServices.openUrl(QUrl(url)))
        except (OSError, RuntimeError, ValueError):
            opened = False
        if not opened:
            clipboard = QGuiApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(url)
            self.owner.pushToast(tr('未能打开默认浏览器，已复制链接到剪贴板：{0}', url), 'warning')
        return opened

    def _install_mode(self):
        from vwa.app.vwa_paths import LAYOUT
        return str(getattr(LAYOUT, 'mode', '') or '')

    def _active_area(self, issue=None):
        route = str(getattr(self.owner, 'route', '') or '')
        if isinstance(issue, dict) and issue:
            return infer_feedback_area(
                route=str(issue.get('route') or route),
                kind=str(issue.get('kind') or ''),
                phase=str(issue.get('phase') or ''),
            )
        return infer_feedback_area(route=route)

    @Slot()
    @Slot(str)
    @Slot(str, str)
    @Slot(str, str, str)
    def openFeedbackDialog(self, category='bug', title='', source='app_settings'):
        self._feedback.openDialog(category, title, source)

    @Slot()
    @Slot(str)
    def openFailureFeedbackDialog(self, source='app_diagnostics'):
        self._feedback.openFailureDialog(source)

    @Slot()
    def openWebsite(self):
        self._open_external_url(WEBSITE_URL)

    @Slot()
    @Slot(str)
    @Slot(str, str)
    @Slot(str, str, str)
    def openFeedback(self, category='bug', title='', source='app_settings'):
        url = build_feedback_url(
            version=self.version,
            backend=self._feedback_backend(),
            host=self._feedback_host(),
            category=category,
            area=self._active_area(),
            install=self._install_mode(),
            os_tag=compact_os_tag(),
            lang=str(self.state.values.get('ui_language') or ''),
            source=source,
            title=title,
            extra_terms=self._issue_private_terms(),
        )
        self._open_external_url(url)

    @Slot()
    @Slot(str)
    def openFailureFeedback(self, source='app_diagnostics'):
        issue = getattr(self.owner, 'latestOperationIssue', None)
        if not isinstance(issue, dict) or not issue.get('id'):
            issue = self.journal.latest_failure() or {}
        category = feedback_category_for_failure(
            issue.get('kind', ''), issue.get('phase', ''), issue.get('code', '')
        )
        title = build_structured_failure_title(issue, extra_terms=self._issue_private_terms())
        url = build_feedback_url(
            version=self.version,
            backend=self._feedback_backend(),
            host=self._feedback_host(),
            category=category,
            area=self._active_area(issue),
            install=self._install_mode(),
            os_tag=compact_os_tag(),
            lang=str(self.state.values.get('ui_language') or ''),
            source=source,
            op_id=str(issue.get('id') or ''),
            error_code=str(issue.get('code') or ''),
            title=title,
            extra_terms=self._issue_private_terms(),
        )
        self._open_external_url(url)
    @Slot()
    def copyCommunity(self):
        QGuiApplication.clipboard().setText(QQ_GROUP)
        self.owner.pushToast(tr('已复制官方交流 QQ 群号。'), 'success')
    @Slot()
    def showDiagnostics(self):
        self._diagnostics.update(open=True, message=''); self.refreshDiagnostics()

    @Slot()
    def copyDiagnosticsWhenReady(self):
        self._copy_diagnostics_pending = True
        if self._diagnostics['open'] and not self._diagnostics['busy'] and self._diagnostics['text']:
            self._copy_diagnostics_pending = False
            self.copyDiagnostics()
            return
        self._diagnostics.update(open=True, message='')
        self.refreshDiagnostics()

    @Slot()
    def refreshDiagnostics(self):
        if not self._diagnostics['open'] or self._diagnostic_lane.kind: return
        self._diagnostics.update(busy=True, message=''); self.diagnosticsChanged.emit()
        self._issue_snapshot = None
        self.clearIssuePreview()
        active = getattr(self.owner, 'activeOperations', ())
        task_state = self.owner.preparationTask['state']
        windows = sys.getwindowsversion() if sys.platform == 'win32' else None
        system = (f'Windows {11 if windows.build >= 22000 else 10} (build {windows.build})'
                  if windows else f'{platform.system()} {platform.release()}')
        render_backend = str(self.state.values.get('render_backend', 'auto'))
        render_label = f'{render_backend} (auto-fallback: software)' if environment_value('VWA_RENDER_FALLBACK') == '1' else render_backend
        proxy_mode = str(self.state.values.get('network_proxy_mode', 'direct'))
        native_status = ', '.join(f'{d}={"ok" if resolve_component_path("components/native-audio/" + d).is_file() else "missing"}'
                                  for d in ('vwa_chorus_pitch.dll', 'vwa_native_output.dll', 'vwa_mixdown_core.dll'))
        active_rhi = 'unknown'
        dpr_text = 'unknown'
        try:
            app_inst = QGuiApplication.instance()
            if app_inst is not None:
                scr = app_inst.primaryScreen()
                if scr is not None:
                    dpr_text = f'{scr.devicePixelRatio():.2f}'
                for win in app_inst.topLevelWindows():
                    iface = getattr(win, 'rendererInterface', lambda: None)()
                    if iface is not None:
                        active_rhi = str(iface.graphicsApi()).rsplit('.', 1)[-1]
                        break
        except (RuntimeError, AttributeError, TypeError, ValueError):
            pass
        from vwa.app.vwa_paths import LAYOUT
        theme_mode = f'{self.state.values.get("theme", "system")}/{self.state.values.get("material", "auto")}/rm={int(bool(self.state.values.get("reduce_motion", False)))}'
        accel_status = getattr(self.owner, 'shellStatus', {}) or {}
        accel_text = str(accel_status.get('accelerator') or 'CPU')
        if accel_status.get('acceleratorGpu') and accel_status.get('acceleratorGpuName'):
            accel_text += f' · {accel_status["acceleratorGpuName"]}'
        upd_state = self.state.update['update_state']
        upd_code = str(self.state.update.get('error_code') or self.state.last_update_result.get('error_code') or '')
        if upd_code and upd_state == 'failed':
            upd_state = f'{upd_state} ({upd_code})'
        lines = [
            f'VWA: {self.version} ({LAYOUT.mode})', f'Qt Quick: {qVersion()} · RHI={active_rhi} · DPR={dpr_text}',
            f'{tr("计算引擎")}: {accel_text}',
            f'{tr("渲染后端")}: {render_label} · {theme_mode}',
            f'{tr("系统")}: {system} ({platform.machine()})',
            f'Python: {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}',
            f'{tr("界面语言")}: {self.state.values["ui_language"]}', f'{tr("界面缩放")}: {self.state.values["ui_scale"]}%',
            f'{tr("准备任务状态")}: {task_state}', f'{tr("更新状态")}: {upd_state}',
            f'{tr("网络代理模式")}: {proxy_mode}', f'{tr("并行下载数")}: {self.state.values["download_workers"]}',
            f'{tr("原生音频库")}: {native_status}', f'UTC: {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}',
            f'{tr("当前操作")}: {len(active)}',
        ]
        selected = getattr(self.owner, 'selected', {}) or {}
        if selected.get('id') in ('roformer', 'chinese', 'expression', 'builtin'):
            runtime = getattr(self.owner, 'runtime', '') if selected['id'] == 'roformer' else ''
            source = getattr(self.owner, 'downloadSource', '')
            lines.append(f'  component={selected["id"]} state={selected["status"]} '
                         f'runtime={runtime} source={source}'.rstrip())
        for row in active:
            # Deliberately omit the on-screen message: it can contain a project
            # name. All other fields come from the lane's public contract.
            mode = 'cancelling' if row['cancelling'] else 'running'
            parts = [f'  [{row["id"]}]', row['kind'], mode, row['phase'],
                     clock_text(row['elapsed']), row['count']]
            for key in ('component', 'runtime', 'source', 'action', 'media_seconds', 'quiet'):
                if row.get(key) not in (None, ''):
                    parts.append(f'{key}={row[key]}')
            lines.append(' '.join(filter(None, parts)))

        def work(_stop, _send):
            rows = self.journal.history()
            history = list(support_lines(rows, self.journal.session))
            try:
                free = shutil.disk_usage(DATA_ROOT).free
            except OSError:
                free = None
            return history, free, rows

        def finish(result, error):
            self._diagnostics['busy'] = False
            if not self._diagnostics['open']:
                return
            history, free, rows = result if error is None else ((), None, ())
            self._issue_snapshot = issue_diagnostics(self.version, qVersion(), windows.build if windows else None,
                                                     task_state, rows, self.journal.session)
            report = list(lines)
            if free is not None:
                report.append(f'{tr("程序所在磁盘可用空间")}: {format_size(free)}')
            report += ['', tr('近期事件（UTC）')]
            if not history:
                report.append(tr('暂无可分享的事件。'))
            for event, line in history:
                report.append(line + (' · ' + tr('上次运行没有结束记录，原因未确认。')
                                      if event == 'session_interrupted' else ''))
            if self.journal.available is False or error is not None:
                report += ['', tr('本机日志暂不可读写；摘要可能仅包含本次运行。')]
            self._diagnostics['text'] = '\n'.join(report)
            self.diagnosticsChanged.emit()
            if getattr(self, '_copy_diagnostics_pending', False):
                self._copy_diagnostics_pending = False
                self.copyDiagnostics()

        self._diagnostic_lane.start('diagnostics', work, finish)

    @Slot()
    def closeDiagnostics(self):
        self._diagnostics['open'] = False
        self.clearIssuePreview()
        self.diagnosticsChanged.emit()

    @Property('QVariantMap', notify=issueChanged)
    def issue(self):
        return {'preview': self._issue_bytes.decode('utf-8'), 'size': len(self._issue_bytes),
                'message': self._issue_message}

    @Slot()
    def copyAgentPrompt(self):
        if not self._diagnostics['open'] or self._diagnostics['busy'] or self._issue_snapshot is None:
            return
        from vwa.app.operation_diagnostics import build_local_agent_prompt
        content = build_local_agent_prompt(
            summary_text=str(self._diagnostics.get('text') or ''),
            issue_snapshot=self._issue_snapshot,
            install_root=INSTALL_ROOT,
            data_root=DATA_ROOT,
        )
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(content)
        self._diagnostics['message'] = tr(
            '已复制 AI 排障提示词。请直接粘贴给你的本地 AI 工具（如 Codex / Claude Code / Cursor / Antigravity），再补充一句你遇到的问题即可。'
            if clipboard.text() == content
            else '无法访问剪贴板。'
        )
        self.diagnosticsChanged.emit()

    def _issue_private_terms(self):
        terms = [Path.home().name]
        try:
            terms.append(getpass.getuser())
        except OSError:
            pass
        current = self.owner.songs.current
        draft = self.owner.preparation
        names = [current.get('title', ''), Path(draft.get('music_path', '')).name]
        terms.extend(name for name in names if name)
        terms.extend(Path(name).stem for name in names if name)
        return terms

    @Slot()
    def clearIssuePreview(self):
        self._issue_bytes = b''
        self._issue_message = ''
        self.issueChanged.emit()

    @Slot(str, str, str, result=bool)
    def previewIssue(self, reproduction, change, rollback):
        self.clearIssuePreview()
        if not self._diagnostics['open'] or self._diagnostics['busy'] or self._issue_snapshot is None:
            return False
        notes = (reproduction, change, rollback)
        private_terms = self._issue_private_terms()
        for label, value in zip(('复现步骤', '修改建议', '回滚方式'), notes, strict=True):
            problem = issue_note_problem(value, private_terms)
            if problem:
                self._issue_message = tr('请检查「{0}」中的{1}。', tr(label), tr(problem))
                self.issueChanged.emit()
                return False
        try:
            self._issue_bytes = issue_package_bytes(self._issue_snapshot, notes)
        except ValueError as error:
            self._issue_message = tr(str(error))
        self.issueChanged.emit()
        return bool(self._issue_bytes)

    @Slot(QUrl, result=bool)
    def exportIssue(self, url):
        if not self._diagnostics['open'] or not self._issue_bytes:
            return False
        path = url.toLocalFile()
        if not url.isLocalFile() or url.host() or Path(path).suffix.casefold() != '.json':
            self._issue_message = tr('请选择本机 JSON 保存路径。')
            self.issueChanged.emit()
            return False
        target = QSaveFile(path)
        saved = (target.open(QIODevice.OpenModeFlag.WriteOnly)
                 and target.write(self._issue_bytes) == len(self._issue_bytes)
                 and target.commit())
        if not saved:
            target.cancelWriting()
        self._issue_message = tr('已保存本地 Issue 包。' if saved else '无法保存 Issue 包。')
        self.issueChanged.emit()
        return saved

    @Slot()
    def copyDiagnostics(self):
        if self._diagnostics['open'] and not self._diagnostics['busy'] and self._diagnostics['text']:
            clipboard = QGuiApplication.clipboard()
            clipboard.setText(self._diagnostics['text'])
            self._diagnostics['message'] = tr('已复制诊断摘要。' if clipboard.text() == self._diagnostics['text']
                                              else '无法访问剪贴板，可选中摘要手动复制。')
            self.diagnosticsChanged.emit()

    def _failed_job_hint(self) -> str:
        owner = getattr(self, 'owner', None)
        state = getattr(owner, 'state', None)
        prep = getattr(state, 'preparation_task', None)
        if isinstance(prep, dict):
            job = str(prep.get('job') or '').strip()
            if job:
                return job
        return ''

    @Slot(QUrl, result=bool)
    def exportDiagnosticsBundle(self, url):
        if self._diagnostic_lane.kind:
            return False
        if not url.isLocalFile():
            self._diagnostics['message'] = tr('请选择本机保存路径。')
            self.diagnosticsChanged.emit()
            return False
        target = url.toLocalFile()
        summary_text = str(self._diagnostics.get('text') or '')
        self._diagnostics.update(busy=True, message=tr('正在生成脱敏诊断包…'))
        self.diagnosticsChanged.emit()

        def finish(result, error):
            self._diagnostics['busy'] = False
            if error is not None:
                self._diagnostics['bundlePath'] = ''
                self._diagnostics['message'] = tr('导出诊断包失败：') + str(error)[:400]
            else:
                out_path = str(result.get('path', target))
                self._diagnostics['bundlePath'] = out_path
                self._diagnostics['message'] = tr(
                    '已保存脱敏诊断包：{0}。可直接点右侧「在线反馈」上传该 ZIP，或发到 QQ 群 490619616 / GitHub Issues。',
                    out_path,
                )
            self.diagnosticsChanged.emit()

        issue = getattr(self.owner, 'latestOperationIssue', None)
        if not isinstance(issue, dict) or not issue.get('id'):
            issue = self.journal.latest_failure() or {}
        latest_failure = None
        if isinstance(issue, dict) and issue.get('id'):
            latest_failure = {
                'id': str(issue.get('id') or ''),
                'kind': str(issue.get('kind') or ''),
                'area': self._active_area(issue),
                'phase': str(issue.get('phase') or ''),
                'code': str(issue.get('code') or ''),
                **({'exit_code': issue['exit_code']}
                   if isinstance(issue.get('exit_code'), int) and not isinstance(issue.get('exit_code'), bool) else {}),
            }
        bundle_meta = {
            'app_version': self.version,
            'install_mode': self._install_mode(),
            'os': compact_os_tag(),
            'backend': self._feedback_backend(),
            'host': self._feedback_host(),
            'ui_language': str(self.state.values.get('ui_language') or ''),
            'latest_failure': latest_failure,
        }
        failed_job_dir = self._failed_job_hint()

        def _export(_stop, _send):
            from vwa.preparation import check_dependencies
            return export_diagnostic_bundle(
                target,
                summary_text,
                root=DATA_ROOT,
                dependency_check=check_dependencies.check,
                bundle_meta=bundle_meta,
                failed_job_dir=failed_job_dir,
            )

        return self._diagnostic_lane.start('diagnostics-export', _export, finish)

    @Slot()
    def revealExportedBundle(self):
        raw = str(self._diagnostics.get('bundlePath') or '').strip()
        if not raw:
            return
        path = Path(raw)
        if not path.is_file():
            self._diagnostics['message'] = tr('找不到已导出的诊断包，请重新导出。')
            self.diagnosticsChanged.emit()
            return
        if environment_value('VWA_TESTING') == '1':
            return
        clean = strip_extended_prefix(path)
        if sys.platform == 'win32':
            import subprocess
            try:
                subprocess.Popen(['explorer', '/select,', str(clean)])
                return
            except OSError:
                pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(path.parent)))

    @Slot()
    def openDiagnosticLogs(self):
        folder = DATA_ROOT / LOG_DIR
        if not folder.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(folder))):
            self._diagnostics['message'] = tr('本机日志目录暂不可打开。')
            self.diagnosticsChanged.emit()
