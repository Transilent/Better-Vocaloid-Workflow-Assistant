"""Pure-Python update, channel, migration & failure-feedback helpers for QuickSupport.

Zero Qt imports and zero eager heavy imports so startup and L0 pure-Python tests stay clean.
"""
from __future__ import annotations

from pathlib import Path

from vwa.app import updater
from vwa.app.support_info import (
    build_feedback_url,
    build_structured_failure_title,
    compact_os_tag,
    feedback_category_for_failure,
)
from vwa.app.updater_errors import classify_update_error, format_update_error


def classify_and_format_update_error(
    error,
    *,
    release: dict,
    pending_version: str,
    stage: str = '',
) -> tuple[str, str, bool]:
    code = classify_update_error(error)
    rolled_back = bool(getattr(error, 'rolled_back', False))
    version = str(release.get('version') or pending_version or '')
    message = format_update_error(code, rolled_back=rolled_back, version=version, stage=stage)
    return code, message, rolled_back


def can_start_silent_download(
    *,
    silent_lane_kind: str,
    worker_kind: str,
    update_plan,
    installed_quick: bool,
    release,
    auto_download: bool,
    force: bool = False,
) -> bool:
    if (silent_lane_kind or worker_kind == 'update-download'
            or update_plan is not None
            or not installed_quick
            or not isinstance(release, dict) or not release.get('available')
            or not isinstance(release.get('update'), dict)):
        return False
    if not force and not auto_download:
        return False
    return True


def check_release_work(source: str, channel: str | None, stop):
    return updater.check_release(
        source,
        channel=channel,
        check=stop.is_set,
        timeout=5,
    )


def prepare_silent_download_work(release: dict, source: str, total_bytes: int, stop, yield_event, send):
    def check_cancel():
        return stop.is_set() or yield_event.is_set()

    def report(done, total, _message):
        send({'done': int(done or 0), 'total': int(total or total_bytes or 0)})

    return updater.prepare_update(
        release, source, report, check=check_cancel, workers=1,
    )


def prepare_update_work(release: dict, source: str, stop, send):
    def progress(done, total, message):
        phase = 'verify' if message.startswith(('正在校验', '下载完成')) else 'download'
        send({
            'done': done,
            'total': total if phase == 'download' else 0,
            'message': message,
            'phase': phase,
            'unit': 'bytes',
        })

    return updater.prepare_update(release, source, progress, check=stop.is_set)


def validate_legacy_migration_dirs(source_path: str | Path, target_path: str | Path) -> tuple[Path, Path] | None:
    from vwa.app.data_migration import is_legacy_flat_root

    source = Path(source_path).resolve()
    target = Path(target_path).resolve()
    if source.is_relative_to(target) or target.is_relative_to(source) or not is_legacy_flat_root(source):
        return None
    return source, target


def build_failure_feedback_url_for_issue(
    *,
    version: str,
    backend: str,
    host: str,
    area: str,
    install_mode: str,
    ui_language: str,
    source: str,
    issue: dict,
    extra_terms: list[str],
) -> str:
    category = feedback_category_for_failure(
        issue.get('kind', ''), issue.get('phase', ''), issue.get('code', ''),
    )
    title = build_structured_failure_title(issue, extra_terms=extra_terms)
    return build_feedback_url(
        version=version,
        backend=backend,
        host=host,
        category=category,
        area=area,
        install=install_mode,
        os_tag=compact_os_tag(),
        lang=ui_language,
        source=source,
        op_id=str(issue.get('id') or ''),
        error_code=str(issue.get('code') or ''),
        title=title,
        extra_terms=extra_terms,
    )
