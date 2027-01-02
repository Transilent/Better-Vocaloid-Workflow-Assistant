"""QuickBridge component catalog actions and task history, artifact registration, handoffs, and mutations."""

from pathlib import Path
import sys
import logging
from PySide6.QtCore import QUrl, Slot, QTimer
from PySide6.QtGui import QDesktopServices, QGuiApplication
from vwa.app.i18n import tr
from vwa.app.operation_diagnostics import failure_fields, phase
from vwa.preparation import preparation_commands as preparation
from vwa.ui import quick_results
from vwa.ui.quick_media_handoff import artifact_identity
from vwa.state.workspace_settings import save_component_source_preferences
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.state.workspace_routes import resolve_route

try:  # Optional worker-side index precompute added by the task-store slice.
    from vwa.state.workspace_controller import build_task_indexes as _build_task_indexes
except ImportError:  # Older controllers build the indexes inside set_task_rows.
    _build_task_indexes = None

_LOG = logging.getLogger(__name__)
_TASK_STATE_FILTERS = frozenset(('all', 'done', 'pending', 'failed', 'running'))
_TASK_SORTS = frozenset(('recent', 'title'))
_PENDING_TASK_STATES = frozenset(('ready', 'partial', 'paused', 'cancelled', 'interrupted'))
_COMPONENT_CATEGORIES = ('separation', 'lyrics', 'analysis', 'delivery', 'runtime')
def _component_result(request, stop, send):
    from vwa.state import task_actions_service as _task_actions
    return _task_actions.component_result(request, stop, send)
def _preparation_style_result(view):
    job = view.get('job')
    done = bool(job and view.get('state') == 'done')
    profile = quick_results.load_prepared_style(job) if done else {}
    diagnostics = quick_results.prepared_diagnostics(job) if done else {}
    return {**view, 'styleProfile': quick_results.prepared_style_view(job, profile), 'diagnostics': diagnostics}


class QuickBridgeTasksMixin:
    """Vertical controller slice extracted from quick_bridge.py."""

    @Slot(str)
    def setComponentCategory(self, category):
        if category != self._component_category and category in ('all', *_COMPONENT_CATEGORIES):
            self._component_category = category
            self._update_component_rail()

    def _update_component_rail(self):
        category = self._component_category
        categories = _COMPONENT_CATEGORIES if category == 'all' else (category,)
        groups = {key: [] for key in categories}
        searching = bool(self.state.query.strip())
        selected_id = self.state.selected_id
        for row in self.componentCards:
            cid = row.get('id')
            if not searching and cid != selected_id:
                # Hide retired uninstalled 5.8 GB PyTorch RoFormer and bundled-ready WORLD
                # from default browsing while keeping existing installs / search fully accessible.
                if cid == 'roformer' and row.get('status') == 'missing' and not row.get('can_remove'):
                    continue
                if (cid == 'expression' and row.get('status') == 'ready'
                        and (row.get('health') or {}).get('source') == 'bundled'):
                    continue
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
        from vwa.app import component_operations as components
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
            self.pushToast(f'已选用 {self.state.selected.get("title", "")}', 'success')

    @Slot(str)
    def openComponentDirectory(self, component_id):
        from vwa.app import component_operations as components
        try:
            path = components.component_directory(component_id, self.state.rows)
            if path is not None:
                self._open_local(path)
        except (OSError, ValueError) as exc:
            self._error(exc)

    @Slot(str)
    def uninstallComponent(self, component_id):
        from vwa.app import component_operations as components
        delivery_busy = bool(getattr(self._delivery_work, 'kind', '')) if hasattr(self, '_delivery_work') else False
        if (self.componentBusy or self.preparationBusy or self.loading
                or (component_id in ('jizura_pv', 'pv_jianying', 'pv_midivisualizer') and delivery_busy)):
            self.pushToast(tr('当前有任务正在使用该组件，请等待完成后再卸载。'), 'warning')
            return
        if not any(row['id'] == component_id and row.get('can_remove') for row in self.state.rows):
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
            if component_id in ('jizura_pv', 'pv_jianying', 'pv_midivisualizer') and (dlv := self.loaded_panel('delivery')) is not None:
                dlv.invalidate_jizura_status()
            self.refresh()
        self._component_work.start('component-remove', work, finish, route='components')

    def _update_rows(self):
        self._rows.replace_rows(self.state.component_browser_rows)
        self.componentCardsChanged.emit()
        self.selectionChanged.emit()
        self.componentTaskPlanChanged.emit()

    def _component_draft_key(self):
        draft = self.state.draft
        fields = draft.fields
        return (draft.voice_mode, draft.separator_model, draft.roformer_device, fields['target'],
                fields['recognize_lyrics'], fields['language'], bool(fields['project_formats']),
                draft.injecting, draft.injection_timbre)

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
        changed = self.state.select(component_id)
        if changed:
            self.selectionChanged.emit()
        if component_id and self.state.selected_id == component_id:
            self._component_inspection_revision = int(
                getattr(self, '_component_inspection_revision', 0)) + 1
            self.componentInspectionRequested.emit()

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
        if self._notice:
            self._notice = ''
            self.activityChanged.emit()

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

        def scan(stop, _send):
            from vwa.app import component_operations as components
            return components.catalog(runtime, check=stop.is_set, onnx_precision=precision,
                                      include_disk_usage=disk_usage)

        self._catalog.start('component-scan', scan, finish)

    @Slot(result='QVariantMap')
    def refreshPreparationPlan(self):
        """Ensure component readiness is populated synchronously before starting preparation."""
        from vwa.app import component_operations as components
        if not self.state.rows and not self._closed:
            try:
                rows = components.catalog(
                    self.state.runtime,
                    onnx_precision=self.state.onnx_precision,
                    include_disk_usage=False,
                )
                self.state.set_catalog(self.state.runtime, rows, onnx_precision=self.state.onnx_precision)
                self._catalog_has_disk_usage = False
                self._update_rows()
            except Exception:
                logging.getLogger(__name__).warning("Component preflight failed", exc_info=True)
        return self.componentTaskPlan

    @Slot(str)
    def installComponentBundle(self, bundle_id):
        if self.componentBusy or self.loading or self._closed:
            return
        from vwa.app.component_bundles import STARTER_BUNDLE_IDS
        bundles = self.coreStarterSetup['bundles'] if bundle_id in STARTER_BUNDLE_IDS else self.componentBundles
        bundle = next((row for row in bundles if row['id'] == bundle_id), None)
        if not bundle or not bundle.get('can_install'):
            return
        if bundle.get('low_space'):
            from vwa.app.i18n import tr
            self.pushToast(tr('磁盘可用空间不足，无法一键安装「{0}」，请先清理空间。', tr(bundle['title'])), 'warning')
            return
        queue = list(bundle.get('installable_ids') or ())
        if not queue:
            return
        self._bundle_state = {
            'id': bundle['id'],
            'title': bundle['title'],
            'pending': queue,
            'step': 0,
            'total': len(queue),
        }
        self._advance_bundle_queue()

    @Slot()
    def installMissingPreparationComponents(self):
        if self.componentBusy or self.loading or self._closed:
            return
        plan = self.componentTaskPlan
        if not plan.get('ready'):
            plan = self.refreshPreparationPlan()
        rows = {row['id']: row for row in self.state.rows}
        queue = [
            key for key in plan.get('missingIds', ())
            if key in rows and rows[key].get('can_install')
        ]
        if not queue:
            self.openStageTool('components', 'processing')
            return
        self.openStageTool('components', 'processing')
        if len(queue) == 1:
            self.installPreparationComponent(queue[0])
            return
        from vwa.app.i18n import tr
        self._bundle_state = {
            'id': 'preparation_missing',
            'title': tr('当前准备所需组件'),
            'pending': queue,
            'step': 0,
            'total': len(queue),
        }
        self._advance_bundle_queue()

    def _advance_bundle_queue(self):
        state = self._bundle_state or {}
        pending = list(state.get('pending') or ())
        if not pending:
            return False
        next_id = pending.pop(0)
        state['pending'] = pending
        state['step'] = int(state.get('step') or 0) + 1
        self._bundle_state = state
        previous_query = self.state.query
        if previous_query:
            self.setQuery('')
        self.selectComponent(next_id)
        if previous_query:
            self.setQuery(previous_query)
        if self.state.selected_id != next_id:
            self._bundle_state = {}
            self.componentWorkChanged.emit()
            return False
        self.componentWorkChanged.emit()
        self._start_component('install', force=False)
        return True

    @Slot()
    def installSelected(self):
        self._start_component('install', force=self.state.selected.get('status') == 'ready')

    @Slot()
    def verifySelected(self):
        self._start_component('verify')

    def _start_component(self, action, *, force=False, source=None):
        from vwa.app import component_operations as components
        if self.componentBusy or self.loading or self._closed:
            return
        request = self.state.begin(action, force=force)
        if request is None:
            return
        if source is not None:
            from dataclasses import replace
            request = replace(request, source=source)
            self.state.active = request
        if self._notice:
            self._notice = ''
            self.activityChanged.emit()

        latest_phase = 'verify' if action == 'verify' else 'download'
        known_sources = {'auto', *(value for _, value in self.state.source_options)}

        def progress(value):
            nonlocal latest_phase
            latest_phase = phase(value.get('phase')) or latest_phase
            msg = str(value.get('message') or '')
            if self._bundle_state.get('id') and self._bundle_state.get('total', 0) > 1:
                msg = f"[{self._bundle_state['step']}/{self._bundle_state['total']}] {msg}"
            if self.state.progress(value['operation_id'], value['done'], value['total'], msg):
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
                if request.component_id in ('jizura_pv', 'pv_jianying', 'pv_midivisualizer') and (dlv := self.loaded_panel('delivery')) is not None:
                    dlv.invalidate_jizura_status()
            self.state.complete(request.operation_id, status, message)
            self.componentCardsChanged.emit()
            self.selectionChanged.emit()
            bundle = self._bundle_state or {}
            if bundle.get('id') and request.action == 'install':
                if status == 'succeeded' and bundle.get('pending') and not self._exit_when_idle:
                    if self._advance_bundle_queue():
                        return
                bundle_title = bundle.get('title', '')
                self._bundle_state = {}
                self.componentWorkChanged.emit()
                if status == 'succeeded' and bundle_title:
                    from vwa.app.i18n import tr
                    self.pushToast(tr('已下齐套件：{0}', tr(bundle_title)), 'success')
            if not self._exit_when_idle:
                self.refresh()

        runner = getattr(sys.modules.get(type(self).__module__), '_component_result', _component_result)
        started = self._component_work.start('component', lambda stop, send: runner(request, stop, send), finish, progress,
                         label='正在准备组件…', facts={'component': request.component_id, 'runtime': request.runtime
                             if request.component_id == 'roformer' else '', 'action': request.action,
                             'source': request.source if request.action == 'install' else ''},
                         outcome=lambda value: value[:2])
        if not started:
            self.state.complete(request.operation_id, 'failed', '已有正在执行的组件操作，请稍候。')
            self.componentWorkChanged.emit()

    @Slot()
    def cancelOperation(self):
        if self._bundle_state:
            self._bundle_state['pending'] = []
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
    @Slot(bool)
    def refreshTasks(self, force=True):
        """Refresh the task library on the read lane.

        ``force=True`` (mutations, explicit refresh) queues at most one follow-up
        scan when a scan is already running. ``force=False`` is the soft route
        refresh: an in-flight scan already has fresh results, so it is neither
        restarted nor queued a second time.
        """
        if self._closed:
            return
        if self._read.kind:
            if force:
                self._rescan = True
            return
        self._rescan = False

        def finish(value, error):
            rescan, self._rescan = self._rescan, False
            rows, indexes = value if isinstance(value, tuple) and len(value) == 2 else (value, None)
            if error is not None:
                if not isinstance(error, InterruptedError):
                    self._error(error)
                if rescan and not self._closed and self.state.route == 'results':
                    self.refreshTasks(force=True)
                return
            if indexes is not None:
                self.state.set_task_rows(rows, indexes=indexes)
            else:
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
            if rescan and not self._closed and self.state.route == 'results':
                self.refreshTasks(force=True)

        initial = not self.state.task_rows

        def work(stop, send):
            if initial:
                send(quick_results.cached_scan())
            rows = quick_results.scan(stop.is_set)
            return rows, (_build_task_indexes(rows) if _build_task_indexes is not None else None)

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
            on_results = self.state.route == 'results'
            if error is None:
                if on_results:
                    self.state.set_task_detail(job_id, value)
            elif (not isinstance(error, InterruptedError) and self.state.selected_task_id == job_id
                  and on_results):
                self.state.set_task_detail(job_id, {})
                self._error(error)
            next_job, self._next_detail = self._next_detail, None
            if next_job is not None and on_results:
                self._request_detail(next_job)

        self._detail_job_id = job_id
        def work(stop, _send):
            return quick_results.detail(job_id, stop.is_set, include_history=True)

        if not self._details.start('detail', work, finish):
            self._detail_job_id = ''

    # --- Two-phase navigation: accept immediately, settle/hydrate on the next tick ---

    def _cancel_results_reads(self):
        """Drop scan/detail work for the results page we are leaving."""
        self._next_detail = None
        if self._read.kind:
            self._rescan = True
            self._read.cancel()
        if self._details.kind:
            self._details.cancel()

    def _stop_previous_route(self, previous):
        """Stop fast preview/audio work synchronously before the navigation signal."""
        if previous == 'audio_mixdown':
            if (mix := self.loaded_panel('mixdown')) is not None:
                mix.leave()
        elif previous == 'chorus':
            if (ch := self.loaded_panel('chorus')) is not None:
                ch.leave()
        elif previous == 'tuning':
            if (tn := self.loaded_panel('tuning')) is not None:
                tn.stopReviewAudio()
        elif previous == 'results':
            self._cancel_results_reads()

    @Slot(str, result=int)
    def begin_navigation(self, destination, *, tuning_source=None, skip_song_apply=False):
        """Phase 1: validate/accept the route, stop fast previews and notify QML now.

        Returns the new monotonic navigation generation (0 when the request is
        ignored or is a plain same-route click). Disk flushes, page hydration and
        task refreshes never run here; they run from :meth:`settle_navigation` on
        the next event-loop tick so the click frame stays free.
        """
        if self._closed:
            return 0
        if destination == 'tuning_workshop':
            self.setTuningTab(1)
            destination = 'tuning'
        previous = self.state.route
        if destination == 'project_convert' and previous != destination:
            self._convert_return = self.state.return_route if previous == 'components' else previous
        changed = self.state.navigate(destination)
        route = self.state.route
        same_route_reload = False
        if not changed:
            # Only an explicit tuning_source on the current tuning route re-applies.
            resolved = resolve_route(destination)
            if (resolved is None or resolved.canonical_id != previous or previous != 'tuning'
                    or tuning_source is None):
                return 0
            same_route_reload = True
        self._navigation_generation += 1
        generation = self._navigation_generation
        if changed:
            self._stop_previous_route(previous)
            if skip_song_apply and not same_route_reload:
                self.songs.mark_applied(route)
        self.navigationChanged.emit()
        skip_apply = skip_song_apply and not same_route_reload
        QTimer.singleShot(0, lambda: self._settle_scheduled(
            previous, route, generation, tuning_source, skip_apply))
        return generation

    def _settle_scheduled(self, previous, route, generation, tuning_source, skip_song_apply):
        try:
            self.settle_navigation(previous, route, generation,
                                   tuning_source=tuning_source, skip_song_apply=skip_song_apply)
        except Exception as error:
            _LOG.exception('Navigation settle failed for %s (generation %s)', route, generation)
            if not self._closed:
                self._error(error)

    def _flush_previous_route(self, previous):
        """Move the left page's pending disk writes onto the flush lane.

        Returns True while that lane still has work; hydration must wait for it.
        """
        if previous in ('video_mixdown', 'publishing'):
            if (dlv := self.loaded_panel('delivery')) is not None:
                dlv.flush_async(self._navigation_work)
        elif previous == 'tuning':
            if (tn := self.loaded_panel('tuning')) is not None:
                tn.flush_draft_async(self._navigation_work)
        return bool(self._navigation_work.kind)

    def settle_navigation(self, previous, route, generation, *, tuning_source=None, skip_song_apply=False):
        """Phase 2 (next event-loop tick): flush the page left, then hydrate if current.

        The background draft flush must finish before hydration reads the project
        (a same-route tuning_source reload, results file groups, ...). When the
        flush lane is busy a continuation from ``_navigation_work.changed``
        completes the settle after re-checking generation and route.
        """
        if self._closed or generation != self._navigation_generation or self.state.route != route:
            return False
        if generation <= self._settled_navigation_generation:
            return False
        self._settled_navigation_generation = generation
        context = {'previous': previous, 'route': route, 'generation': generation,
                   'tuning_source': tuning_source, 'skip_song_apply': skip_song_apply}
        self._pending_navigation = context
        if self._flush_previous_route(previous):
            return True
        self._pending_navigation = None
        return self._complete_navigation_settle(context)

    def _navigation_flush_done(self):
        """Continue a settle that was waiting for the background draft flush."""
        context = self._pending_navigation
        if context is None or self._closed or self._navigation_work.kind:
            return
        if (context['generation'] != self._navigation_generation
                or self.state.route != context['route']):
            self._pending_navigation = None
            return
        # A flush that could not start while the lane was busy is retried once
        # the earlier job finished; otherwise this is a no-op and settle completes.
        if self._flush_previous_route(context['previous']):
            return
        self._pending_navigation = None
        try:
            self._complete_navigation_settle(context)
        except Exception as error:
            _LOG.exception('Navigation settle continuation failed for %s', context['route'])
            if not self._closed:
                self._error(error)

    def _complete_navigation_settle(self, context):
        """Hydrate and enter the route; caller has already verified generation."""
        route, generation = context['route'], context['generation']
        if self._closed or generation != self._navigation_generation or self.state.route != route:
            return False
        if context['skip_song_apply']:
            self.songs.mark_applied(route)
        else:
            self.hydrate_route(route, generation, tuning_source=context['tuning_source'])
        if self._closed or generation != self._navigation_generation or self.state.route != route:
            return False
        if route == 'audio_mixdown':
            self._mixdown.enter()
        elif route == 'results':
            self._invalidate_task_safety(emit=False)
            self._schedule_task_safety()
        self._route_refresh_timer.start()
        return True

    def hydrate_route(self, route, generation, *, tuning_source=None):
        """Apply route data to its page only while the generation/route is still current."""
        if self._closed or generation != self._navigation_generation or self.state.route != route:
            return False
        self.songs.apply_to_page(route, tuning_source=tuning_source, generation=generation)
        return True

    def _refresh_visible_route(self):
        """Debounced route refresh. Results scans are soft: never queue a blind rescan."""
        route = self.state.route
        if route == 'results':
            self.refreshTasks(False)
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
        from vwa.state import task_actions_service as _task_actions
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
            self.state.preparation_task['completed_draft_revision'] = (
                self.state.draft.revision if view.get('state') == 'done' else -1
            )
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
            try:
                from vwa.preparation.pipeline import ensure_merged_review_ustx
                ensure_merged_review_ustx(job, index=False)
            except (OSError, ValueError):
                pass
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
        from vwa.state import task_actions_service as _task_actions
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
                self._delivery.pick('mix_audio_path', QUrl.fromLocalFile(strip_extended_prefix(target)))
                selected = str(self._delivery.view.get('mix_audio_path') or '')
                if not selected or Path(selected).expanduser().resolve() != target:
                    raise ValueError('未能把混音文件带入交付页。')
            except (OSError, TypeError, ValueError) as failure:
                self._error(failure)
                return
            self.navigate('video_mixdown', skip_song_apply=True)

        self._handoff_work.start('mixdown-handoff', work, finish)

    def _checked_artifact(self, artifact_id, *, route=None, expected_action=None, open_review=False):
        from vwa.state import task_actions_service as _task_actions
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
                    self._error(ValueError('请选择“校对与快速调教”支持且已核验的工程。'))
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
            self._mutate_task('canDelete', expected_id, quick_results.delete, '删除任务', release_idle=True)

    def _mutate_task(self, capability, expected_id, command, action, *, release_idle=False):
        job = self._mutation_job(expected_id, capability, action)
        if job is None:
            return
        if release_idle:
            self._release_idle_references([job])

        def finish(_value, error):
            if release_idle and error is None:
                current = self.songs.current.get('id', '')
                try:
                    if current and Path(current).resolve() == Path(job).resolve() and not Path(current).is_dir():
                        self.songs._set_job(None, persist=False)
                except OSError:
                    pass
                self.songs.refreshRecent()
            if error is not None:
                self._error(error)
            if not self._exit_when_idle:
                self.refreshTasks()

        self._start_task_mutation('task-edit', job, action + '…', lambda _stop, _send: command(job), finish)

    def _open_converted_in_tuning(self, path_str):
        if self._closed or not path_str:
            return
        self.navigate('tuning', skip_song_apply=True)
        self._tuning.chooseProject(QUrl.fromLocalFile(strip_extended_prefix(path_str)))

    def _open_converted_in_chorus(self, path_str):
        if self._closed or not path_str:
            return
        self.navigate('chorus', skip_song_apply=True)
        self._chorus.importScore(QUrl.fromLocalFile(strip_extended_prefix(path_str)))
