"""Qt Quick bridge for V2 in-app feedback submission and local ticket progress tracking."""
from __future__ import annotations

from datetime import datetime, timezone
import getpass
from pathlib import Path
import platform
import sys
import uuid

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot, qVersion
from PySide6.QtGui import QGuiApplication

from vwa.app.common import DATA_ROOT, ROOT, environment_value
from vwa.app.feedback_client import (
    FEEDBACK_API_BASE,
    FeedbackSubmitError,
    LocalTicketStore,
    fetch_ticket_statuses,
    inspect_bundle_preview,
    submit_app_feedback,
)
from vwa.app.i18n import tr
from vwa.app.operation_diagnostics import export_diagnostic_bundle
from vwa.app.support_info import (
    FEEDBACK_BASE_URL,
    FEEDBACK_CATEGORIES,
    FEEDBACK_SCHEMA_VERSION,
    build_feedback_url,
    build_structured_failure_title,
    compact_os_tag,
    feedback_category_for_failure,
    infer_feedback_area,
    infer_feedback_host,
    normalize_feedback_backend,
)
from vwa.app.vwa_paths import LAYOUT, effective_data_root
from vwa.state.task_store import format_size
from vwa.ui.quick_work import WorkerLane


def _feedback_staging_path(data_root: Path) -> Path:
    folder = Path(data_root) / 'cache/feedback-staging'
    folder.mkdir(parents=True, exist_ok=True)
    return folder / 'vwa-diagnostics.zip'


class QuickFeedbackBridge(QObject):
    """Owns in-app V2 feedback dialog state, PoW upload lane, and 'My Feedback' tracker."""

    dialogChanged = Signal()
    ticketsChanged = Signal()

    def __init__(self, support, *, data_root: Path | None = None, api_base: str = FEEDBACK_API_BASE):
        super().__init__(support)
        self._support = support
        self._data_root = Path(data_root) if data_root is not None else effective_data_root(ROOT)
        self._api_base = str(api_base or FEEDBACK_API_BASE).rstrip('/')
        self._store = LocalTicketStore(self._data_root)
        self._submit_lane = WorkerLane(self, 'vwa-feedback-submit')
        self._status_lane = WorkerLane(self, 'vwa-feedback-status')
        self._dialog = self._empty_dialog()
        self._tickets_busy = False
        self._tickets_message = ''
        self._tickets_cache = self._project_tickets()
        self._idempotency_key = ''

    def _empty_dialog(self) -> dict:
        return {
            'open': False,
            'category': 'bug',
            'title': '',
            'description': '',
            'contact': '',
            'source': 'app_settings',
            'area': '',
            'code': '',
            'op': '',
            'version': str(getattr(self._support, 'version', '') or ''),
            'backend': '',
            'host': '',
            'install': '',
            'os': '',
            'lang': '',
            'attachBundle': True,
            'bundleBusy': False,
            'bundleReady': False,
            'bundlePath': '',
            'bundleSizeLabel': '',
            'bundleFileCount': 0,
            'bundleFiles': [],
            'bundleSummary': '',
            'screenshotPath': '',
            'screenshotName': '',
            'submitting': False,
            'progressMessage': '',
            'error': '',
            'fallbackUrl': '',
            'submittedTicketId': '',
            'submittedTrackUrl': '',
        }

    def _project_tickets(self) -> list[dict]:
        version = str(getattr(self._support, 'version', '') or '')
        rows = self._store.public_rows(current_version=version)
        for row in rows:
            row['status_label'] = tr(row['status_label'])
            if row.get('can_upgrade') and row.get('resolved_version'):
                row['action_label'] = tr('升级到 {0}', row['resolved_version'])
            elif row.get('action_label'):
                row['action_label'] = tr(row['action_label'])
        return rows

    def _reload_tickets_cache(self) -> None:
        self._tickets_cache = self._project_tickets()
        self.ticketsChanged.emit()

    @Property(bool, notify=dialogChanged)
    def dialogOpen(self) -> bool:
        return bool(self._dialog['open'])

    @Property('QVariantMap', notify=dialogChanged)
    def dialog(self) -> dict:
        return dict(self._dialog)

    @Property('QVariantList', notify=ticketsChanged)
    def tickets(self) -> list[dict]:
        return list(self._tickets_cache)

    @Property(bool, notify=ticketsChanged)
    def ticketsBusy(self) -> bool:
        return bool(self._tickets_busy)

    @Property(str, notify=ticketsChanged)
    def ticketsMessage(self) -> str:
        return self._tickets_message

    @Property(int, notify=ticketsChanged)
    def unreadCount(self) -> int:
        return sum(1 for row in self._tickets_cache if row.get('has_unread'))

    @Slot(str, result=str)
    def text(self, message: str) -> str:
        return tr(message)

    def _install_mode(self) -> str:
        return str(getattr(LAYOUT, 'mode', '') or '')

    def _feedback_backend(self) -> str:
        status = getattr(self._support.owner, 'shellStatus', None)
        accel = str(status.get('accelerator') or '') if isinstance(status, dict) else ''
        return normalize_feedback_backend(accel)

    def _feedback_host(self) -> str:
        owner = self._support.owner
        loader = getattr(owner, 'loaded_panel', None)
        tuning = loader('tuning') if callable(loader) else None
        if tuning is not None:
            view = getattr(tuning, 'view', None)
            if isinstance(view, dict):
                fmt = str(view.get('format') or '')
                if fmt:
                    return infer_feedback_host(
                        fmt, svp_version='sv2_native' if view.get('sv2Native') else 'sv1_compat'
                    )
        prep = getattr(owner, 'preparation', None)
        if isinstance(prep, dict):
            fmts = prep.get('project_formats') or ()
            if fmts:
                return infer_feedback_host(str(fmts[0]), svp_version=str(prep.get('svp_version') or ''))
        return ''

    def _active_area(self, issue: dict | None = None) -> str:
        raw_route = getattr(self._support.owner, 'route', '')
        route = raw_route if isinstance(raw_route, str) else ''
        if isinstance(issue, dict) and issue:
            return infer_feedback_area(
                route=str(issue.get('route') or route),
                kind=str(issue.get('kind') or ''),
                phase=str(issue.get('phase') or ''),
            )
        return infer_feedback_area(route=route)

    def _issue_private_terms(self) -> list[str]:
        terms = [Path.home().name]
        try:
            terms.append(getpass.getuser())
        except OSError:
            pass
        owner = self._support.owner
        songs = getattr(owner, 'songs', None)
        current = getattr(songs, 'current', None)
        draft = getattr(owner, 'preparation', None)
        names = [
            current.get('title', '') if isinstance(current, dict) else '',
            Path(draft.get('music_path', '')).name if isinstance(draft, dict) and draft.get('music_path') else '',
        ]
        terms.extend(name for name in names if name)
        terms.extend(Path(name).stem for name in names if name)
        return terms

    def _open_url(self, url: str) -> None:
        self._support._open_external_url(url)

    def _build_env_summary(self) -> str:
        windows = sys.getwindowsversion() if sys.platform == 'win32' else None
        system = (f'Windows {11 if windows.build >= 22000 else 10} (build {windows.build})'
                  if windows else platform.platform())
        install = self._install_mode()
        backend = self._feedback_backend() or 'cpu'
        host = self._feedback_host() or '-'
        return '\n'.join((
            f'VWA: {self._support.version} ({install})',
            f'Qt Quick: {qVersion()}',
            f'Backend: {backend} · Host: {host}',
            f'OS: {system} ({platform.machine()})',
            f'UTC: {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}',
        ))

    def _prefilled_web_url(self) -> str:
        return build_feedback_url(
            version=self._dialog['version'],
            backend=self._dialog['backend'],
            host=self._dialog['host'],
            category=self._dialog['category'],
            area=self._dialog['area'],
            install=self._dialog['install'],
            os_tag=self._dialog['os'],
            lang=self._dialog['lang'],
            source=self._dialog['source'],
            op_id=self._dialog['op'],
            error_code=self._dialog['code'],
            title=self._dialog['title'],
            extra_terms=self._issue_private_terms(),
        )

    def _open_with_context(
        self,
        *,
        category: str,
        title: str,
        source: str,
        issue: dict | None = None,
    ) -> None:
        cat = str(category or 'bug').strip().lower()
        if cat not in FEEDBACK_CATEGORIES:
            cat = 'bug'
        self._idempotency_key = str(uuid.uuid4())
        self._dialog = self._empty_dialog()
        self._dialog.update(
            open=True,
            category=cat,
            title=str(title or '').strip()[:140],
            source=str(source or 'app_settings'),
            area=self._active_area(issue),
            code=str((issue or {}).get('code') or ''),
            op=str((issue or {}).get('id') or ''),
            version=str(self._support.version or ''),
            backend=self._feedback_backend(),
            host=self._feedback_host(),
            install=self._install_mode(),
            os=compact_os_tag(),
            lang=str(self._support.state.values.get('ui_language') or ''),
            attachBundle=True,
        )
        self.dialogChanged.emit()
        self.prepareBundle()

    @Slot()
    @Slot(str)
    @Slot(str, str)
    @Slot(str, str, str)
    def openDialog(self, category='bug', title='', source='app_settings'):
        self._open_with_context(category=category, title=title, source=source, issue=None)

    @Slot()
    @Slot(str)
    def openFailureDialog(self, source='app_diagnostics'):
        owner = self._support.owner
        issue = getattr(owner, 'latestOperationIssue', None)
        if not isinstance(issue, dict) or not issue.get('id'):
            issue = self._support.journal.latest_failure() or {}
        category = feedback_category_for_failure(
            issue.get('kind', ''), issue.get('phase', ''), issue.get('code', '')
        )
        title = build_structured_failure_title(issue, extra_terms=self._issue_private_terms())
        self._open_with_context(category=category, title=title, source=source, issue=issue)

    @Slot()
    def closeDialog(self):
        if self._dialog.get('submitting'):
            self.cancelSubmit()
        if self._dialog['open']:
            self._dialog['open'] = False
            self.dialogChanged.emit()

    @Slot(str, 'QVariant')
    def setField(self, key: str, value):
        if key in ('title', 'description', 'contact'):
            self._dialog[key] = str(value or '')
            self._dialog['error'] = ''
            self.dialogChanged.emit()
        elif key == 'category':
            cat = str(value or 'bug').strip().lower()
            if cat in FEEDBACK_CATEGORIES:
                self._dialog['category'] = cat
                if cat == 'feature' and (self._dialog['op'] or self._dialog['code']):
                    self._dialog.update(op='', code='', fallbackUrl='', bundleReady=False,
                                        bundlePath='', bundleSizeLabel='', bundleFileCount=0,
                                        bundleFiles=[], bundleSummary='')
                    if self._dialog['attachBundle']:
                        self.prepareBundle()
                self.dialogChanged.emit()
        elif key == 'attachBundle':
            attach = bool(value)
            self._dialog['attachBundle'] = attach
            self.dialogChanged.emit()
            if attach and not self._dialog['bundleReady'] and not self._dialog['bundleBusy']:
                self.prepareBundle()

    @Slot(QUrl)
    def chooseScreenshot(self, url: QUrl):
        if not url.isLocalFile():
            return
        path = Path(url.toLocalFile())
        if not path.is_file():
            self._dialog['error'] = tr('找不到所选截图文件。')
            self.dialogChanged.emit()
            return
        if path.suffix.lower() not in ('.png', '.jpg', '.jpeg', '.webp'):
            self._dialog['error'] = tr('仅支持 PNG / JPG / WebP 截图。')
            self.dialogChanged.emit()
            return
        if path.stat().st_size > 5 * 1024 * 1024:
            self._dialog['error'] = tr('截图大小不能超过 5 MB。')
            self.dialogChanged.emit()
            return
        self._dialog.update(screenshotPath=str(path), screenshotName=path.name, error='')
        self.dialogChanged.emit()

    @Slot()
    def clearScreenshot(self):
        self._dialog.update(screenshotPath='', screenshotName='')
        self.dialogChanged.emit()

    @Slot()
    def prepareBundle(self):
        if self._submit_lane.kind or not self._dialog['open']:
            return
        target = _feedback_staging_path(self._data_root)
        summary_text = self._build_env_summary()
        latest_failure = None
        if self._dialog['op']:
            latest_failure = {
                'id': self._dialog['op'],
                'area': self._dialog['area'],
                'code': self._dialog['code'],
            }
        bundle_meta = {
            'app_version': self._dialog['version'],
            'install_mode': self._dialog['install'],
            'os': self._dialog['os'],
            'backend': self._dialog['backend'],
            'host': self._dialog['host'],
            'ui_language': self._dialog['lang'],
            'latest_failure': latest_failure,
        }
        hint_fn = getattr(self._support, '_failed_job_hint', None)
        failed_job_dir = hint_fn() if callable(hint_fn) else ''
        self._dialog.update(bundleBusy=True, bundleReady=False, error='')
        self.dialogChanged.emit()

        def work(_stop, _send):
            from vwa.preparation import check_dependencies
            export_diagnostic_bundle(
                target,
                summary_text,
                root=DATA_ROOT,
                dependency_check=check_dependencies.check,
                bundle_meta=bundle_meta,
                failed_job_dir=failed_job_dir,
            )
            return inspect_bundle_preview(target)

        def finish(preview, error):
            self._dialog['bundleBusy'] = False
            if latest_failure and not self._dialog['op']:
                # The category changed while exporting the failure context.
                if self._dialog['attachBundle']:
                    self.prepareBundle()
                self.dialogChanged.emit()
                return
            if error is not None or not isinstance(preview, dict) or not preview.get('ready'):
                self._dialog.update(
                    bundleReady=False,
                    bundlePath='',
                    bundleSizeLabel='',
                    bundleFileCount=0,
                    bundleFiles=[],
                    bundleSummary='',
                )
            else:
                self._dialog.update(
                    bundleReady=True,
                    bundlePath=str(preview['path']),
                    bundleSizeLabel=format_size(preview['size_bytes']),
                    bundleFileCount=int(preview['file_count']),
                    bundleFiles=list(preview['files']),
                    bundleSummary=str(preview['summary_excerpt']),
                )
            self.dialogChanged.emit()

        self._submit_lane.start('feedback-prepare-bundle', work, finish)

    @Slot()
    def submit(self):
        if self._dialog['submitting'] or self._submit_lane.kind:
            return
        desc = str(self._dialog.get('description') or '').strip()
        if not desc:
            self._dialog['error'] = tr('请先简要描述遇到的问题或建议。')
            self.dialogChanged.emit()
            return
        fields = {
            'schema': str(FEEDBACK_SCHEMA_VERSION),
            'source': self._dialog['source'],
            'category': self._dialog['category'],
            'version': self._dialog['version'],
            'install': self._dialog['install'],
            'os': self._dialog['os'],
            'backend': self._dialog['backend'],
            'host': self._dialog['host'],
            'area': self._dialog['area'],
            'code': self._dialog['code'],
            'op': self._dialog['op'],
            'lang': self._dialog['lang'],
            'title': str(self._dialog.get('title') or '').strip(),
            'description': desc,
            'contact': str(self._dialog.get('contact') or '').strip(),
        }
        bundle_path = Path(self._dialog['bundlePath']) if (
            self._dialog['attachBundle'] and self._dialog['bundleReady'] and self._dialog['bundlePath']
        ) else None
        shot_path = Path(self._dialog['screenshotPath']) if self._dialog['screenshotPath'] else None
        api_base = self._api_base
        idem = self._idempotency_key or str(uuid.uuid4())
        fallback_web_url = self._prefilled_web_url()

        self._dialog.update(
            submitting=True,
            progressMessage=tr('正在连接反馈服务…'),
            error='',
            fallbackUrl='',
        )
        self.dialogChanged.emit()

        def work(stop, send):
            return submit_app_feedback(
                fields,
                bundle_path=bundle_path,
                screenshot_path=shot_path,
                api_base=api_base,
                cancel_check=stop.is_set,
                progress=lambda msg: send({'message': msg}),
                idempotency_key=idem,
            )

        def on_progress(info):
            if isinstance(info, dict) and info.get('message'):
                self._dialog['progressMessage'] = tr(str(info['message']))
                self.dialogChanged.emit()

        def finish(result, error):
            self._dialog['submitting'] = False
            self._dialog['progressMessage'] = ''
            if isinstance(error, InterruptedError):
                self._dialog['error'] = tr('已取消提交。')
                self.dialogChanged.emit()
                return
            if error is not None:
                if isinstance(error, FeedbackSubmitError):
                    self._dialog['error'] = str(error)
                    if error.should_fallback:
                        self._dialog['fallbackUrl'] = fallback_web_url
                else:
                    self._dialog['error'] = tr('提交反馈失败：{0}', str(error)[:240])
                    self._dialog['fallbackUrl'] = fallback_web_url
                self.dialogChanged.emit()
                return
            ticket_id = str(result.get('ticket_id') or '')
            status_token = str(result.get('status_token') or '')
            track_url = str(result.get('track_url') or '')
            created_at = str(result.get('created_at') or '')
            self._store.add_ticket(
                ticket_id=ticket_id,
                status_token=status_token,
                title=fields['title'] or fields['description'][:64],
                category=fields['category'],
                area=fields['area'],
                created_at=created_at,
                track_url=track_url,
            )
            self._dialog.update(
                submittedTicketId=ticket_id,
                submittedTrackUrl=track_url or self._store.track_url_for(ticket_id),
                error='',
                fallbackUrl='',
            )
            self._idempotency_key = str(uuid.uuid4())
            self._reload_tickets_cache()
            self.dialogChanged.emit()
            if hasattr(self._support.owner, 'pushToast'):
                self._support.owner.pushToast(tr('已提交反馈，工单号：{0}', ticket_id), 'success')

        self._submit_lane.start('feedback-submit', work, finish, on_progress)

    @Slot()
    def cancelSubmit(self):
        self._submit_lane.cancel()

    @Slot()
    def openWebFallback(self):
        url = str(self._dialog.get('fallbackUrl') or '').strip() or self._prefilled_web_url()
        self._open_url(url)

    @Slot()
    @Slot(bool)
    def refreshTickets(self, only_open: bool = False):
        if self._status_lane.kind:
            return
        queryable = self._store.queryable_tickets(only_open=bool(only_open))
        if not queryable:
            self._reload_tickets_cache()
            if not only_open:
                self._tickets_message = tr('暂无可查询进度的反馈记录。')
                self.ticketsChanged.emit()
            return
        self._tickets_busy = True
        if not only_open:
            self._tickets_message = tr('正在刷新处理进度…')
        self.ticketsChanged.emit()
        api_base = self._api_base

        def work(stop, send):
            return fetch_ticket_statuses(queryable, api_base=api_base, cancel_check=stop.is_set, progress=send)

        def progress(message):
            if not only_open:
                self._tickets_message = tr(message)
                self.ticketsChanged.emit()

        def finish(items, error):
            self._tickets_busy = False
            if error is not None:
                if not only_open:
                    self._tickets_message = tr('暂时无法刷新进度：{0}', str(error)[:160])
                self.ticketsChanged.emit()
                return
            updated = self._store.merge_remote_statuses(items or [])
            self._tickets_cache = self._project_tickets()
            if not only_open:
                self._tickets_message = (
                    tr('已更新 {0} 条反馈动态。', updated) if updated else tr('所有反馈进度已是最新。')
                )
            self.ticketsChanged.emit()

        self._status_lane.start('feedback-status-refresh', work, finish, progress)

    @Slot()
    def startupRefreshOpenTickets(self):
        """One-shot lightweight check on startup ONLY when local open tickets exist."""
        if environment_value('VWA_TESTING') == '1':
            return
        if self._store.queryable_tickets(only_open=True):
            self.refreshTickets(True)

    @Slot()
    def markTicketsSeen(self):
        self._store.mark_all_seen()
        self._reload_tickets_cache()

    @Slot(str)
    def copyTicketId(self, ticket_id: str):
        tid = str(ticket_id or '').strip()
        if not tid:
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(tid)
        if hasattr(self._support.owner, 'pushToast'):
            self._support.owner.pushToast(tr('已复制工单号：{0}', tid), 'success')

    @Slot(str)
    def copyTrackUrl(self, ticket_id: str):
        url = self._store.track_url_for(ticket_id) or str(self._dialog.get('submittedTrackUrl') or '')
        if not url:
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(url)
        if hasattr(self._support.owner, 'pushToast'):
            self._support.owner.pushToast(tr('已复制专属进度查询链接（请妥善保存）。'), 'success')

    @Slot(str)
    def openTrackUrl(self, ticket_id: str):
        url = self._store.track_url_for(ticket_id) or str(self._dialog.get('submittedTrackUrl') or '')
        if url:
            self._open_url(url)

    @Slot(str)
    def openGithubIssue(self, url: str):
        clean = str(url or '').strip()
        if clean.startswith('https://github.com/'):
            self._open_url(clean)

    @Slot(str)
    def removeLocalTicket(self, ticket_id: str):
        if self._store.remove_ticket(ticket_id):
            self._reload_tickets_cache()

    @Slot()
    def openMyFeedbackSection(self):
        self.closeDialog()
        self.markTicketsSeen()
        owner = self._support.owner
        if hasattr(owner, 'openSettingsTab'):
            owner.openSettingsTab('about')
        elif hasattr(owner, 'navigate'):
            owner.navigate('updates')

    @Slot(str)
    @Slot(str, str)
    def runTicketAction(self, action_hint: str, resolved_version: str = ''):
        hint = str(action_hint or '').strip()
        owner = self._support.owner
        if hint == 'check_update':
            if hasattr(owner, 'openSettingsTab'):
                owner.openSettingsTab('about')
            elif hasattr(owner, 'navigate'):
                owner.navigate('updates')
            self._support.checkForUpdates()
            if hasattr(owner, 'pushToast'):
                msg = (tr('正在检查新版本 {0}…', resolved_version)
                       if resolved_version else tr('正在检查可用更新…'))
                owner.pushToast(msg, 'info')
        elif hint == 'open_components':
            if hasattr(owner, 'navigate'):
                owner.navigate('components')
        elif hint == 'open_storage':
            if hasattr(owner, 'openSettingsTab'):
                owner.openSettingsTab('storage')
            elif hasattr(owner, 'navigate'):
                owner.navigate('updates')
            self._support.refreshStorage()
        elif hint == 'open_audio_settings':
            if hasattr(owner, 'openSettingsTab'):
                owner.openSettingsTab('hardware')
            elif hasattr(owner, 'navigate'):
                owner.navigate('updates')
        elif hint == 'open_diagnostics':
            self._support.showDiagnostics()
        else:
            self._open_url(FEEDBACK_BASE_URL)
