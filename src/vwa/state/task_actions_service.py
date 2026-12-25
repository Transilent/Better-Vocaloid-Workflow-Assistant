"""Pure Python task safety, preparation/component execution, and artifact-dispatch service (Qt-free)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from vwa.app import component_operations as components
from vwa.app.i18n import tr
from vwa.app.operation_diagnostics import operation_event
from vwa.preparation import preparation_commands as preparation
from vwa.ui import quick_results
from vwa.ui.quick_media_handoff import artifact_identity

_CANCELLABLE_TUNING = frozenset(('tuning-loading', 'tuning-freezing', 'tuning-running',
                                 'tuning-checking-calibration', 'tuning-exporting'))


def dml_adapter_choices() -> list[dict[str, Any]]:
    try:
        from vwa.app import gpu_backend
        rows = gpu_backend.adapter_choices()
    except (ImportError, OSError, RuntimeError, ValueError):
        rows = [{'label': '自动选择', 'value': 'auto'},
                *[{'label': f'适配器 {index}', 'value': index} for index in range(8)]]
    return [
        {'label': tr('自动选择') if row.get('value') == 'auto' else str(row.get('label', '')),
         'value': row.get('value')}
        for row in rows
    ]


def can_cancel(kind: str) -> bool:
    if kind == 'video-register':
        return False
    return (kind in ('component', 'preparation', 'update-download', 'mixdown-export',
                     'mixdown-install', 'mixdown-support-probe') or kind in _CANCELLABLE_TUNING
            or kind.startswith(('delivery-', 'style-board-', 'chorus-', 'convert-', 'project-convert-')))


def component_result(request, stop, send):
    def progress(done, total, message):
        mode = 'verify' if request.action == 'verify' else 'download'
        if request.action == 'install':
            if message.startswith(('正在安装', '正在验证', '正在确认', '正在检查', '正在校验')):
                mode = 'install' if message.startswith('正在安装') else 'verify'
            if mode != 'download':
                total = 0
        send({'operation_id': request.operation_id, 'done': done, 'total': total,
              'message': message, 'phase': mode,
              'unit': 'items' if request.action == 'verify' and (request.component_id in components.CORE_COMPONENT_IDS or request.component_id == 'expression')
                       else 'bytes'})

    if request.action == 'install':
        try:
            components.install(request.component_id, runtime=request.runtime,
                               precision=getattr(request, 'precision', None) or None,
                               source=request.source, force=request.force, progress=progress, check=stop.is_set)
        except InterruptedError:
            return 'cancelled', '安装已取消；可继续使用已保留的下载。', None
        return 'succeeded', '安装完成。', None
    if request.component_id == 'roformer':
        report = components.verify(request.component_id, runtime=request.runtime, progress=progress, check=stop.is_set)
    elif request.component_id == 'roformer_onnx':
        report = components.verify(request.component_id, precision=getattr(request, 'precision', None) or None,
                                   progress=progress, check=stop.is_set)
    else:
        report = components.verify(request.component_id, progress=progress, check=stop.is_set)
    if report.get('verified') is True:
        progress_info = report.get('progress')
        count = (progress_info.get('sha256_checked') if isinstance(progress_info, dict) else None)
        if count is None:
            count = report.get('checked_files') or report.get('complete_files')
        return ('succeeded', tr('完整校验通过，已核对 {0} 个文件。', count) if count else '组件完整校验通过。',
                report)
    if report.get('state') == 'cancelled':
        return 'cancelled', '校验已取消。', report
    problems = report.get('corrupted') or report.get('errors') or report.get('unverified') or []
    detail = next((row.get('message') or row.get('path') for row in problems if isinstance(row, dict)), '')
    return 'failed', f"未通过完整校验：{report.get('message') or detail or report.get('state', '未知状态')}", report


def run_preparation(draft, existing, retry_cpu, stop, send, *, pause=None, reuse_job='', reprocess=''):
    from vwa.app.vwa_io import PausedError
    from vwa.state.task_store import known_job

    if stop.is_set():
        raise InterruptedError('已取消任务。')
    if pause is not None and pause.is_set():
        raise PausedError('已安全暂停任务。')
    job = (known_job(existing) if existing else preparation.reprocess_task(draft, reprocess) if reprocess else
           preparation.create_from_draft(draft, reuse_job=reuse_job) if reuse_job else preparation.create_from_draft(draft))
    send({'state': 'running', 'job': str(job), 'message': '正在启动准备任务…'})
    try:
        code = preparation.run_process(job, stop=stop, pause=pause, on_progress=send, retry_cpu=retry_cpu)
        if code and code != 2:
            operation_event('progress', exit_code=code & 0xffffffff)
        view = preparation.progress_view(job)
        if code and view['state'] not in ('cancelled', 'paused', 'failed'):
            view.update(state='failed', message=f'准备进程退出（{code}）。请查看任务日志。')
        if view['state'] == 'failed':
            recovery = preparation.recovery_view(job)
            if code and recovery['message'] == '处理进程提前结束，请查看 pipeline.log。':
                recovery['message'] = view['message']
            view.update(recovery)
        elif view['state'] == 'paused':
            view['message'] = '已安全暂停，已完成的中间步骤已保留，可随时继续。'
        elif view['state'] == 'cancelled':
            view['message'] = '准备已取消，可以继续此任务。'
        elif view['state'] in ('done', 'partial'):
            view['message'] = '准备完成。' if view['state'] == 'done' else '本轮阶段完成，可以继续。'
        return view
    except Exception as exc:
        if isinstance(exc, PausedError):
            return {'job': str(job), 'state': 'paused', 'message': tr('已安全暂停，已完成的中间步骤已保留，可随时继续。')}
        if isinstance(exc, InterruptedError):
            return {'job': str(job), 'state': 'cancelled', 'message': tr('任务已停止')}
        from vwa.app.error_recovery import explain
        recovery = explain(exc)
        return {'job': str(job), 'state': 'failed', 'message': str(exc)[:1600],
                'recovery_title': recovery['title'], 'recovery_message': recovery['message'],
                'recovery_action': recovery['action']}


def controller_view(controller) -> dict[str, Any]:
    if controller is None:
        return {}
    value = getattr(controller, 'view', {})
    if not isinstance(value, dict):
        raise TypeError('task controller view is not a mapping')
    return dict(value)


def _file_url_to_local(text: str) -> str:
    parsed = urlparse(text)
    if parsed.scheme.casefold() != 'file':
        return ''
    raw = parsed.path or ''
    if parsed.netloc and parsed.netloc.casefold() != 'localhost':
        raw = f'//{parsed.netloc}{raw}'
    return url2pathname(unquote(raw))


def reference_paths(values, *, url_to_local_fn: Callable[[Any], str | None] | None = None) -> list[str]:
    """Extract only local path-shaped values from a selected controller view."""
    result = []
    for value in values:
        if url_to_local_fn is not None:
            converted = url_to_local_fn(value)
            if converted is not None:
                if converted:
                    result.append(converted)
                continue
        if not isinstance(value, (str, os.PathLike)):
            continue
        text = os.fspath(value).strip().strip('"').strip()
        if not text or ('://' in text and not text.casefold().startswith('file:')):
            continue
        if text.casefold().startswith('file:'):
            text = _file_url_to_local(text)
        if text:
            result.append(text)
    return list(dict.fromkeys(result))


def task_reference_groups(
    *,
    mixdown=None,
    mixdown_tracks=(),
    tuning=None,
    video=None,
    publication=None,
    calibration=None,
    subtitles=None,
    subtitle_drafts=None,
    preparation=None,
    operation=None,
    operations=None,
    chorus_paths=(),
    url_to_local_fn: Callable[[Any], str | None] | None = None,
    hard_only: bool = False,
) -> list[dict[str, Any]]:
    """Build task-reference groups without coupling task safety to any one page."""
    groups = []

    def add(label, *values):
        paths = reference_paths(values, url_to_local_fn=url_to_local_fn)
        if paths:
            groups.append({'label': label, 'paths': paths})

    mix = controller_view(mixdown)
    track_rows = mixdown_tracks if isinstance(mixdown_tracks, (list, tuple)) else ()
    if not hard_only or mix.get('playing') or mix.get('busy'):
        mix_label = ('简易混音 · 正在播放' if mix.get('playing') else
                     '简易混音 · 后台处理中' if mix.get('busy') else '简易混音 · 已载入')
        add(mix_label, mix.get('job'), mix.get('output'), mix.get('result'),
            *(row.get('path') for row in track_rows if isinstance(row, dict)))

    tune = controller_view(tuning)
    tune_active = bool(
        tune.get('busy')
        or tune.get('draftDirty')
        or tune.get('reviewPlaying')
        or tune.get('referencePlaying')
        or getattr(tuning, '_dirty', False)
        or getattr(tuning, 'referencePlaying', False)
        or getattr(getattr(tuning, '_review_preview', None), 'playing', False)
    )
    if not hard_only or tune_active:
        tune_label = ('调音 · 正在处理' if tune.get('busy') else
                      '调音 · 未保存或试听中' if tune_active else '调音 · 已载入')
        add(tune_label, tune.get('job'), tune.get('source'), tune.get('candidate'), tune.get('savedCopy'))

    vid = controller_view(video)
    if not hard_only or vid.get('busy'):
        add('视频 · ' + ('正在处理' if vid.get('busy') else '已载入'),
            vid.get('job'), vid.get('sourceVideo'), vid.get('mixdown'), vid.get('output'),
            vid.get('preview'), vid.get('result'))

    publish = controller_view(publication)
    if not hard_only or publish.get('busy'):
        add('发布 · ' + ('正在处理' if publish.get('busy') else '已载入'),
            publish.get('job'), publish.get('video'), publish.get('bundle'), publish.get('coverFile'))

    calibrate = controller_view(calibration)
    if not hard_only or calibrate.get('busy'):
        add('声库校准 · ' + ('正在处理' if calibrate.get('busy') else '已载入'),
            calibrate.get('job'), calibrate.get('project'), calibrate.get('reference'),
            calibrate.get('folder'), calibrate.get('renders'), calibrate.get('session'),
            calibrate.get('result'), calibrate.get('report'))

    if not hard_only:
        subtitle_view = controller_view(subtitles)
        add('字幕工具 · 已载入来源', subtitle_view.get('taskJobId'), subtitle_view.get('sourcePath'),
            subtitle_view.get('exportedPath'))
        drafts = subtitle_drafts if isinstance(subtitle_drafts, dict) else {}
        for kind in sorted(drafts):
            row = drafts.get(kind) if isinstance(drafts.get(kind), dict) else {}
            add('字幕工具 · ' + str(kind).upper() + ' 草稿', row.get('_task_job_id'),
                row.get('_source_path'), row.get('_exported_path'))
        add('修音工作台 · 已载入', *chorus_paths)
    elif chorus_paths:
        add('修音工作台 · 未保存或处理中', *chorus_paths)

    prep = preparation if isinstance(preparation, dict) else {}
    if prep.get('job'):
        add('准备任务 · 正在运行', prep.get('job'))

    active_rows = []
    if isinstance(operation, dict):
        active_rows.append(operation)
    if isinstance(operations, (list, tuple)):
        active_rows.extend(row for row in operations if isinstance(row, dict))
    for active in active_rows:
        if active.get('paths'):
            add(str(active.get('label') or '任务操作 · 进行中'), *active.get('paths', ()))
    return groups


def release_idle_references(panel_loader, songs, jobs):
    """Release idle panel references to jobs being permanently deleted so Windows file handles close cleanly."""
    targets = []
    for item in jobs:
        try:
            targets.append(Path(item).resolve())
        except OSError:
            continue
    if not targets:
        return

    def inside(value):
        if not value:
            return False
        try:
            cand = Path(str(value)).resolve()
        except OSError:
            return False
        return any(cand == root or cand.is_relative_to(root) for root in targets)

    mixdown = panel_loader('mixdown')
    if mixdown is not None and not mixdown.view.get('playing') and not mixdown.view.get('busy'):
        paths = [mixdown.view.get('job'), mixdown.view.get('result'),
                 *(row.get('path') for row in (mixdown.tracks or ()) if isinstance(row, dict))]
        if any(inside(p) for p in paths):
            mixdown.clearTracks()

    chorus = panel_loader('chorus')
    if (chorus is not None and not chorus.dirty and not chorus.worker.kind
            and not getattr(chorus, '_intent', False)):
        if any(inside(p) for p in (chorus.source_paths or ())):
            chorus.newProject(replace_dirty=False)

    tuning = panel_loader('tuning')
    if tuning is not None:
        tune_view = tuning.view if isinstance(getattr(tuning, 'view', None), dict) else {}
        tune_active = bool(
            tune_view.get('busy')
            or tune_view.get('draftDirty')
            or getattr(tuning, '_dirty', False)
            or getattr(tuning, 'referencePlaying', False)
            or getattr(getattr(tuning, '_review_preview', None), 'playing', False)
        )
        if not tune_active and any(inside(tune_view.get(k)) for k in ('job', 'source', 'candidate', 'savedCopy')):
            tuning.clearProject()

    delivery = panel_loader('delivery')
    if delivery is not None:
        dlv_view = delivery.view if isinstance(getattr(delivery, 'view', None), dict) else {}
        if not dlv_view.get('busy') and not getattr(delivery, 'pending', None) and not getattr(delivery, '_async_flush', None):
            dlv_paths = (
                getattr(delivery, 'job', ''),
                *(dlv_view.get(k) for k in ('job', 'mix_audio_path', 'video_path', 'cover_path', 'last_mp4_path', 'last_pack_dir')),
            )
            if any(inside(p) for p in dlv_paths):
                delivery.clearProject()

    current = songs.current.get('id', '') if songs is not None else ''
    if inside(current):
        songs._set_job(None, persist=False)


def inspect_task_progress_work(expected_job: str, stop) -> dict[str, Any]:
    from vwa.state.task_store import known_job

    if stop.is_set():
        raise InterruptedError('已停止读取任务进度。')
    job = known_job(expected_job)
    view = preparation.progress_view(job)
    if view['state'] in ('failed', 'cancelled', 'interrupted'):
        view.update(preparation.recovery_view(job))
    try:
        view['log_tail'] = preparation.read_log_tail(quick_results.task_log(job))
    except (OSError, ValueError):
        pass
    return view


def validate_independent_mix_candidate(path: str, sha256: str, video_view: dict[str, Any]) -> tuple[Path, str]:
    candidate = Path(path).expanduser().resolve()
    expected = str(sha256 or '').strip().lower()
    if not candidate.is_file() or not expected:
        raise ValueError('找不到这份混音文件，请重新导出。')
    current = str(video_view.get('mix_audio_path', video_view.get('mixdown')) or '')
    current_path = Path(current).expanduser().resolve() if current else None
    if video_view.get('job'):
        raise ValueError('交付页正在使用当前歌曲。请在交付页手动选择要使用的混音。')
    if current_path is not None and current_path != candidate:
        raise ValueError('交付页已有另一份混音。请在交付页手动更换。')
    return candidate, expected


def verify_independent_mix_work(candidate: Path, expected: str, stop) -> str:
    from vwa.app.common import file_hash

    if not candidate.is_file():
        raise ValueError('找不到这份混音文件，请从混音页重新导出。')
    if file_hash(candidate, check=stop.is_set) != expected:
        raise ValueError('混音文件已更改，请重新导出。')
    return str(candidate)


def validate_independent_mix_commit(verified: str, video_view: dict[str, Any]) -> Path:
    current = str(video_view.get('mix_audio_path', video_view.get('mixdown')) or '')
    current_path = Path(current).expanduser().resolve() if current else None
    target = Path(verified).resolve()
    if video_view.get('job'):
        raise ValueError('交付页已切到一首歌曲，原混音已保留。')
    if current_path is not None and current_path != target:
        raise ValueError('交付页已选中另一份混音，原混音已保留。')
    return target


def wanted_artifact_ids(detail: dict[str, Any], artifact_id: str | None, route: str | None):
    if route == 'audio_mixdown':
        return detail.get('mixArtifactIds', ())
    if route in ('video_mixdown', 'publishing'):
        return detail.get('studioTargets', {}).get(route, ())
    if artifact_id is not None:
        return [artifact_id]
    return detail.get('delivery', {}).get('artifactIds', ())


def resolve_checked_artifact_plan(
    shown: dict[str, Any],
    detail: dict[str, Any],
    job: str,
    artifact_id: str | None,
    route: str | None,
    expected: list,
    expected_action: dict[str, Any] | None,
) -> dict[str, Any]:
    if expected_action is not None:
        actual = quick_results.task_primary_action(detail)
        if any(actual[key] != expected_action[key] for key in ('kind', 'artifactId', 'artifactIds')):
            raise ValueError('当前交付已变化，请核对后再继续。')
    by_id = {row['id']: row for row in detail['artifacts'] if row['available']}
    if artifact_id is not None:
        row = by_id.get(artifact_id)
        if not row or not row['openable'] or [artifact_identity(row)] != expected:
            raise ValueError('该文件已变更、无法核验或不支持直接打开。')
        if route == 'tuning':
            return {'action': 'tuning', 'row': row}
        return {'action': 'open_local', 'path': Path(row['path'])}
    action = detail.get('handoff')
    delivery = detail['delivery']
    if route in ('video_mixdown', 'publishing'):
        rows = [by_id[key] for key in wanted_artifact_ids(detail, artifact_id, route) if key in by_id]
        if [artifact_identity(row) for row in rows] != expected:
            raise ValueError('文件或上游版本已变化，请重新核对。')
        return {'action': 'accept_media', 'route': route, 'rows': rows}
    if route == 'audio_mixdown':
        rows = [by_id[key] for key in wanted_artifact_ids(detail, artifact_id, route) if key in by_id]
        if [artifact_identity(row) for row in rows] != expected:
            raise ValueError('任务分轨或上游版本已变化，请重新核对。')
        return {'action': 'audio_mixdown', 'rows': rows}
    rows = [by_id[key] for key in delivery['artifactIds'] if key in by_id]
    if (not detail['canDispatch'] or action != shown.get('handoff')
            or [artifact_identity(row) for row in rows] != expected):
        raise ValueError('产物或上游版本已变化，请核对结果后再交接。')
    row = by_id.get(delivery['openArtifactId'])
    directories = {Path(item['path']).parent for item in rows}
    directory = next(iter(directories)) if len(directories) == 1 else Path(job)
    destination = Path(row['path']) if row and row['openable'] else directory
    handoff = {'jobId': job, 'action': action, 'artifacts': rows, 'destination': str(destination)}
    return {'action': 'dispatch', 'handoff_kind': action, 'handoff': handoff,
            'row': row, 'rows': rows, 'destination': destination}
