"""Pure-Python audio probe, connection probe, activity & diagnostics helpers for QuickSupport.

Zero Qt imports and zero eager heavy imports so startup and L0 pure-Python tests stay clean.
"""
from __future__ import annotations

from datetime import datetime, timezone
import getpass
from pathlib import Path
import platform
import sys

from vwa.app.common import environment_value
from vwa.app.i18n import tr
from vwa.app.operation_diagnostics import clock_text
from vwa.app.support_info import (
    compact_os_tag,
    infer_feedback_area,
    infer_feedback_host,
    normalize_feedback_backend,
)
from vwa.state.task_store import format_size


def operation_label(kind: str) -> str:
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


def view_busy(controller) -> bool:
    try:
        value = controller.view
        return bool(isinstance(value, dict) and value.get('busy'))
    except (AttributeError, RuntimeError, TypeError):
        return False


def collect_active_operation_names(
    owner,
    *,
    storage_lane,
    preset_lane,
    inspect_lane,
    discovery,
    loaded_panel,
) -> tuple[str, ...]:
    names: list[str] = []
    seen: set[str] = set()

    def add(name):
        label = str(name or '').strip()
        if label and label not in seen:
            seen.add(label)
            names.append(label)

    try:
        kind = str(owner.operationKind or '')
    except (AttributeError, RuntimeError, TypeError):
        kind = ''
    if kind:
        add(operation_label(kind))
    for name in ('_work', '_component_work', '_handoff_work', '_update_work'):
        lane = getattr(owner, name, None)
        if lane is not None and lane.kind:
            add(operation_label(lane.kind))
    try:
        if bool(owner.taskMutationBusy):
            add('任务修改')
    except (AttributeError, RuntimeError, TypeError):
        pass
    if storage_lane.kind:
        add('缓存管理')
    if preset_lane.kind or inspect_lane.kind:
        add('预设库')
    if discovery.kind:
        add('更新检查')
    try:
        if view_busy(loaded_panel('tuning')):
            add('调音')
    except (AttributeError, RuntimeError, TypeError):
        pass
    try:
        mixdown = loaded_panel('mixdown')
        mixdown_view = mixdown.view
        if isinstance(mixdown_view, dict) and mixdown_view.get('busy'):
            add('简易混音')
        if isinstance(mixdown_view, dict) and (mixdown_view.get('playing') or mixdown_view.get('loading')):
            add('简易混音试听')
        preview = getattr(mixdown, '_preview', None)
        if preview is not None and (getattr(preview, 'play_intent', False) or not hasattr(preview, 'play_intent')):
            add('简易混音试听')
        preview_timer = getattr(mixdown, '_preview_timer', None)
        if getattr(mixdown, '_preview_pending', False) or (preview_timer is not None and preview_timer.isActive()):
            add('简易混音试听准备')
    except (AttributeError, RuntimeError, TypeError):
        pass
    try:
        chorus = loaded_panel('chorus')
        if chorus is not None and getattr(getattr(chorus, 'worker', None), 'kind', ''):
            add('修音工作台')
    except (AttributeError, RuntimeError, TypeError):
        pass
    try:
        converter = loaded_panel('converter')
        if converter is not None and getattr(getattr(converter, 'worker', None), 'kind', ''):
            add('工程互转')
    except (AttributeError, RuntimeError, TypeError):
        pass
    try:
        delivery = loaded_panel('delivery')
        if view_busy(delivery) and str(delivery.worker.kind).startswith('delivery-'):
            add('交付')
    except (AttributeError, RuntimeError, TypeError):
        pass
    return tuple(names)


def run_connection_probe(source: str, stop) -> str:
    """Probe update/model mirror connectivity respecting download_source preference."""
    from vwa.app import updater
    from vwa.app.vwa_net import direct_urlopen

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


def run_audio_output_probe(stop, *, resolve_path) -> None:
    """Play a finite sine probe over native WASAPI output (audio.native_output_epoch invariant).

    Must seek to write epoch=1 and verify the entire submission before calling mark_end()
    and set_playing().
    """
    from vwa.mixdown.audio_device_recovery import make_wasapi_output

    dll = resolve_path('components/native-audio/vwa_native_output.dll')
    if stop.is_set():
        raise InterruptedError('Audio probe cancelled')
    if not dll.is_file():
        import winsound
        winsound.PlaySound('SystemAsterisk', winsound.SND_ALIAS | winsound.SND_NODEFAULT)
        return
    import numpy as np
    from vwa.mixdown.mixdown_native_output import NativeOutputError

    if stop.is_set():
        raise InterruptedError('Audio probe cancelled')
    last_error = None
    for rate in (48000, 44100):
        frames = int(rate // 2)
        time_axis = np.arange(frames, dtype=np.float32) / float(rate)
        tone = (np.sin(880 * np.pi * time_axis) * np.sin(2 * np.pi * time_axis) ** 2 * 0.12).astype('float32')
        samples = np.column_stack((tone, tone))
        try:
            with make_wasapi_output(dll, rate, buffer_frames=32768) as output:
                output.seek(0, epoch=1)
                written = output.write(samples, epoch=1, start_frame=0)
                if written != len(samples):
                    raise RuntimeError(f'Audio probe accepted {written} of {len(samples)} frames')
                output.mark_end(len(samples), epoch=1)
                output.set_playing()
                if stop.wait(0.55):
                    raise InterruptedError('Audio probe cancelled')
                output.raise_if_device_failed()
            return
        except NativeOutputError as exc:
            last_error = exc
    assert last_error is not None
    raise last_error


def format_audio_probe_error(error) -> str:
    from vwa.mixdown.audio_device_recovery import classify_wasapi_error_hint

    return f'测试音播放失败：{classify_wasapi_error_hint(error)}'


def feedback_host_from_owner(owner) -> str:
    tuning = getattr(owner, 'loaded_panel', lambda _name: None)('tuning')
    if tuning is not None:
        view = getattr(tuning, 'view', None)
        if isinstance(view, dict):
            fmt = str(view.get('format') or '')
            if fmt:
                return infer_feedback_host(
                    fmt, svp_version='sv2_native' if view.get('sv2Native') else 'sv1_compat',
                )
    prep = getattr(owner, 'preparation', None)
    if isinstance(prep, dict):
        fmts = prep.get('project_formats') or ()
        if fmts:
            return infer_feedback_host(str(fmts[0]), svp_version=str(prep.get('svp_version') or ''))
    return ''


def feedback_backend_from_owner(owner) -> str:
    accel = str((getattr(owner, 'shellStatus', {}) or {}).get('accelerator') or '')
    return normalize_feedback_backend(accel)


def active_area_for_owner(owner, issue=None) -> str:
    route = str(getattr(owner, 'route', '') or '')
    if isinstance(issue, dict) and issue:
        return infer_feedback_area(
            route=str(issue.get('route') or route),
            kind=str(issue.get('kind') or ''),
            phase=str(issue.get('phase') or ''),
        )
    return infer_feedback_area(route=route)


def collect_private_terms(owner) -> list[str]:
    terms = [Path.home().name]
    try:
        terms.append(getpass.getuser())
    except OSError:
        pass
    current = owner.songs.current
    draft = owner.preparation
    names = [current.get('title', ''), Path(draft.get('music_path', '')).name]
    terms.extend(name for name in names if name)
    terms.extend(Path(name).stem for name in names if name)
    return terms


def failed_job_hint(owner) -> str:
    state = getattr(owner, 'state', None)
    prep = getattr(state, 'preparation_task', None)
    if isinstance(prep, dict):
        job = str(prep.get('job') or '').strip()
        if job:
            return job
    return ''


def build_diagnostics_header_lines(
    *,
    version: str,
    qt_version: str,
    active_rhi: str,
    dpr_text: str,
    state_values: dict,
    update_dict: dict,
    last_update_result: dict,
    owner,
    task_state: str,
    active_ops,
    resolve_path,
) -> tuple[list[str], int | None]:
    from vwa.app.vwa_paths import LAYOUT

    windows = sys.getwindowsversion() if sys.platform == 'win32' else None
    system = (f'Windows {11 if windows.build >= 22000 else 10} (build {windows.build})'
              if windows else f'{platform.system()} {platform.release()}')
    render_backend = str(state_values.get('render_backend', 'auto'))
    render_label = (f'{render_backend} (auto-fallback: software)'
                    if environment_value('VWA_RENDER_FALLBACK') == '1' else render_backend)
    proxy_mode = str(state_values.get('network_proxy_mode', 'direct'))
    native_status = ', '.join(
        f'{d}={"ok" if resolve_path("components/native-audio/" + d).is_file() else "missing"}'
        for d in ('vwa_chorus_pitch.dll', 'vwa_native_output.dll', 'vwa_mixdown_core.dll')
    )
    theme_mode = (
        f'{state_values.get("theme", "system")}/{state_values.get("material", "auto")}'
        f'/rm={int(bool(state_values.get("reduce_motion", False)))}'
    )
    accel_status = getattr(owner, 'shellStatus', {}) or {}
    accel_text = str(accel_status.get('accelerator') or 'CPU')
    if accel_status.get('acceleratorGpu') and accel_status.get('acceleratorGpuName'):
        accel_text += f' · {accel_status["acceleratorGpuName"]}'
    upd_state = update_dict['update_state']
    upd_code = str(update_dict.get('error_code') or last_update_result.get('error_code') or '')
    if upd_code and upd_state == 'failed':
        upd_state = f'{upd_state} ({upd_code})'
    lines = [
        f'VWA: {version} ({LAYOUT.mode})', f'Qt Quick: {qt_version} · RHI={active_rhi} · DPR={dpr_text}',
        f'{tr("计算引擎")}: {accel_text}',
        f'{tr("渲染后端")}: {render_label} · {theme_mode}',
        f'{tr("系统")}: {system} ({platform.machine()})',
        f'Python: {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}',
        f'{tr("界面语言")}: {state_values["ui_language"]}', f'{tr("界面缩放")}: {state_values["ui_scale"]}%',
        f'{tr("准备任务状态")}: {task_state}', f'{tr("更新状态")}: {upd_state}',
        f'{tr("网络代理模式")}: {proxy_mode}', f'{tr("并行下载数")}: {state_values["download_workers"]}',
        f'{tr("原生音频库")}: {native_status}', f'UTC: {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}',
        f'{tr("当前操作")}: {len(active_ops)}',
    ]
    selected = getattr(owner, 'selected', {}) or {}
    if selected.get('id') in ('roformer', 'chinese', 'expression', 'builtin'):
        runtime = getattr(owner, 'runtime', '') if selected['id'] == 'roformer' else ''
        source = getattr(owner, 'downloadSource', '')
        lines.append(f'  component={selected["id"]} state={selected["status"]} '
                     f'runtime={runtime} source={source}'.rstrip())
    for row in active_ops:
        mode = 'cancelling' if row['cancelling'] else 'running'
        parts = [f'  [{row["id"]}]', row['kind'], mode, row['phase'],
                 clock_text(row['elapsed']), row['count']]
        for key in ('component', 'runtime', 'source', 'action', 'media_seconds', 'quiet'):
            if row.get(key) not in (None, ''):
                parts.append(f'{key}={row[key]}')
        lines.append(' '.join(filter(None, parts)))
    return lines, (windows.build if windows else None)


def build_diagnostics_report(
    header_lines: list[str],
    *,
    history,
    free_bytes: int | None,
    journal_available: bool | None,
    had_error: bool,
) -> str:
    report = list(header_lines)
    if free_bytes is not None:
        report.append(f'{tr("程序所在磁盘可用空间")}: {format_size(free_bytes)}')
    report += ['', tr('近期事件（UTC）')]
    if not history:
        report.append(tr('暂无可分享的事件。'))
    for event, line in history:
        report.append(line + (' · ' + tr('上次运行没有结束记录，原因未确认。')
                              if event == 'session_interrupted' else ''))
    if journal_available is False or had_error:
        report += ['', tr('本机日志暂不可读写；摘要可能仅包含本次运行。')]
    return '\n'.join(report)


def build_diagnostic_bundle_meta(
    *,
    version: str,
    install_mode: str,
    owner,
    journal,
    state_values: dict,
) -> dict:
    issue = getattr(owner, 'latestOperationIssue', None)
    if not isinstance(issue, dict) or not issue.get('id'):
        issue = journal.latest_failure() or {}
    latest_failure = None
    if isinstance(issue, dict) and issue.get('id'):
        latest_failure = {
            'id': str(issue.get('id') or ''),
            'kind': str(issue.get('kind') or ''),
            'area': active_area_for_owner(owner, issue),
            'phase': str(issue.get('phase') or ''),
            'code': str(issue.get('code') or ''),
            **({'exit_code': issue['exit_code']}
               if isinstance(issue.get('exit_code'), int) and not isinstance(issue.get('exit_code'), bool) else {}),
        }
    return {
        'app_version': version,
        'install_mode': install_mode,
        'os': compact_os_tag(),
        'backend': feedback_backend_from_owner(owner),
        'host': feedback_host_from_owner(owner),
        'ui_language': str(state_values.get('ui_language') or ''),
        'latest_failure': latest_failure,
    }
