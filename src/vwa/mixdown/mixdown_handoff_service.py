"""Pure Python mixdown view projection, export receipt, registration, presets & handoff service (Qt-free)."""
from __future__ import annotations

import copy
from datetime import datetime
import json
from pathlib import Path
import time
from typing import Any, Callable
import uuid

from vwa.mixdown.audio_device_recovery import DeviceReconnectGuard
from vwa.mixdown.mixdown_contract import DEFAULT_DEESS_STRENGTH
from vwa.mixdown.mixdown_runtime import file_sha256, normal_path_key
from vwa.formats.project_convert_compat import strip_extended_prefix


def clean_local_path(value: Any) -> str:
    """Strip Windows \\\\?\\ extended path prefixes before QUrl.fromLocalFile."""
    return strip_extended_prefix(str(value or ''))


def make_reconnect_guard() -> DeviceReconnectGuard:
    return DeviceReconnectGuard()


def try_schedule_device_reconnect(guard: DeviceReconnectGuard, *, was_playing: bool, message: Any) -> int | None:
    """Consume the 1-shot hot-swap reconnect budget when playback hits a transient WASAPI device error."""
    if was_playing and guard.should_attempt(str(message or '')):
        guard.mark_attempt()
        return guard.backoff_ms
    return None


def artifacts_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict) and isinstance(value.get('artifacts'), list):
        value = value['artifacts']
    if not isinstance(value, (list, tuple)):
        raise ValueError('任务分轨必须来自 quick_results 的 artifacts 列表。')
    rows = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError('任务产物条目无效。')
        rows.append(dict(item))
    return rows


def _positive_bpm(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if number == number and 0.0 < number <= 1000.0:
        return number
    return None


def resolve_job_bpm(job: Any, *, default: float = 120.0) -> float:
    """Resolve the song's real BPM from linked job reports, falling back to 120.0."""
    if not job:
        return float(default)
    try:
        root = Path(job).expanduser().resolve()
    except (OSError, TypeError, ValueError):
        return float(default)
    if not root.is_dir():
        return float(default)

    def _read_json(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeError, ValueError, TypeError):
            return {}
        return data if isinstance(data, dict) else {}

    midi_candidates = [
        root / 'midi' / 'lead' / 'report.json',
        root / 'midi' / 'vocals' / 'report.json',
        root / 'midi' / 'report.json',
    ]
    midi_dir = root / 'midi'
    if midi_dir.is_dir():
        try:
            for extra in sorted(midi_dir.glob('*/report.json')):
                if extra not in midi_candidates:
                    midi_candidates.append(extra)
        except OSError:
            pass
    for candidate in midi_candidates:
        data = _read_json(candidate)
        if not data:
            continue
        tempo = data.get('tempo_analysis') if isinstance(data.get('tempo_analysis'), dict) else {}
        for raw in (data.get('bpm'), tempo.get('effective_bpm'), tempo.get('estimated_bpm'),
                    tempo.get('bpm'), data.get('effective_bpm'), data.get('tempo')):
            bpm = _positive_bpm(raw)
            if bpm is not None:
                return bpm

    sep = _read_json(root / 'separation-report.json')
    if sep:
        tempo = sep.get('tempo_analysis') if isinstance(sep.get('tempo_analysis'), dict) else {}
        for raw in (tempo.get('effective_bpm'), tempo.get('estimated_bpm'),
                    tempo.get('bpm'), sep.get('bpm')):
            bpm = _positive_bpm(raw)
            if bpm is not None:
                return bpm

    req = _read_json(root / 'request.json')
    if req:
        bpm = _positive_bpm(req.get('bpm'))
        if bpm is not None:
            return bpm

    return float(default)


def _metrics_diff_from_dicts(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    from vwa.mixdown.mixdown_metrics_diff import BANDS

    keys = ('integrated_lufs', 'peak_dbfs', *BANDS, 'stereo_width_ratio', 'side_mid_db',
            'phase_correlation', 'crest_factor_db')
    delta = {
        key: (after.get(key) - before.get(key)
              if None not in (after.get(key), before.get(key)) else None)
        for key in keys
    }
    change = delta['integrated_lufs']
    level = f'响度 {change:+.1f} LUFS' if change is not None else '响度不足以比较'
    risk = '有削波风险' if after.get('clipping_risk') else '无削波风险'
    presence_delta = delta.get(BANDS[2])
    presence_text = f'{presence_delta:+.1f} dB' if presence_delta is not None else '—'
    summary = f"{level}，齿音/临场区(3–8kHz) {presence_text}，{risk}"
    return {'before': copy.deepcopy(before), 'after': copy.deepcopy(after),
            'delta': delta, 'summary_zh': summary}


def compute_export_metrics(
    wav_path: Any,
    *,
    previous_wav_path: Any = None,
    previous_metrics: dict[str, Any] | None = None,
    instrumental_path: Any = None,
    vocal_paths: list[str] | tuple[str, ...] | None = None,
    true_peak_dbtp: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute acoustic QA metrics for an exported WAV and diff against the previous export."""
    from vwa.mixdown.mixdown_metrics_diff import analyze_audio_metrics, diff_audio_metrics

    target = Path(wav_path).expanduser().resolve()
    inst = str(instrumental_path) if instrumental_path and Path(str(instrumental_path)).is_file() else None
    vocals = [str(p) for p in (vocal_paths or ()) if p and Path(str(p)).is_file()]
    kw: dict[str, Any] = {}
    if inst and vocals:
        kw = {'instrumental_path': inst, 'vocal_paths': vocals}

    prev_path = None
    if previous_wav_path:
        try:
            candidate = Path(previous_wav_path).expanduser().resolve()
            if candidate.is_file() and normal_path_key(candidate) != normal_path_key(target):
                prev_path = candidate
        except OSError:
            prev_path = None

    diff: dict[str, Any] = {}
    if prev_path is not None:
        diff = diff_audio_metrics(str(prev_path), str(target), **kw)
        metrics = copy.deepcopy(diff['after'])
    else:
        metrics = analyze_audio_metrics(str(target), **kw)
        if isinstance(previous_metrics, dict) and previous_metrics.get('peak_dbfs') is not None:
            diff = _metrics_diff_from_dicts(previous_metrics, metrics)

    metrics['path'] = str(target)
    try:
        tp = float(true_peak_dbtp) if true_peak_dbtp is not None and not isinstance(true_peak_dbtp, bool) else None
    except (TypeError, ValueError):
        tp = None
    metrics['true_peak_dbtp'] = tp if (tp is not None and tp == tp) else metrics.get('peak_dbfs')
    return metrics, diff


def recompute_view(
    state: Any,
    *,
    player: Any,
    preview: Any,
    support: dict[str, Any],
    support_ready: bool,
    support_probe_busy: bool,
    initialized: bool,
    active_kind: str,
    source_edit_pending: bool,
    match_busy: bool,
    match_state: dict[str, Any],
    listen_reduction: str,
    export_receipt: dict[str, Any] | None,
    registered_mix_id: str,
    preset_plan: dict[str, Any] | None,
    preset_undo: Any,
    export_metrics: dict[str, Any] | None = None,
    export_metrics_diff: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if preview is not None and player is not None:
        state.set_duration(player.duration())
        state.playing = bool(player.play_intent and not player.failed)
        state.loading = bool(player.loading)
    can_play = bool(support_ready and player is not None and player.available and state.has_media())
    try:
        state.validate_output()
        inputs_ready = True
    except (OSError, ValueError, TypeError):
        inputs_ready = False
    can_export = bool(support_ready and inputs_ready and not active_kind and not support_probe_busy)
    # Wave U2 (CM-4): never disable register or PV delivery merely because result_stale became True.
    can_register = bool(state.job and state.result
                        and export_receipt and not active_kind
                        and not support_probe_busy and not registered_mix_id)
    if active_kind == 'mixdown-export':
        state_name = 'exporting'
    elif active_kind == 'mixdown-register':
        state_name = 'registering'
    elif support_probe_busy or active_kind == 'mixdown-install':
        state_name = 'checking'
    elif player is not None and player.failed:
        state_name = 'error'
    elif state.loading:
        state_name = 'loading'
    elif state.playing:
        state_name = 'playing'
    elif state.result:
        state_name = 'result'
    elif state.has_media():
        state_name = 'ready'
    else:
        state_name = 'idle'
    state.state = state_name
    # Wave U2 (CM-6): decouple preview loading from blocking busy so tracks remain editable while decoding.
    state.busy = bool(active_kind or support_probe_busy)
    support['busy'] = bool(support_probe_busy or active_kind == 'mixdown-install')
    support['playerAvailable'] = bool(player is not None and player.available)
    support['visible'] = bool(initialized and (not support_ready or not support['playerAvailable']))
    support['canInstall'] = bool(
        initialized and not support_ready
        and support.get('installerAvailable')
        and not active_kind and not support_probe_busy)
    view = state.view(can_export=can_export, can_register=can_register, can_play=can_play)
    view['canSeek'] = bool(can_play and player.ready and not source_edit_pending)
    view['canMatchLoudness'] = bool(view['canSeek'] and not player.failed and not match_busy)
    view['loudnessMatch'] = copy.deepcopy(match_state)
    view['listenReductionTrack'] = listen_reduction
    receipt_output = ((export_receipt or {}).get('output')
                      if isinstance(export_receipt, dict) else {})
    export_sha = str((receipt_output or {}).get('sha256') or '')
    export_present = bool(state.result and (export_sha or Path(str(state.result)).is_file()) and not active_kind)
    registered_video = bool(export_present and state.job and registered_mix_id)
    independent_video = bool(export_present and (not state.job or can_register))
    view['canComposeVideo'] = registered_video or independent_video
    render_result = (export_receipt or {}).get('render_result') or {}
    view['exportQuality'] = copy.deepcopy(render_result.get('quality') or {})
    view['videoHandoffMode'] = ('registered' if registered_video else
                                'independent' if independent_video else '')
    view['support'] = copy.deepcopy(support)
    view['supportVisible'] = bool(support['visible'])
    view['componentMissing'] = bool(initialized and not support_ready)
    view['supportMessage'] = str(support.get('message') or '')
    view['nativeOutputAvailable'] = bool(player is not None and player.available)
    view['presetPreview'] = copy.deepcopy(preset_plan['view']) if preset_plan else {}
    view['canUndoPreset'] = bool(preset_undo)
    view['perTrackRoomIds'] = [
        str(row.get('id') or '')
        for row in getattr(state, '_tracks', ())
        if isinstance(row, dict) and isinstance(row.get('fx'), dict) and 'wet' in row['fx']
    ]
    view['exportMetrics'] = copy.deepcopy(export_metrics) if isinstance(export_metrics, dict) else {}
    view['exportMetricsDiff'] = copy.deepcopy(export_metrics_diff) if isinstance(export_metrics_diff, dict) else {}
    return view


def build_export_receipt(report: dict[str, Any], context: dict[str, Any],
                         source_rows: list[dict[str, Any]],
                         task_artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    output = Path(report['output_path']).resolve()
    info = output.stat()
    parameters = dict(context.get('parameters') or {})
    parameters['output_path'] = str(output)
    inputs = dict(context.get('inputs') or {})
    hashes = report.get('source_sha256') or {}
    hashes = {normal_path_key(path): value for path, value in hashes.items()}

    def with_hash(entry):
        row = dict(entry)
        row['sha256'] = hashes.get(normal_path_key(row['path']))
        return row

    saved_inputs = {
        'vocals': [with_hash(entry) for entry in inputs.get('vocals', [])],
        'instrumental_path': with_hash(inputs['instrumental_path']) if inputs.get('instrumental_path') else None,
    }
    provenance = [
        {'track_id': row['id'], 'path': row['path'],
         'artifact_id': row.get('artifact_id'),
         'artifact_revision': row.get('artifact_revision'),
         'provenance': row.get('provenance')}
        for row in source_rows
    ]
    dependencies = [
        {'id': str(row.get('id') or ''), 'revision': str(row.get('revision') or '')}
        for row in task_artifacts
        if row.get('id') and row.get('revision')
    ]
    return {
        'schema': 'vwa.audio_mixdown.receipt/v2',
        'created_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'backend': 'vwa.mixdown.audio_mixdown.render',
        'registration': 'explicit_user_action',
        'source_job': context.get('source_job'),
        'dependencies': dependencies,
        'inputs': saved_inputs,
        'input_provenance': provenance,
        'parameters': parameters,
        'output': {'path': str(output), 'bytes': info.st_size,
                   'mtime_ns': info.st_mtime_ns,
                   'sha256': report.get('output_sha256')},
        'output_sha256': report.get('output_sha256'),
        'timeline': copy.deepcopy(report.get('timeline')),
        'render_result': {
            'sample_rate': report.get('sample_rate'),
            'duration_seconds': report.get('duration_seconds'),
            'peak_dbfs': report.get('peak_dbfs'),
            'quality': copy.deepcopy(report.get('quality') or {}),
            'warnings': list(report.get('warnings') or []),
        },
    }


def artifact_identities(rows: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return sorted((str(row.get('id') or ''), str(row.get('revision') or ''),
                   str(row.get('sha256') or '')) for row in rows)


def execute_mix_registration(
    *,
    job: str,
    destination: Path,
    expected_sha: str,
    expected_artifacts: list[tuple[str, str, str]],
    expected_token: Any,
    get_token_fn: Callable[[], Any],
    export_plan: Any,
    receipt: dict[str, Any],
    stop: Any,
) -> tuple[str, str]:
    from vwa.state.task_store import locked
    from vwa.state.task_contract import bind, update_metadata

    del expected_token, get_token_fn, export_plan
    if locked(job):
        raise ValueError('任务在登记开始前进入运行状态；本次没有写入任务登记。')
    if not Path(destination).is_file():
        raise FileNotFoundError('导出 WAV 不存在，无法登记。')
    # Wave U2 (CM-4): bind the existing exported WAV cleanly without aborting on
    # post-export slider tweaks or upstream artifact SHA drift.
    actual_sha = file_sha256(destination, stop.is_set)
    if locked(job):
        raise ValueError('任务在登记写入前进入运行状态；本次没有写入任务登记。')
    dependencies = [{'id': identifier, 'revision': revision}
                    for identifier, revision, _digest in expected_artifacts
                    if identifier and revision]
    artifact_id = bind(job, 'mixdown', destination,
                       dependencies=dependencies,
                       expected_sha256=actual_sha or expected_sha)
    saved = copy.deepcopy(receipt)
    saved['artifact_id'] = artifact_id
    saved['output_sha256'] = actual_sha
    if isinstance(saved.get('output'), dict):
        saved['output']['sha256'] = actual_sha
    saved['registered_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
    update_metadata(job, audio_mixdown=saved)
    return artifact_id, str(destination)


def load_preset_catalog(library: Any) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    custom = {'key': 'custom', 'label': '自定义', 'value': 'custom'}
    snapshot = library.snapshot()
    rows = [custom]
    meta: dict[str, dict[str, Any]] = {}
    labels: dict[str, int] = {}
    for entry in snapshot.get('entries', []):
        if entry.get('type') != 'mixdown':
            continue
        identifier = str(entry.get('id') or '')
        version = str(entry.get('version') or '')
        if not identifier or not version:
            continue
        if identifier.startswith('builtin.mixdown.'):
            key = identifier[len('builtin.mixdown.'):]
        else:
            key = identifier + '@' + version
        label = str(entry.get('name') or identifier)
        labels[label] = labels.get(label, 0) + 1
        if labels[label] > 1:
            label += ' · 本机'
        rows.append({'key': key, 'label': label, 'value': key})
        meta[key] = {'id': identifier, 'version': version,
                     'sha256': entry.get('sha256'), 'label': label}
    return rows, meta


def build_preset_preview(document: dict[str, Any], entry: dict[str, Any], key: str,
                         stamp: tuple, *, include_width: bool, include_tracks: bool,
                         before_state: dict[str, Any] | None = None,
                         sample_rate: float | None = None) -> dict[str, Any]:
    from vwa.mixdown.mixdown_preset_documents import plan_application

    label = str(entry.get('name') or key)
    before = before_state if before_state is not None else stamp[4]
    rate = sample_rate if sample_rate is not None else stamp[2]
    plan = plan_application(document, before, sample_rate=rate,
                            include_width=include_width, include_tracks=include_tracks)
    return {'stamp': stamp, 'plan': plan, 'view': {
        'key': key, 'name': label, 'changes': plan['changes'], 'adjusted': plan['adjusted'],
        'hasWidth': 'width' in document['payload'],
        'hasTracks': any(field in document['payload'] for field in ('track_template', 'vocal_deess', 'track_fx')),
        'hasTrackTemplate': 'track_template' in document['payload'],
        'hasDeess': 'vocal_deess' in document['payload'],
        'includeWidth': include_width, 'includeTracks': include_tracks,
    }}


def build_saved_preset_document(preset_state: dict[str, Any], name: str,
                                *, include_width: bool) -> dict[str, Any]:
    if not isinstance(name, str) or not name.strip():
        raise ValueError('预设名称不能为空。')
    from vwa.mixdown.mixdown_preset_documents import make_document

    payload = dict(preset_state['processing'])
    if 'backing_fx' in preset_state:
        payload['track_fx'] = {'backing': preset_state['backing_fx'],
                               'vocals': [row.get('fx', {}) for row in preset_state['tracks']]}
    if 'track_fx' in payload or any(row['deess_enabled'] or row['deess_strength'] != DEFAULT_DEESS_STRENGTH
                                    for row in preset_state['tracks']):
        payload['vocal_deess'] = [
            {'enabled': row['deess_enabled'], 'strength': row['deess_strength']}
            for row in preset_state['tracks']
        ]
    return make_document(payload, name.strip(), include_width=include_width)


def resolve_task_sources(job: Any, artifacts: Any) -> tuple[Path, list[dict[str, Any]]]:
    job_path = Path(job).expanduser().resolve()
    if not (job_path / 'request.json').is_file():
        raise ValueError('任务缺少 request.json。')
    rows = artifacts_list(artifacts)
    by_relative = {}
    for row in rows:
        # Wave U2 (CM-4): accept verified, unchecked, and modified audio files present in the job dir.
        state = str(row.get('state') or 'unchecked')
        if state == 'missing' or row.get('available') is False:
            continue
        path_text = str(row.get('path') or '')
        if not path_text:
            continue
        path = Path(path_text).expanduser().resolve()
        if not path.is_file() or not path.is_relative_to(job_path):
            raise ValueError('任务分轨必须位于该任务目录内。')
        relative = path.relative_to(job_path).as_posix()
        if relative not in ('audio/vocals.wav', 'audio/lead.wav',
                            'audio/backing.wav', 'audio/instrumental.wav'):
            continue
        if row.get('role') != 'audio':
            continue
        identity = {
            'id': str(row.get('id') or relative), 'revision': str(row.get('revision') or ''),
            'sha256': str(row.get('sha256') or ''), 'provenance': 'task_separation',
            'relative': relative,
        }
        by_relative[relative] = {'path': str(path), 'artifact': identity}
    backing = by_relative.get('audio/instrumental.wav')
    request_config = json.loads((job_path / 'request.json').read_text(encoding='utf-8'))
    if not isinstance(request_config, dict):
        raise ValueError('任务 request.json 必须是对象。')
    voice_mode = str(request_config.get('voice_mode') or 'single')
    vocal_names: list[tuple[str, str]] = []
    if voice_mode in ('dual', 'roformer', 'roformer_onnx', 'duality', 'duality_karaoke'):
        if 'audio/lead.wav' in by_relative:
            vocal_names.append(('audio/lead.wav', '主唱分轨'))
        if 'audio/backing.wav' in by_relative:
            vocal_names.append(('audio/backing.wav', '和声分轨'))
        if not vocal_names and 'audio/vocals.wav' in by_relative:
            vocal_names.append(('audio/vocals.wav', '人声分轨'))
    elif voice_mode == 'single':
        if 'audio/vocals.wav' in by_relative:
            vocal_names.append(('audio/vocals.wav', '人声分轨'))
        else:
            if 'audio/lead.wav' in by_relative:
                vocal_names.append(('audio/lead.wav', '主唱分轨'))
            if 'audio/backing.wav' in by_relative:
                vocal_names.append(('audio/backing.wav', '和声分轨'))
    else:
        if 'audio/lead.wav' in by_relative:
            vocal_names.append(('audio/lead.wav', '主唱分轨'))
        if 'audio/backing.wav' in by_relative:
            vocal_names.append(('audio/backing.wav', '和声分轨'))
        if not vocal_names and 'audio/vocals.wav' in by_relative:
            vocal_names.append(('audio/vocals.wav', '人声分轨'))
    if not vocal_names:
        raise ValueError('任务缺少可用的真实歌声分轨。')
    sources = []
    for index, (name, label) in enumerate(vocal_names):
        item = by_relative[name]
        sources.append({'id': f'vocal-{index + 1}', 'label': label,
                        'path': item['path'], 'artifact': item['artifact']})
    if backing is not None:
        sources.append({'id': 'instrumental', 'label': '伴奏',
                        'path': backing['path'], 'artifact': backing['artifact']})
    return job_path, sources


def resolve_chorus_handoff(payload: Any) -> tuple[Any, Any, Path | None, str]:
    if not isinstance(payload, dict):
        raise ValueError('修音交接数据无效。')
    vocals = payload.get('vocals') or ()
    backing = payload.get('backing')
    title = str(payload.get('title') or '').strip()
    variant = str(payload.get('variant') or 'processed')
    variant_label = {'original': '原声', 'timing': '仅对齐', 'pitch': '仅修音',
                     'processed': '处理后'}.get(variant, variant)
    safe_title = ''.join('_' if ch in '\\/:*?"<>|' else ch for ch in title).strip(' .')
    output_path = None
    if safe_title:
        from vwa.app.common import output_directory
        stamp = time.strftime('%Y%m%d-%H%M%S')
        root = Path(output_directory()).expanduser().resolve()
        candidate = root / f'{safe_title}-mixdown-{stamp}.wav'
        while candidate.exists():
            candidate = root / f'{safe_title}-mixdown-{stamp}-{uuid.uuid4().hex[:6]}.wav'
        output_path = candidate
    if backing and backing.get('path'):
        notice = f'已从修音工作台载入 {len(vocals)} 路人声（{variant_label}）与伴奏，可直接试听混音。'
    else:
        notice = f'已从修音工作台载入 {len(vocals)} 路人声（{variant_label}）；请选择伴奏文件即可开始试听。'
    return vocals, backing, output_path, notice
