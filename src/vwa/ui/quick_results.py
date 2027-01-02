"""Qt-independent task library and result handoff projections.

The module deliberately owns no QML objects.  A worker can scan and inspect
tasks off the UI thread, while the bridge keeps query and selection state.
Task directories are the stable public identifiers used by ``jobId``; every
path is resolved by :mod:`task_contract` before it reaches the page.
"""
from datetime import datetime
import os
from pathlib import Path

from vwa.app.i18n import tr
from vwa.app.process_control import job_lock
from vwa.formats.conversion_registry import PROJECT_PRIMARY_SUFFIXES

from vwa.state import task_contract
from vwa.state import task_store
from vwa.ui.quick_media_handoff import preparation_vocals, studio_targets


TASK_STATES = {
    'done': '已完成',
    'completed': '已完成',
    'partial': '阶段完成',
    'paused': '已暂停',
    'failed': '失败',
    'running': '处理中',
    'cancelled': '已停止',
    'interrupted': '已中断',
    'ready': '待处理',
}
ARTIFACT_STATES = {
    'verified': '校验通过',
    'unchecked': '尚未校验',
    'modified': '文件已修改',
    'missing': '文件缺失',
    'unreadable': '无法读取',
    'stale': '上游文件已变化',
    'historical': '历史版本 · 未重新核验',
    'missing_dependency': '上游文件缺失',
    'invalid_dependency': '文件关联无效',
}
ARTIFACT_ROLES = {
    'midi': 'MIDI',
    'editor_project': '编辑器工程',
    'tuned_project': '人工调音工程',
    'absolute_pitch': '原始音高线',
    'audio': '分轨音频',
    'source_video': '原视频',
    'cover': '视频截图',
    'original_cover': '本家封面',
    'subtitles': '字幕',
    'report': '处理记录',
    'source_metadata': '来源资料',
    'description_draft': '简介草稿',
    'mixdown': 'Mixdown',
    'video': '成品视频',
    'publication': '发布资料',
    'publication_asset': '发布附件',
    'publication_source': '发布资料来源',
    'project_audio': '工程音频附件',
    'calibration_profile': '声库校准配置',
    'calibration_audio': '校准试音',
    'retained_expression': '保留的演唱参数',
    'calibration_session': '校准导出任务',
    'calibration_input': '校准输入',
    'calibrated_project': '校准后的工程',
}
MODE_LABELS = {
    'dual': 'Karaoke 2 双轨',
    'duality': 'Mel-Band RoFormer 三轨',
    'duality_karaoke': '双段精修和声',
    'roformer': 'BS-RoFormer 双轨',
    'roformer_onnx': 'BS-RoFormer ONNX',
    'import': '外部分轨',
    'single': '人声单轨',
}
DEVICE_LABELS = {'cpu': 'CPU', 'dml': 'GPU / DirectML'}
PRODUCER_LABELS = {
    'metadata': '来源资料',
    'download': '下载 / 导入',
    'audio': '音频解码',
    'separation': '分离声部',
    'midi': '提取 MIDI',
    'subtitles': '导出字幕',
    'exports': '导出文件',
    'human': '人工登记',
    'video': '视频合成',
    'video_source': '手选原视频',
    'publication': '发布准备',
    'calibration_result': '声库校准',
    'project_reference': '工程附件',
}
BINDING_KINDS = ('project', 'mixdown', 'video')
BINDING_LABELS = {
    'project': '编辑器工程',
    'mixdown': 'Mixdown',
    'video': '成品视频',
}
TASK_MUTATION_CAPABILITIES = frozenset({
    'canRename', 'canDelete', 'canRegisterProject', 'canRegisterMixdown',
    'canRegisterVideo', 'canUnbindProject', 'canUnbindMixdown', 'canUnbindVideo',
    'canRebuildArtifacts',
})
_RESUMABLE_ACTIONS = frozenset(('retry', 'continue', 'ready'))
OPENABLE_SUFFIXES = frozenset((
    '.wav', '.flac', '.ogg', '.mp3', '.m4a', '.aac', '.opus', '.aif', '.aiff',
    '.mp4', '.mkv', '.mov', '.webm',
    '.midi', *PROJECT_PRIMARY_SUFFIXES,
    '.srt', '.vtt', '.ass', '.lrc',
    '.txt', '.log', '.csv', '.json', '.png', '.jpg', '.jpeg', '.webp',
))
_USABLE_STATES = frozenset(('verified', 'unchecked', 'modified', 'stale'))


def is_tuning_project(row):
    """True only for available artifacts in a native tuning format."""
    if not isinstance(row, dict) or row.get('available') is not True:
        return False
    if row.get('role') not in ('editor_project', 'tuned_project'):
        return False
    try:
        from vwa.tuning.tuning_workflow import TUNING_SUFFIXES
        return Path(row.get('path') or '').suffix.casefold() in TUNING_SUFFIXES
    except (TypeError, ValueError):
        return False

def _task_path(value, job, *, canonical=False):
    """Resolve a controller reference for task-bound comparison, if it can be a path."""
    if not isinstance(value, (str, os.PathLike)):
        return None
    text = os.fspath(value).strip().strip('"').strip()
    if not text or '://' in text:
        return None
    if text.startswith('@/'):
        from vwa.app.common import app_path
        path = app_path(text)
    else:
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = Path(job) / path
    if canonical:
        try:
            return path.resolve()
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise ValueError('无法规范化任务引用路径。') from exc
    try:
        return Path(os.path.abspath(os.fspath(path)))
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def task_reference_blockers(job, groups, *, canonical=False):
    """Return live labels whose paths belong to exactly one task directory.

    ``groups`` is a sequence of ``{'label': str, 'paths': iterable[str]}``.
    Relative references are interpreted from the task root. The projection is
    intentionally task-scoped so another task remains independently manageable.
    """
    if not job:
        return []
    try:
        value = Path(os.path.expanduser(os.fspath(job)))
        root = value.resolve() if canonical else Path(os.path.abspath(os.fspath(value)))
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise ValueError('无法解析目标任务路径。') from exc
    blocked = {}
    for group in groups or ():
        if not isinstance(group, dict):
            continue
        label = str(group.get('label') or '').strip()
        if not label:
            continue
        matches = []
        for value in group.get('paths', ()) or ():
            path = _task_path(value, root, canonical=canonical)
            if path is not None and (path == root or path.is_relative_to(root)):
                matches.append(str(path))
        if matches:
            row = blocked.setdefault(label, [])
            row.extend(path for path in matches if path not in row)
    return [{'label': label, 'paths': blocked[label]} for label in sorted(blocked)]


def task_projection_failure(job, error):
    """Fail closed when a live task-reference projection cannot be read."""
    detail = str(error or '未知错误')[:500]
    return [{'label': '任务引用状态读取失败，已安全阻止修改', 'paths': [str(job)] if job else [],
             'error': detail}]

def task_blocker_text(blockers):
    return '、'.join(row['label'] for row in blockers or () if row.get('label'))


def task_mutation_error(action, blockers):
    text = task_blocker_text(blockers)
    if not text:
        return ''
    return f'任务仍被{text}使用，不能{action}。请先切换到另一任务或关闭相关页面操作。'


def protect_task_detail(detail, blockers=()):
    """Decorate a task projection and disable task-record mutations in-use elsewhere."""
    result = dict(detail or {})
    rows = [dict(row) for row in blockers or ()]
    reason = task_blocker_text(rows)
    result['taskBlockers'] = rows
    result['taskBlocked'] = bool(rows)
    result['taskBlockReason'] = (f'当前任务仍被{reason}使用；相关登记与管理操作已禁用。'
                                 if reason else '')
    if rows:
        for capability in TASK_MUTATION_CAPABILITIES:
            result[capability] = False
    return result

def _cancelled(check):
    if check is not None and check():
        raise InterruptedError('task scan cancelled')


def _job_id(path):
    """Return the stable task-directory identity used by model and commands."""
    return str(Path(path).resolve())


def load_prepared_style(job):
    try:
        return task_contract.read_style_profile(job) if job else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def load_review_report(job):
    return task_store.read_json(Path(job) / 'midi/report.json') if job else {}


def _preferred_review_target(artifacts, targets):
    review_targets = targets.get('tuning', ())
    review_target = next(iter(review_targets), '')
    if review_target:
        from vwa.tuning.tuning_score_edits import STRUCTURAL_FORMATS

        structural_targets = {artifact['id'] for artifact in artifacts
                              if Path(artifact['path']).suffix.lower().lstrip('.') in STRUCTURAL_FORMATS}
        review_target = next((key for key in review_targets if key in structural_targets), review_target)
    return review_target


def prepared_diagnostics(job):
    if not job:
        return {}
    path = Path(job)
    target = ''
    try:
        rows = task_contract.inspect(path)
        targets = studio_targets(path, rows)
        artifacts = [_artifact(path, item) for item in rows]
        target = _preferred_review_target(artifacts, targets)
    except (task_contract.ContractError, OSError, ValueError, KeyError, TypeError):
        target = ''
    return {**preparation_diagnostics(path, target), 'jobId': str(job)}


def preparation_diagnostics(job, target=''):
    report = load_review_report(job)
    separation = task_store.read_json(Path(job) / 'separation-report.json')

    def diagnostics(key):
        return next((row for source in (report, separation)
                     if isinstance(row := source.get(key), dict) and row), {})

    tempo = diagnostics('tempo_analysis')
    from vwa.formats.music_timing import validate_bpm

    try:
        bpm = validate_bpm(tempo.get('effective_bpm'))
    except ValueError:
        bpm = None
    tempo_source = _text(tempo.get('tempo_source'))
    bpm_formats = {
        'auto_estimated': tr('BPM：{0}（自动测速）'),
        'manual': tr('BPM：{0}（手动指定）'),
        'fallback_default': tr('BPM：{0}（默认回退）'),
    }
    clarity = _text(diagnostics('dry_vocal_health').get('clarity'))
    health_labels = {
        'clean': tr('干声体检：干声清晰'),
        'light_reverb': tr('干声体检：轻度混响'),
        'heavy_reverb': tr('干声体检：混响较重，建议检查去混响处理'),
        'weak_signal': tr('干声体检：有效人声偏弱'),
    }
    summary = report.get('review_summary')
    summary = summary if isinstance(summary, dict) else {}
    items = report.get('review_items')
    items = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
    secondary = sum(item.get('tier') == 'secondary' for item in items)

    def count(key, default):
        value = summary.get(key)
        return value if type(value) is int and value >= 0 else default

    high = count('high_count', len(items) - secondary)
    secondary = count('secondary_count', secondary)
    total = count('total', high + secondary)
    return {
        'bpmLabel': bpm_formats.get(tempo_source, tr('BPM：{0}')).format(f'{bpm:g}') if bpm else '',
        'vocalHealthLabel': health_labels.get(clarity, ''), 'vocalHealthClarity': clarity or '',
        'reviewHighCount': high, 'reviewSecondaryCount': secondary, 'reviewTotalCount': total,
        'hasReviewTarget': bool(target and total), 'reviewArtifactId': target if total else '',
    }


def prepared_style_measurement(profile):
    from vwa.tuning.style_patch import MEASUREMENT_COUNTS, REFERENCE_MEASUREMENT

    return {'kind': REFERENCE_MEASUREMENT, 'curves': profile['evidence'],
            'counts': {'notes': profile['note_count'], **{
                key: profile['summary'].get(key, 0) for key in MEASUREMENT_COUNTS[1:]
            }}}


def prepared_style_view(job, profile):
    if not profile:
        return {'available': False}

    def clock(seconds):
        minutes, seconds = divmod(max(0, round(seconds)), 60)
        return f'{minutes:02d}:{seconds:02d}'

    recipe = profile['recipe']
    pitch = recipe['payload']['pitch']
    summary = {
        key: f'{pitch[key][field]:+.1f} ¢' for key, field in
        (('onset', 'cents'), ('connection', 'cents_per_semitone'), ('vibrato', 'depth'), ('release', 'cents'))
        if key in pitch
    }
    for channel, unit in (('pitch', ' ¢'), ('loudness', ' dB'), ('tension', ''), ('breathiness', ''), ('voicing', '')):
        measured = profile['evidence'].get(channel)
        if measured:
            values = [row[1] for row in measured]
            summary[channel] = f'{min(values):+.2f} / {max(values):+.2f}{unit}'
    mixed = profile['source_purity'] == 'mixed_vocal'
    wet = 'wet_vocal' in profile['warnings']
    notes = []
    if mixed:
        notes.append(tr('混合人声可能包含和声，建议先试听参考唱段。'))
    if wet:
        notes.append(tr('检测到较强的立体声残响或叠唱，请核对唱段。'))
    start, end = profile['span']
    return {
        'available': True, 'jobId': str(job), 'recipeId': recipe['id'],
        'suggestedName': recipe['metadata']['name'],
        'suggestedTags': tr('原唱参考') + (', ' + tr('混合人声') if mixed else ''),
        'spanText': f'{clock(start)}–{clock(end)}', 'noteCount': profile['note_count'],
        'qualityTier': profile['quality_tier'], 'sourcePurity': profile['source_purity'],
        'qualityNote': ' '.join(notes), 'channels': profile['channels'], 'summary': summary,
    }


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _time_text(value):
    try:
        return datetime.fromtimestamp(float(value)).strftime('%Y-%m-%d %H:%M')
    except (TypeError, ValueError, OSError, OverflowError):
        return tr('时间未记录')


def _status_text(state):
    state = _text(state) or 'ready'
    return tr(TASK_STATES.get(state, state))


def _next_text(action):
    action = _text(action) or 'needs_review'
    return tr(task_contract.NEXT.get(action, action))


def _search_text(row, path, status_text, next_text):
    request = row.get('request') if isinstance(row.get('request'), dict) else {}
    values = [
        row.get('title'), path.name, str(path), row.get('state'), status_text, next_text,
        request.get('source_title'), request.get('bv'), request.get('source_audio'),
        request.get('source_kind'), request.get('voice_mode'),
    ]
    return ' '.join(str(value) for value in values if value not in (None, ''))


def _list_row(row):
    path = Path(row['path'])
    title = _text(row.get('title')) or path.name or tr('未命名任务')
    state = _text(row.get('state')) or _text((row.get('status') or {}).get('state')) or 'ready'
    next_action = _text(row.get('next_action')) or 'needs_review'
    status_text = _status_text(state)
    next_text = _next_text(next_action)
    updated = _time_text(row.get('modified'))
    request = row.get('request') if isinstance(row.get('request'), dict) else {}
    source = _text(request.get('bv'))
    if not source:
        source_path = _text(request.get('source_audio'))
        source = Path(source_path).name if source_path else _text(request.get('source_title'))
    # A short task directory name still disambiguates copies of the same song.
    source = ' · '.join(dict.fromkeys(part for part in (source, path.name) if part and part != title))
    return {
        'jobId': str(path),
        'title': title,
        'statusText': status_text,
        'summary': updated + ' · ' + next_text,
        'sourceText': source,
        'state': state,
        'modified': float(row.get('modified') or 0),
        'searchText': _search_text(row, path, status_text, next_text),
    }


def cached_scan():
    return [_list_row(row) for row in task_store.list_cached_rows()]


def scan(check=None):
    """Return the current task-library projection as ``list[dict]``.

    ``check`` is the shared worker's zero-argument cancellation callback.  A
    cancelled scan raises ``InterruptedError`` and never exposes a partial list.
    """
    rows = task_store.records(check=check)
    _cancelled(check)
    return [_list_row(row) for row in rows]


def _artifact(job, row):
    state = _text(row.get('state')) or 'unknown'
    path = _text(row.get('path'))
    role = _text(row.get('role')) or 'artifact'
    audio_label = {'download': '导入音频', 'audio': '原曲音频', 'exports': '导出音频'}.get(row.get('producer'))
    label = tr((audio_label if role == 'audio' else None) or ARTIFACT_ROLES.get(role, role))
    filename = Path(path).name if path else ''
    if filename:
        label += ' · ' + filename
    status_text = tr(ARTIFACT_STATES.get(state, state))
    existing = bool(path) and state in _USABLE_STATES and Path(path).is_file()
    return {
        'id': _text(row.get('id')),
        'label': label,
        'statusText': status_text,
        'available': existing,
        'openable': existing and Path(path).suffix.casefold() in OPENABLE_SUFFIXES,
        'path': path,
        'displayPath': str(Path(path).relative_to(job)) if path and Path(path).is_relative_to(job) else path,
        'role': role,
        'state': state,
        'bytes': row.get('bytes'),
        'sha256': _text(row.get('sha256')),
        'revision': _text(row.get('revision')),
    }


def _artifact_details(row, by_id):
    """Project verified provenance without inferring dependencies."""
    dependencies = []
    for dependency in row.get('dependencies') or ():
        if not isinstance(dependency, dict):
            continue
        key = _text(dependency.get('id'))
        upstream = by_id.get(key)
        if upstream is None:
            dependencies.append({
                'label': tr('上游文件未登记'),
                'displayPath': '',
                'statusText': tr('上游文件缺失'),
                'revision': _text(dependency.get('revision')),
            })
            continue
        path = _text(upstream.get('path'))
        role = _text(upstream.get('role'))
        expected = _text(dependency.get('revision'))
        state = _text(upstream.get('state')) if upstream.get('revision') == expected else 'stale'
        dependencies.append({
            'label': tr(ARTIFACT_ROLES.get(role, role or '产物')),
            'displayPath': Path(path).name if path else '',
            'statusText': tr(ARTIFACT_STATES.get(state, state or '未知')),
            'revision': expected,
        })
    sha256 = _text(row.get('sha256'))
    producer = _text(row.get('producer'))
    return {
        'producerText': tr(PRODUCER_LABELS.get(producer, producer or '未知步骤')),
        'sha256': sha256,
        'sha256Short': sha256[:12] + ('…' if len(sha256) > 12 else ''),
        'dependencies': dependencies,
    }


def _binding_projection(job, rows):
    """Project active manual selections without treating them as inferred outputs."""
    metadata = task_store.read_json(Path(job) / 'task.json')
    bindings = metadata.get('bindings') if isinstance(metadata.get('bindings'), dict) else {}
    by_id = {row['id']: row for row in rows}
    projected = {}
    for kind in BINDING_KINDS:
        binding = bindings.get(kind)
        if not isinstance(binding, dict):
            continue
        key = _text(binding.get('id'))
        row = by_id.get(key)
        if row is None:
            continue
        artifact = _artifact(job, row)
        projected[kind] = {
            'kind': kind,
            'label': tr(BINDING_LABELS[kind]),
            'id': key,
            'path': artifact['path'],
            'fileName': Path(artifact['path']).name,
            'displayPath': artifact['displayPath'],
            'state': artifact['state'],
            'statusText': artifact['statusText'],
            'available': artifact['available'],
            'openable': artifact['openable'],
            'sha256': artifact['sha256'],
            'revision': artifact['revision'],
        }
    return projected


def _binding_identity(job, kind):
    metadata = task_store.read_json(Path(job) / 'task.json')
    bindings = metadata.get('bindings') if isinstance(metadata.get('bindings'), dict) else {}
    binding = bindings.get(kind) if isinstance(bindings, dict) else None
    if not isinstance(binding, dict):
        return '', ''
    entry = binding.get('entry') if isinstance(binding.get('entry'), dict) else {}
    return _text(binding.get('id')), _text(entry.get('revision'))


def _require_binding_identity(job, kind, expected_id, expected_revision):
    actual = _binding_identity(job, kind)
    expected = (_text(expected_id), _text(expected_revision))
    if actual != expected:
        raise task_contract.ContractError('任务的人工登记已变化，请重新核对后再试。')
    return actual


def _artifact_index_revision(job):
    """Return a cheap snapshot token for an explicit rebuild confirmation."""
    path = Path(job) / 'artifacts.json'
    try:
        stat = path.stat()
    except FileNotFoundError:
        return ''
    return f'{stat.st_size}:{stat.st_mtime_ns}'


def _request_summary(row):
    request = row.get('request') if isinstance(row.get('request'), dict) else {}
    source_title = _text(request.get('source_title'))
    bv = _text(request.get('bv'))
    source_audio = _text(request.get('source_audio'))
    source = source_title or (Path(source_audio).name if source_audio else '')
    if bv:
        source = (source + ' · ' + bv) if source else bv
    mode = _text(request.get('voice_mode')) or 'single'
    lang_code = _text(request.get('language')).lower()
    language = (
        '日语' if lang_code.startswith('ja')
        else '英语' if lang_code.startswith('en')
        else '粤语' if lang_code.startswith('yue')
        else '中文'
    )
    steps = request.get('midi_steps', 8)
    if type(steps) is not int or steps <= 0:
        steps = 8
    from vwa.formats.music_timing import resolve_midi_quantization
    q_step, q_mode, q_grid, q_simplicity = resolve_midi_quantization(request)
    if q_step > 0:
        if q_mode == 'smart':
            q_text = f' · {tr("智能量化")} ({q_simplicity:g})'
        else:
            q_text = f' · {tr("网格量化")} {q_grid}'
    else:
        q_text = ''
    tools = request.get('tools') if isinstance(request.get('tools'), dict) else {}
    separation_device = _text(tools.get('separation_device')) or 'dml'
    midi_device = _text(tools.get('midi_device')) or 'dml'
    created = _text(request.get('created_at')).replace('T', ' ')[:19]
    values = [
        ('来源', source),
        ('处理方案', tr(MODE_LABELS.get(mode, mode)) + ' · ' + str(steps) + tr(' 步') + q_text),
        ('语言', tr(language)),
        ('设备', tr('分离 ') + DEVICE_LABELS.get(separation_device, separation_device)
         + tr(' / MIDI ') + DEVICE_LABELS.get(midi_device, midi_device)),
        ('创建', created),
        ('更新', _time_text(row.get('modified'))),
    ]
    rows = [{'label': tr(label), 'value': value} for label, value in values if value]
    preview = ' · '.join(value for _, value in values[:3] if value)
    return {'requestSummary': rows, 'requestPreview': preview}


def _task_log_path(job):
    root = Path(job).resolve()
    candidate = (root / 'pipeline.log').resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def _delivery(job, action, rows):
    """Resolve the actual artifacts for the advertised action from one inspection."""
    usable = [row for row in rows if row.get('state') in _USABLE_STATES and row.get('path') and Path(row['path']).is_file()]
    usable.sort(key=lambda row: row.get('state') != 'verified')
    by_path = {}
    for row in usable:
        by_path.setdefault(Path(row['path']), row)
    binding = {'mixdown_ready': 'mixdown', 'video_ready': 'video'}.get(action)
    if binding:
        try:
            path = task_contract.selected(job, binding, rows=rows)
        except task_contract.ContractError:
            meta = task_store.read_json(Path(job) / 'task.json')
            bound = (meta.get('bindings') or {}).get(binding) if isinstance(meta, dict) else None
            bound_id = bound.get('id') if isinstance(bound, dict) else None
            match = next((row for row in usable if row['id'] == bound_id), None)
            return ([match], Path(match['path'])) if match else ([], None)
        return ([by_path[path]], path) if path in by_path else ([], None)
    if action in ('awaiting_upload', 'awaiting_publish'):
        return [row for row in usable if row['role'] == 'publication'], None
    if action == 'awaiting_tuning':
        try:
            project = task_contract.selected(job, 'project', rows=rows)
        except task_contract.ContractError:
            project = None
        if project in by_path:
            return [by_path[project]], project
        exports = [row for row in usable if row['producer'] == 'exports' and row['role'] == 'editor_project']
        svps = [row for row in exports if Path(row['path']).suffix.casefold() == '.svp']
        baseline = next((row for row in svps if Path(row['path']) == job / 'exports/voices.svp'), None)
        midi = [row for row in usable if row['role'] == 'midi']
        supported = [row for row in exports if is_tuning_project(row)]
        selected = baseline or (svps[0] if len(svps) == 1 else supported[0] if len(supported) == 1
                                else exports[0] if len(exports) == 1 else None)
        return exports + midi, Path(selected['path']) if selected else None
    if action == 'audio_ready':
        request = task_store.read_json(job / 'request.json')
        depth = request.get('wav_bit_depth', 'float32') if isinstance(request, dict) else 'float32'
        audio_formats = request.get('audio_formats', ['wav']) if isinstance(request, dict) else ['wav']
        stem_names = [name for name in task_contract.requirements('separation', request) if name.startswith('audio/')]
        if depth != 'float32' and 'wav' in audio_formats and stem_names:
            exported = [job / 'exports' / name for name in stem_names]
            if all(path in by_path and by_path[path]['role'] == 'audio' for path in exported):
                return [by_path[path] for path in exported], None
        stems = [job / name for name in stem_names]
        if all(path in by_path and by_path[path]['role'] == 'audio' for path in stems):
            return [by_path[path] for path in stems], None
    return [], None


def _recovery(row, message=''):
    status = row.get('status') if isinstance(row.get('status'), dict) else {}
    state = _text(row.get('state')) or _text(status.get('state'))
    if not message:
        for key in ('error', 'failure', 'message', 'detail'):
            value = status.get(key)
            if isinstance(value, str) and value.strip():
                message = value.strip()
                break
    if message:
        message = message[:1600]
    if state in ('failed', 'cancelled', 'interrupted') or message:
        return {'state': state or 'unknown', 'message': message}
    return None


def _historical_rows(job, rows, check):
    """Project retired deliverable metadata, without opening or rehashing it."""
    entries = task_contract.read(job)['entries']
    active = {row['id'] for row in rows}
    history = []
    for key, entry in reversed(tuple(entries.items())):
        _cancelled(check)
        if (key not in active and entry.get('active') is False and not task_contract.legacy_voice_vsqx(entry)
                and entry['role'] in ('editor_project', 'tuned_project', 'mixdown', 'video', 'publication')):
            history.append({**entry, 'id': key, 'state': 'historical',
                            'path': str(task_contract.resolve(job, entry))})
    return history


def _creator_error(state, status):
    if state == 'paused':
        return tr('已安全暂停，已完成的中间步骤已保留，可随时从断点继续。')
    if state == 'cancelled':
        return tr('任务已停止，已完成的阶段已保留，可以继续处理。')
    if state == 'partial':
        return tr('本轮阶段已完成，可继续后续步骤。')
    if state == 'interrupted':
        return tr('上次处理未完成，可以接着处理。')
    if state != 'failed':
        return ''
    error = str(status.get('error') or '').casefold()
    if any(word in error for word in ('timeout', 'network', '网络', '下载', '连接')):
        return tr('下载未完成。请检查网络，或在设置里切换镜像源后重试。')
    if any(word in error for word in ('disk full', '空间不足', '磁盘空间')):
        return tr('磁盘空间不足。请清理中间缓存，或选择空间更充足的输出目录。')
    return tr('上次处理未完成。请确认素材仍在原处，再试一次；可打开日志查看详情。')


def detail(job, check=None, *, include_history=False):
    """Inspect one registered task and return its result/action projection.

    Artifact integrity and handoff are derived from the same inspected rows so
    the page never advertises a file or next step that the contract rejected.
    Unreadable or version-unknown task contracts keep their recorded task state,
    expose no openable artifacts, and disable task actions.
    """
    _cancelled(check)
    from vwa.state.negotiation_summary import load_receipt
    row = task_store.record(job)
    path = row['path']
    state = _text(row.get('state')) or _text((row.get('status') or {}).get('state')) or 'ready'
    title = _text(row.get('title')) or path.name or tr('未命名任务')
    status_text = _status_text(state)
    action = 'needs_review'
    artifacts, artifact_details, delivery, mix, open_path, targets = [], {}, [], [], None, {}
    binding_rows = {}
    vocals = {}
    error_message = ''
    try:
        rows = task_contract.inspect(path, check=check)
        _cancelled(check)
        action = task_contract.handoff(path, rows=rows)
        delivery, open_path = _delivery(path, action, rows)
        if action != 'processing':
            targets = studio_targets(path, rows)
        if state in ('done', 'partial') and action not in ('needs_review', 'processing'):
            mix, _ = _delivery(path, 'audio_ready', rows)
        deliver_ids = {item['id'] for item in delivery}
        ordered = sorted(rows, key=lambda row: (
            row['id'] not in deliver_ids,
            row['state'] != 'verified',
            row['role'] not in ('editor_project', 'midi', 'mixdown', 'video', 'audio'),
        ))
        if include_history:
            ordered.extend(_historical_rows(path, rows, check))
        vocals = preparation_vocals(path, rows)
        artifacts = [_artifact(path, item) for item in ordered]
        by_id = {item['id']: item for item in ordered}
        artifact_details = {item['id']: _artifact_details(item, by_id) for item in ordered}
        binding_rows = _binding_projection(path, rows)
        if action == 'audio_ready' and not delivery:
            action = 'needs_review'
    except InterruptedError:
        raise
    except (task_contract.ContractError, OSError, ValueError, KeyError, TypeError) as exc:
        error_message = str(exc) or exc.__class__.__name__
        action = 'needs_review'

    locked = task_store.locked(path)
    known_state = state in TASK_STATES
    manageable = not locked and known_state and not error_message
    metadata = task_store.read_json(path / 'task.json')
    bindings = metadata.get('bindings') if isinstance(metadata.get('bindings'), dict) else {}
    has_video_binding = bool(bindings.get('video'))
    has_project_binding = bool(bindings.get('project'))
    has_mixdown_binding = bool(bindings.get('mixdown'))
    has_publication = bool(metadata.get('publication'))
    log_path = _task_log_path(path)
    request = _request_summary(row)
    review_target = _preferred_review_target(artifacts, targets) if manageable else ''
    result = {
        'jobId': _job_id(path),
        'title': title,
        'state': state,
        'statusText': status_text,
        'nextAction': _next_text(action),
        'creatorError': _creator_error(state, row['status']),
        'canResume': not locked and not error_message and action in _RESUMABLE_ACTIONS,
        'canReprocess': not locked and known_state and row['request'].get('source_kind') in ('local', 'bilibili'),
        'canDispatch': not locked and not error_message and bool(delivery),
        'canRename': not locked,
        'canDelete': not locked,
        'canRegisterProject': manageable,
        'canRegisterMixdown': manageable,
        'canUnbindProject': manageable and has_project_binding,
        'canUnbindMixdown': manageable and has_mixdown_binding,
        'canUnbindVideo': manageable and has_video_binding,
        'canRebuildArtifacts': not locked,
        'canRegisterVideo': manageable,
        'hasProjectBinding': has_project_binding,
        'hasMixdownBinding': has_mixdown_binding,
        'hasVideoBinding': has_video_binding,
        'hasPublication': has_publication,
        'hasLog': log_path is not None,
        'logPath': str(log_path or ''),
        'artifactIndexRevision': _artifact_index_revision(path),
        'bindings': binding_rows if manageable else {},
        **request,
        'artifacts': artifacts,
        'styleProfile': prepared_style_view(path, load_prepared_style(path))
        if not locked and not error_message and state in ('done', 'partial', 'completed') else {'available': False},
        'negotiationReceipt': load_receipt(path),
        'preparationDiagnostics': preparation_diagnostics(path, review_target),
        'referenceVocalRoles': vocals if not locked and not error_message and action != 'processing' else {},
        'artifactDetails': artifact_details,
        'handoff': action,
        'delivery': {
            'artifactIds': [item['id'] for item in delivery],
            'openArtifactId': next((item['id'] for item in delivery if Path(item['path']) == open_path), ''),
        },
        'mixArtifactIds': [item['id'] for item in mix] if not locked and not error_message else [],
        'studioTargets': targets if not locked and not error_message else {},
    }
    recovery = _recovery(row, error_message)
    if recovery is not None:
        result['recovery'] = recovery
    return result


def task_primary_action(detail, *, running_here=False, work_busy=False):
    """Choose a next action from the task's verified delivery, never from inspection focus."""
    by_id = {row['id']: row for row in detail.get('artifacts', ()) if row['available']}
    handoff = detail.get('handoff')
    kind = artifact_id = ''
    artifact_ids = ()
    if running_here or handoff == 'processing':
        kind = 'progress'
    elif detail.get('canResume'):
        kind = 'retry'
    elif detail.get('canDispatch'):
        delivery = detail.get('delivery', {})
        artifact_id = delivery.get('openArtifactId') or ''
        artifact_ids = delivery.get('artifactIds', ())
        targets = detail.get('studioTargets', {})
        if handoff == 'mixdown_ready' and targets.get('video_mixdown'):
            kind, artifact_ids = 'video_mixdown', targets['video_mixdown']
        elif handoff in ('video_ready', 'awaiting_upload', 'awaiting_publish') and targets.get('publishing'):
            kind, artifact_ids = 'publishing', targets['publishing']
        elif handoff == 'audio_ready' and detail.get('mixArtifactIds'):
            kind, artifact_ids = 'audio_mixdown', detail['mixArtifactIds']
        elif handoff == 'awaiting_tuning' and is_tuning_project(by_id.get(artifact_id)):
            kind, artifact_ids = 'tuning', (artifact_id,)
        else:
            kind = 'delivery'
        if not artifact_ids or any(key not in by_id for key in artifact_ids):
            kind, artifact_id, artifact_ids = '', '', ()
        elif artifact_id not in artifact_ids:
            artifact_id = artifact_ids[0]
    return {'kind': kind, 'artifactId': artifact_id, 'artifactIds': list(artifact_ids),
            'enabled': bool(kind and (not work_busy or (kind == 'progress' and running_here)))}


def rename(job, name):
    """Rename task metadata through the existing bounded store command."""
    if not isinstance(name, str):
        raise ValueError('任务名必须是文本。')
    return task_store.rename(job, name)


def delete(job):
    """Delete a registered task through the existing reference-safe command."""
    return task_store.delete(job)


def task_log(job):
    """Return the bounded log path for one registered task."""
    row = task_store.record(job)
    path = _task_log_path(row['path'])
    if path is None:
        raise ValueError('此任务还没有处理日志。')
    return path


def register_external(job, kind, path, *, expected_binding_id='', expected_binding_revision='', check=None):
    """Validate and bind an external project or Mixdown without moving it."""
    if kind not in ('project', 'mixdown'):
        raise ValueError('Quick 只从此入口登记工程或 Mixdown。')
    job = task_store.known_job(job)
    source = Path(path).resolve()
    with job_lock(job):
        _cancelled(check)
        return task_contract.bind(job, kind, source, validate=True, dependencies=None, check=check)


def unlink_external(job, kind, *, expected_binding_id='', expected_binding_revision='', check=None):
    """Remove one task reference while leaving the referenced file untouched."""
    if kind not in BINDING_KINDS:
        raise ValueError('未知的人工登记类型。')
    job = task_store.known_job(job)
    with job_lock(job):
        _cancelled(check)
        artifact_id, _revision = _binding_identity(job, kind)
        if not artifact_id:
            raise task_contract.ContractError('任务当前没有此项人工登记。')
        task_contract.unbind(job, kind)
        return artifact_id


def rebuild_artifacts(job, *, expected_index_revision='', check=None):
    """Rebuild the task index after explicit confirmation, preserving its backup."""
    job = task_store.known_job(job)
    with job_lock(job):
        _cancelled(check)
        backup = task_contract.rebuild(job)
    return str(backup or '')


def register_existing_video(job, path, check=None):
    """Explicitly bind an independent local video without inferred upstreams."""
    job = task_store.known_job(job)
    video = Path(path).resolve()
    with job_lock(job):
        _cancelled(check)
        return task_contract.bind(job, 'video', video, validate=True, dependencies=[], check=check, only_unbound=False)


__all__ = (
    'ARTIFACT_ROLES', 'ARTIFACT_STATES', 'BINDING_KINDS', 'BINDING_LABELS', 'TASK_STATES',
    'TASK_MUTATION_CAPABILITIES', 'task_reference_blockers', 'task_projection_failure',
    'task_blocker_text', 'task_mutation_error', 'protect_task_detail', 'is_tuning_project',
    'OPENABLE_SUFFIXES', 'scan', 'detail', 'task_primary_action', 'rename', 'delete', 'task_log',
    'register_existing_video', 'register_external', 'unlink_external', 'rebuild_artifacts',
)
