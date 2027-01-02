"""Qt projection for settings, updates and the first-use tour."""

from pathlib import Path
import logging
import shutil
import sys
import threading
from time import monotonic

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot, qVersion
from PySide6.QtGui import QDesktopServices, QGuiApplication

from vwa import INSTALL_ROOT
from vwa.app import updater, vwa_config as startup_preferences
from vwa.app.common import (
    DATA_ROOT,
    DEFAULT_JOBS_ROOT,
    ROOT,
    environment_value,
    registered_job_roots,
    resolve_component_path,
)
from vwa.app.i18n import tr
from vwa.app.operation_diagnostics import (
    LOG_DIR,
    export_diagnostic_bundle,
    issue_diagnostics,
    journal_for,
    support_lines,
)
from vwa.app.support_info import QQ_GROUP, WEBSITE_URL, build_feedback_url, compact_os_tag
from vwa.app.updater_errors import format_update_error
from vwa.app.vwa_paths import effective_data_root, strip_extended_prefix
from vwa.state import mcp_setup_helper as mcp
from vwa.state.workspace_settings import SettingsState, enumerate_gpu_adapters, load_update_recovery
from vwa.ui.quick_support_audio import (
    active_area_for_owner,
    build_diagnostic_bundle_meta,
    build_diagnostics_header_lines,
    build_diagnostics_report,
    collect_active_operation_names,
    collect_private_terms,
    failed_job_hint,
    feedback_backend_from_owner,
    feedback_host_from_owner,
    format_audio_probe_error,
    operation_label as _operation_label,
    run_audio_output_probe,
    run_connection_probe,
    view_busy as _view_busy,
)
from vwa.ui.quick_support_presets import (
    MAX_PRESET_INSPECT_CHARS,
    QuickSupportPresetsMixin,
    existing_directory as _existing_directory,
    initial_preset_view,
    initial_storage_view,
    preset_preview as _preset_preview,
    scan_storage as _scan_storage,
)
from vwa.ui.quick_support_updates import (
    build_failure_feedback_url_for_issue,
    can_start_silent_download,
    check_release_work,
    classify_and_format_update_error,
    prepare_silent_download_work,
    prepare_update_work,
    validate_legacy_migration_dirs,
)
from vwa.ui.quick_work import DeferredPreferenceWrites, SHUTDOWN_TIMEOUT, WorkerLane, wait_for_lanes

_LOG = logging.getLogger(__name__)

__all__ = [
    'MAX_PRESET_INSPECT_CHARS',
    'QuickSupport',
    '_existing_directory',
    '_new_preset_library',
    '_operation_label',
    '_preset_preview',
    '_scan_storage',
    '_view_busy',
]


def _new_preset_library():
    """Construct the shared library lazily; construction alone writes nothing."""
    from vwa.state.preset_store import PresetStore

    return PresetStore()


class QuickSupport(QuickSupportPresetsMixin, QObject):
    settingsChanged = Signal()
    gpuAdaptersChanged = Signal()
    registeredJobRootsChanged = Signal()
    startupChanged = Signal()
    workChanged = Signal()
    diagnosticsChanged = Signal()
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
        self._gpu_adapters = None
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
        self._render_fallback_dismissed = False
        self._storage_view = initial_storage_view()
        self._preset_library = None
        self._preset_pending_import = None
        self._preset_request = None
        self._preset_view = initial_preset_view()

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
    @Property(bool, notify=startupChanged)
    def renderFallbackActive(self):
        return bool(environment_value('VWA_RENDER_FALLBACK') == '1' and not self._render_fallback_dismissed)

    @Slot()
    def resetRenderFallback(self):
        from vwa.ui.quick_runtime import clear_graphics_probe
        clear_graphics_probe(effective_data_root(ROOT))
        self._render_fallback_dismissed = True
        if self.state.values.get('render_backend') == 'software':
            try:
                self.state.save('render_backend', 'auto')
            except (OSError, ValueError, TypeError):
                pass
        self.settingsChanged.emit()
        self.startupChanged.emit()
        self.owner.pushToast(tr('已重置图形加速检测，下次启动将重新尝试硬件加速。'), 'success')

    @Slot()
    def dismissRenderFallbackBanner(self):
        self._render_fallback_dismissed = True
        self.startupChanged.emit()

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
        return collect_active_operation_names(
            self.owner,
            storage_lane=self.storage_lane,
            preset_lane=self.preset_lane,
            inspect_lane=self.inspect_lane,
            discovery=self.discovery,
            loaded_panel=self._loaded_panel,
        )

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
        if self._monitor_active:
            self._refresh_activity_now()
        else:
            self._activity_timer.stop()
            if self._last_operation_names:
                self._last_operation_names = ()
                self.workChanged.emit()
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

    @Property('QVariantList', notify=gpuAdaptersChanged)
    def gpuAdapters(self):
        if self._gpu_adapters is None:
            self._gpu_adapters = enumerate_gpu_adapters(translate=tr)
        rows = [dict(row) for row in self._gpu_adapters]
        saved = self.state.values.get('dml_adapter', 'auto')
        if type(saved) is int and saved >= 0 and not any(row.get('value') == saved for row in rows):
            rows.append({'label': tr('{0} · 显卡适配器 {0}', saved), 'value': saved})
        return rows

    @Slot()
    def refreshGpuAdapters(self):
        self._gpu_adapters = enumerate_gpu_adapters(translate=tr)
        self.gpuAdaptersChanged.emit()

    @Slot(str, result=str)
    def text(self, source):
        return tr(source)

    def _error(self, error):
        self.state.update.update(update_state='failed', message=str(error)[:1600])
        self.startupChanged.emit()

    def _update_error(self, error, *, stage=''):
        code, message, rolled_back = classify_and_format_update_error(
            error, release=self.state.release, pending_version=self.state.pending_version, stage=stage,
        )
        _LOG.warning('Updater %s failed (code=%s rolled_back=%s): %s', stage or 'op', code, rolled_back, error)
        self.state.update.update(update_state='failed', error_code=code, message=message)
        self.startupChanged.emit()

    def _library(self):
        if self._preset_library is None:
            self._preset_library = _new_preset_library()
        return self._preset_library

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
        source = str(self.state.values.get('download_source') or 'auto')

        def finish(result, error):
            if isinstance(error, InterruptedError):
                return
            if error is None:
                self.owner.pushToast(tr('连接正常（{0} 可用）。', result), 'success')
            else:
                self.owner.pushToast('连接失败，请检查代理地址或切换下载源。', 'warning')

        self.discovery.start('connection-test', lambda stop, _send: run_connection_probe(source, stop), finish)

    @Slot()
    def testAudioOutput(self):
        if self.audio_probe_lane.kind or self._closed:
            return

        def work(stop, _send):
            run_audio_output_probe(stop, resolve_path=resolve_component_path)

        def finish(_result, error):
            if self._audio_focus is not None:
                self._audio_focus.release('settings_probe')
            if isinstance(error, InterruptedError):
                return
            if error is None:
                self.owner.pushToast('测试音已播放。', 'success')
            else:
                _LOG.warning('Audio output test failed: %s', error)
                self.owner.pushToast(format_audio_probe_error(error), 'warning')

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
        return mcp.config_snippet(client, self.mcpInfo['exchangeDir'])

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
        try:
            persist = self._appearance_writes.schedule if name in (
                'theme', 'material', 'accent_palette', 'reduce_motion', 'show_chorus_workspace',
            ) else None
            changed = self.state.save(name, value, persist=persist)
            if name == 'render_backend' and value in ('auto', 'd3d11', 'opengl'):
                from vwa.ui.quick_runtime import clear_graphics_probe
                clear_graphics_probe(effective_data_root(ROOT))
                self._render_fallback_dismissed = True
                self.startupChanged.emit()
            if changed:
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
            self.owner.pushToast(str(exc)[:240], 'warning')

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
        if not can_start_silent_download(
            silent_lane_kind=self.silent_update_lane.kind,
            worker_kind=self.worker.kind,
            update_plan=self.state.update_plan,
            installed_quick=self.state.installed_quick_frontend(),
            release=release,
            auto_download=bool(self.state.values.get('auto_download_updates', True)),
            force=force,
        ):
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
            self.state.set_silent_update_plan(plan, release.get('version'))
            self.startupChanged.emit()

        return self.silent_update_lane.start(
            'silent-update-download',
            lambda stop, send: prepare_silent_download_work(
                release, source, total_bytes, stop, self._silent_yield, send,
            ),
            complete,
            on_progress,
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

        self.discovery.start(
            'update-check',
            lambda stop, _send: check_release_work(source, self.state.values.get('update_channel'), stop),
            complete,
        )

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
    def downloadUpdate(self):
        if not self.state.can_download_update():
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
        self.state.update.update(
            update_open=False, update_state='downloading', done=0, total=0, message='正在下载程序更新…',
        )
        self.startupChanged.emit()

        def progress(value):
            if self.state.update['update_state'] == 'downloading':
                self.state.update.update(done=value['done'], total=value['total'], message=value['message'])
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

        self.worker.start(
            'update-download',
            lambda stop, send: prepare_update_work(release, source, stop, send),
            complete,
            progress,
            label='正在下载程序更新…',
            facts={'source': source},
        )

    @Slot()
    def cancelUpdate(self):
        if self.state.auto_restart_active:
            self._restart_timer.stop()
            self.state.defer_auto_restart('已暂缓自动安装。')
            self.startupChanged.emit()
            return
        if self.worker.kind == 'update-download':
            self.state.update.update(update_state='cancelling', message='正在取消更新下载…')
            self.worker.cancel()
            self.startupChanged.emit()

    @Slot()
    def applyUpdate(self):
        if self.state.update_plan is None:
            self._restart_timer.stop()
            self.state.invalidate_update_plan('更新计划已失效，请重新检查更新。')
            self.startupChanged.emit()
            return
        self._restart_timer.stop()
        self.state.auto_restart_active = False
        self._apply_restart_plan(from_auto_restart=False)

    def _import_legacy_folder(self, folder):
        from vwa import DATA_ROOT as CURRENT_DATA_ROOT
        from vwa.app.data_migration import migrate_legacy_data

        if self.storage_lane.kind or not folder.isLocalFile():
            return
        validated = validate_legacy_migration_dirs(folder.toLocalFile(), CURRENT_DATA_ROOT)
        if validated is None:
            self._storage_view['migrationMessage'] = tr('请选择另一份含歌曲或设置的 VWA 目录。')
            self.storageChanged.emit()
            return
        source, target = validated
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

        self.storage_lane.start(
            'user-data-import',
            lambda _stop, _send: migrate_legacy_data(source, target, copy_jobs=True),
            finish,
        )

    @Slot()
    @Slot(QUrl)
    def startFullMigration(self, folder=None):
        """Import legacy user data via data_migration or open the VWA-Setup release page."""
        if folder is not None:
            self._import_legacy_folder(folder)
            return
        save_flush = getattr(self.owner, '_save_all_and_flush', None)
        if callable(save_flush):
            save_flush(notify=False)
        if environment_value('VWA_TESTING') == '1':
            self.state.update.update(
                update_open=False, update_state='available', message='测试模式已跳过外部打开下载页。',
            )
            self.startupChanged.emit()
            return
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
        return feedback_host_from_owner(self.owner)

    def _feedback_backend(self):
        return feedback_backend_from_owner(self.owner)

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
        return active_area_for_owner(self.owner, issue)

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
        url = build_failure_feedback_url_for_issue(
            version=self.version,
            backend=self._feedback_backend(),
            host=self._feedback_host(),
            area=self._active_area(issue),
            install_mode=self._install_mode(),
            ui_language=str(self.state.values.get('ui_language') or ''),
            source=source,
            issue=issue,
            extra_terms=self._issue_private_terms(),
        )
        self._open_external_url(url)

    @Slot()
    def copyCommunity(self):
        QGuiApplication.clipboard().setText(QQ_GROUP)
        self.owner.pushToast(tr('已复制官方交流 QQ 群号。'), 'success')

    @Slot()
    def showDiagnostics(self):
        self._diagnostics.update(open=True, message='')
        self.refreshDiagnostics()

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
        if not self._diagnostics['open'] or self._diagnostic_lane.kind:
            return
        self._diagnostics.update(busy=True, message='')
        self.diagnosticsChanged.emit()
        self._issue_snapshot = None
        active = getattr(self.owner, 'activeOperations', ())
        task_state = self.owner.preparationTask['state']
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
        lines, win_build = build_diagnostics_header_lines(
            version=self.version,
            qt_version=qVersion(),
            active_rhi=active_rhi,
            dpr_text=dpr_text,
            state_values=self.state.values,
            update_dict=self.state.update,
            last_update_result=self.state.last_update_result,
            owner=self.owner,
            task_state=task_state,
            active_ops=active,
            resolve_path=resolve_component_path,
        )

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
            self._issue_snapshot = issue_diagnostics(
                self.version, qVersion(), win_build, task_state, rows, self.journal.session,
            )
            self._diagnostics['text'] = build_diagnostics_report(
                lines, history=history, free_bytes=free,
                journal_available=self.journal.available, had_error=error is not None,
            )
            self.diagnosticsChanged.emit()
            if getattr(self, '_copy_diagnostics_pending', False):
                self._copy_diagnostics_pending = False
                self.copyDiagnostics()

        self._diagnostic_lane.start('diagnostics', work, finish)

    @Slot()
    def closeDiagnostics(self):
        self._diagnostics['open'] = False
        self.diagnosticsChanged.emit()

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
        return collect_private_terms(self.owner)

    @Slot()
    def copyDiagnostics(self):
        if self._diagnostics['open'] and not self._diagnostics['busy'] and self._diagnostics['text']:
            clipboard = QGuiApplication.clipboard()
            clipboard.setText(self._diagnostics['text'])
            self._diagnostics['message'] = tr(
                '已复制诊断摘要。' if clipboard.text() == self._diagnostics['text']
                else '无法访问剪贴板，可选中摘要手动复制。'
            )
            self.diagnosticsChanged.emit()

    def _failed_job_hint(self) -> str:
        return failed_job_hint(getattr(self, 'owner', None))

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

        bundle_meta = build_diagnostic_bundle_meta(
            version=self.version,
            install_mode=self._install_mode(),
            owner=self.owner,
            journal=self.journal,
            state_values=self.state.values,
        )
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
