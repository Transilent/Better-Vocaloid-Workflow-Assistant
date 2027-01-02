"""Local stdio entry point for the workspace's existing project services."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from threading import Event

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vwa.app import common
from vwa.state import mcp_runtime_tier as runtime_tier, song_commands
from vwa.state.project_state import read_project, resolve_paths, update_project


PROTOCOL_VERSIONS = ('2025-06-18', '2025-03-26', '2024-11-05')
SERVER_INFO = {'name': 'VWA', 'version': '4.3.3'}
MAX_REQUEST_BYTES = 16 * 1024 * 1024


class Scope:
    def __init__(self, exchange_root=None, jobs_dir=None):
        self.tier = runtime_tier.detect_runtime_tier()
        jobs_dir = jobs_dir or os.getenv('VWA_JOBS_DIR')
        self.jobs_dir = Path(jobs_dir).expanduser().resolve() if jobs_dir else None
        self.exchange_root = Path(exchange_root).resolve(strict=True) if exchange_root else None
        if self.exchange_root is not None and not self.exchange_root.is_dir():
            raise ValueError('交换目录须为文件夹。')

    def capabilities(self):
        return runtime_tier.capabilities(self.tier, [item[0].__name__ for item in TOOLS], SONG_ACTIONS)

    def jobs(self):
        paths = common._scan_job_root(self.jobs_dir) if self.jobs_dir else common.job_directories()
        return [path.resolve() for path in paths
                if any((path / name).is_file() for name in ('project.vwa.json', 'request.json'))]

    def job(self, project):
        candidate = Path(project)
        matches = [path for path in self.jobs() if
                   (path == candidate.resolve() if candidate.is_absolute() else path.name == project)]
        if len(matches) != 1:
            raise ValueError('找不到唯一对应的工程，请使用列表里显示的完整目录。')
        return matches[0]

    def asset(self, value, job=None, *, fallback_exchange=True):
        if not value:
            raise ValueError('请指定文件路径。')
        path = Path(value)
        if not path.is_absolute():
            base = job or self.exchange_root
            if base is None:
                raise ValueError('相对路径需要工程目录或交换目录。')
            cand = (base / path).resolve()
            if (fallback_exchange and job is not None and self.exchange_root is not None
                    and not cand.exists() and (self.exchange_root / path).exists()):
                path = self.exchange_root / path
            else:
                path = base / path
        path = path.resolve()
        roots = [item for item in (job, self.exchange_root) if item is not None]
        if not any(path.is_relative_to(root) for root in roots):
            raise ValueError('请选择工程或交换目录中的文件。')
        return path

    def new_file(self, value, job=None, *, overwrite=False):
        path = self.asset(value, job, fallback_exchange=False)
        if path.is_symlink() or path.is_dir():
            raise ValueError('输出目标不能是目录或符号链接。')
        if not overwrite and path.exists():
            raise FileExistsError('目标已经存在，请指定新文件名或传入 overwrite=true。')
        return path


def get_project_summary(scope, *, project):
    folder = scope.job(project)
    data = read_project(folder)
    return {'project': str(folder), 'title': data.get('title', folder.name), 'updated_at': data.get('updated_at', ''),
            'source': data['source'], **{name: data[name] for name in ('preparation', 'tuning', 'chorus', 'mixdown', 'delivery')}}


def list_projects(scope, *, project=None):
    if project:
        return get_project_summary(scope, project=project)
    rows = []
    for path in scope.jobs():
        try:
            proj = read_project(path)
        except (OSError, ValueError):
            continue
        rows.append({'project': str(path), 'title': proj.get('title', path.name),
                     'updated_at': proj.get('updated_at', ''), 'status': proj['preparation']['status']})
    return {'projects': rows}


def run_preparation(scope, **args):
    from vwa.state.song_ops_service import prepare_song
    return prepare_song(scope, **args)


def convert_score_project(scope, *, source, target_format, output_dir=None, project=None):
    job = scope.job(project) if project else None
    src = scope.asset(source, job)
    directory = scope.asset(output_dir, job) if output_dir else src.parent
    if scope.tier == runtime_tier.FULL:
        runtime_tier.require(scope.tier, 'convert_score_project')
    from vwa.formats.project_convert_service import convert_project_file
    return convert_project_file(src, target_format, directory)


def apply_tuning_style_and_export(scope, *, source, style, output, project=None, strength=.6, overwrite=False):
    from vwa.formats.project_io import read_source
    from vwa.tuning.preset_documents import freeze_recipe
    from vwa.tuning.style_patch import recipe_has_pitch
    from vwa.tuning.tuning_workflow import export_current_project
    job = scope.job(project) if project else None
    src = scope.asset(source, job)
    path = scope.new_file(output, job, overwrite=bool(overwrite))
    recipe = freeze_recipe(scope.asset(style, job).read_bytes())
    snapshot = read_source(src)
    file = export_current_project(src, snapshot.sha256,
                                  {'style_recipe': recipe, 'style_strength': strength,
                                   'style_pitch': recipe_has_pitch(recipe), 'expression_mode': 'preserve'},
                                  path, dict.fromkeys(('loudness', 'tension', 'breathiness'), 1.),
                                  allow_inplace=bool(overwrite))
    if job: update_project(job, {'tuning': {'active_project_path': file}})
    return {'file': file}


def analyze_and_correct_chorus(scope, *, source, output, project=None, layer='both',
                               pitch_strength=.6, timing_strength=.6, overwrite=False):
    from vwa.app.vwa_io import replace_file, resilient_tempdir
    from vwa.chorus.chorus_project import ChorusProject
    from vwa.chorus.chorus_review_service import apply_auto_tune_result, run_auto_tune_work
    if layer not in ('pitch', 'timing', 'both') or not all(0 <= v <= 1 for v in (pitch_strength, timing_strength)):
        raise ValueError('请选择音高、节奏或两者，强度须在 0 到 1 之间。')
    job = scope.job(project) if project else None
    path = scope.new_file(output, job, overwrite=bool(overwrite))
    current = ChorusProject.open(scope.asset(source, job))
    vocals = tuple(track for track in current.tracks if track.role == 'vocal')
    if not vocals or not current.score or not current.score.lanes:
        raise ValueError('请先在修音工程里导入人声和参照乐谱。')
    with resilient_tempdir(path.parent, '.vwa-chorus-') as work:
        working, suggestions, _known, _features, aligned = run_auto_tune_work(
            project=current, all_vocals=vocals, targets=vocals, kind=layer,
            selection=(current.start, current.end), timing_strength=timing_strength,
            pitch_strength=pitch_strength, known={}, cached_features={}, cache=work,
            stop=Event(), send=lambda _value: None,
        )
        corrected, resolved, changed, message = apply_auto_tune_result(working, suggestions, aligned, kind=layer)
        staged = corrected.save(work / 'corrected.vwachorus')
        if overwrite: replace_file(staged, path)
        elif os.name == 'nt': staged.rename(path)
        else: os.link(staged, path)
    return {'file': str(path), 'changed': bool(changed), 'message': message,
            'review_remaining': sum(row.review for index, row in enumerate(suggestions) if index not in resolved)}


def chorus_ops(scope, *, source, action, args=None, project=None, overwrite=False):
    from vwa.chorus.chorus_agent_ops import dispatch_op
    if args is not None and not isinstance(args, dict):
        raise ValueError('args 必须是对象。')
    payload = dict(args or {})
    allow_ow = bool(overwrite or payload.get('overwrite', False))
    if action == 'init' and allow_ow:
        payload['overwrite'] = True
    job = scope.job(project) if project else None
    target = scope.new_file(source, job, overwrite=allow_ow) if action == 'init' else scope.asset(source, job)
    if target in (job, scope.exchange_root) or target.is_dir():
        raise ValueError('source 必须指向允许目录内的修音工程文件。')
    def resolve_fields(item, *, top_action=''):
        out = dict(item)
        item_ow = bool(allow_ow or out.get('overwrite', False))
        for key in ('path', 'output', 'output_dir'):
            if out.get(key):
                out[key] = str(scope.new_file(out[key], job, overwrite=item_ow)
                               if (key == 'output' and top_action == 'render_clip') else scope.asset(out[key], job))
        for key in ('ops', 'candidates'):
            if key in out and out[key] is not None:
                children = out[key]
                if not isinstance(children, list) or not all(isinstance(c, dict) for c in children):
                    raise ValueError(f'{key} 必须是对象数组。')
                out[key] = [resolve_fields(child) for child in children]
        return out
    return dispatch_op(target, action, resolve_fields(payload, top_action=action))


def export_mixdown(scope, *, request, project=None, keep_audition=False, overwrite=False):
    from uuid import uuid4
    from vwa.app.vwa_io import replace_file
    from vwa.mixdown.mixdown_export import render_wav
    from vwa.mixdown.mixdown_request import export_guard_warnings, mixdown_export_state, normalize_mcp_mixdown_request

    job = scope.job(project) if project else None
    request = normalize_mcp_mixdown_request(request)
    if request.get('instrumental_path'):
        request['instrumental_path'] = str(scope.asset(request['instrumental_path'], job))
    final_output = scope.new_file(request['output_path'], job, overwrite=bool(overwrite))
    request['vocals'] = [{**row, 'path': str(scope.asset(row['path'], job))} for row in request['vocals']]
    inputs = {Path(row['path']).resolve() for row in request['vocals']} | (
        {Path(request['instrumental_path']).resolve()} if request.get('instrumental_path') else set())
    if final_output.resolve() in inputs:
        raise ValueError('导出目标不能覆盖输入音频文件。')
    if any(export_guard_warnings(request).values()) and not keep_audition:
        raise ValueError('混音正在独奏或对比原声。请恢复完整混音，或确认按当前试听导出。')
    if overwrite and final_output.exists():
        staged = final_output.with_name(f'.vwa-mix-{uuid4().hex}{final_output.suffix}')
        try:
            report = render_wav({**request, 'output_path': str(staged)})
            replace_file(staged, final_output)
        finally:
            staged.unlink(missing_ok=True)
        request['output_path'] = str(final_output)
        if isinstance(report, dict): report['output_path'] = str(final_output)
    else:
        request['output_path'] = str(final_output)
        report = render_wav(request)
    if job:
        update_project(job, {'mixdown': mixdown_export_state(request)}, replace=(('mixdown', 'request'),))
    return report


def package_delivery(scope, *, project):
    from vwa.app.process_control import job_lock
    from vwa.delivery.publication import build_pack

    job = scope.job(project)
    with job_lock(job):
        draft = resolve_paths(job, read_project(job))['delivery']
        path = build_pack(job, draft, Event())
        update_project(job, {'delivery': {'last_pack_dir': str(path)}})
    return {'directory': str(path)}


def get_diagnostics(scope):
    return runtime_tier.diagnostics_summary(scope, SERVER_INFO['version'])


EDIT_ACTIONS = ['edit_notes', 'edit_curves', 'batch', 'preview_edits']
WHITEBOX_ACTIONS = ['generate_harmony_track', 'audit_score', 'audit_tone_alignment', 'rescue_tone_pitch', 'inspect_phrases', 'arrange_phrase_styles', 'distill_style_card',
                    'inject_reference_to_score', 'diff_rendered_vocal', 'finalize_host_project']
SONG_ACTIONS = [*EDIT_ACTIONS, *WHITEBOX_ACTIONS, 'describe_capabilities', 'inspect_song', 'inspect_tuning',
                'compare_lyrics', 'apply_tuning', 'inspect_mixdown', 'diff_mixdown',
                'update_mixdown_and_render', 'preview_contact_sheet', 'get_journal',
                'checkpoint', 'list_checkpoints', 'restore_checkpoint', 'undo_last']


def song_ops(scope, *, action, project=None, args=None):
    from vwa.state import song_ops_service as songs, song_whitebox_ops as whitebox
    if action == 'describe_capabilities':
        return {**scope.capabilities(), 'actions': SONG_ACTIONS, 'actors': ['agent', 'human'], 'version': '2.1'}
    if not project:
        raise ValueError('该操作需要指定 project。')
    job = scope.job(project)

    def scoped(value, key=''):
        if isinstance(key, str) and key.startswith('_'):
            raise ValueError('Private arguments are not accepted.')
        if key in ('ffmpeg', 'ffprobe'):
            raise ValueError('不支持指定外部程序。')
        if key in ('vocal_paths', 'asset_paths'):
            if not isinstance(value, list):
                raise ValueError(f'{key} must be an array of paths.')
            return [scoped(item, 'path') for item in value]
        if key == 'voice_sources':
            if not isinstance(value, dict):
                raise ValueError('voice_sources must map voice names to audio paths.')
            return {k: scoped(v, 'path') for k, v in value.items()}
        if key == 'output_json' and value is not None:
            return str(scope.new_file(value, job))
        if key.endswith('_path') or key in ('output', 'path', 'source_audio',
                                            'reference_audio', 'rendered_audio',
                                            'backing_audio', 'package_dir'):
            return str(scope.asset(value, job)) if value is not None else None
        if key == 'source':
            if value in ('style', 'reference', 'blend'):
                return value
            return str(scope.asset(value, job)) if value is not None else None
        if isinstance(value, list):
            return [scoped(item) for item in value]
        if isinstance(value, dict):
            return {name: scoped(item, name) for name, item in value.items()}
        return value

    payload = scoped(args or {})
    if action == 'diff_mixdown':
        from vwa.mixdown.mixdown_metrics_diff import diff_audio_metrics
        return diff_audio_metrics(**payload)
    if action == 'preview_contact_sheet':
        from vwa.delivery.contact_sheet import build_contact_sheet
        return build_contact_sheet(**payload)
    if action == 'list_checkpoints':
        return {'checkpoints': song_commands.list_checkpoints(job, **payload)}
    if action in (*EDIT_ACTIONS, *WHITEBOX_ACTIONS, 'inspect_tuning', 'compare_lyrics',
                  'apply_tuning', 'update_mixdown_and_render', 'inspect_mixdown'):
        for folder in ('exports', 'mixdown', 'audio', 'lyrics', 'tuning', 'exports/report.json',
                       'lyrics/reference_lyrics.json', 'lyrics/backing_reference_lyrics.json', 'tuning/render_diff_report.json'):
            scope.asset(folder, job)
        payload['_asset'] = lambda path: scope.asset(path, job)
    if action in EDIT_ACTIONS:
        return getattr(songs, action)(job, **payload)
    if action in WHITEBOX_ACTIONS:
        return getattr(whitebox, action)(job, **payload)
    handlers = dict(inspect_song=songs.inspect_song, inspect_tuning=songs.inspect_tuning,
                    compare_lyrics=songs.compare_lyrics, apply_tuning=songs.apply_tuning,
                    inspect_mixdown=songs.inspect_mixdown,
                    update_mixdown_and_render=songs.update_mixdown_and_render,
                    get_journal=song_commands.read_journal, checkpoint=songs.create_checkpoint,
                    restore_checkpoint=song_commands.restore_checkpoint, undo_last=song_commands.undo_last_command)
    return handlers[action](job, **payload)


STRING = {'type': 'string', 'minLength': 1}
TEXT = {'type': 'string'}
BOOL = {'type': 'boolean'}
STRENGTH = {'type': 'number', 'minimum': 0, 'maximum': 1}
OBJECT = {'type': 'object'}
PROJECT = {'project': STRING}
TOOLS = (
    (list_projects, '列出歌曲工程，或传入 project 查看一首歌的详情。', PROJECT, []),
    (run_preparation, '准备本地素材或 B 站视频，也可继续已有工程。',
     {**PROJECT, 'source': STRING, 'imported_stems': OBJECT, 'language': STRING, 'lyrics': TEXT, 'separation_only': BOOL,
      'voice_mode': {'enum': ['dual', 'single']},
      'partition_policy': {'enum': ['raw', 'repair', 'limited', 'keep_unison', 'light_repair', 'strong_repair', 'preserve_unison']},
      'expression_tier': {'enum': ['notes_only', 'pitch_only', 'full_reference']},
      'project_formats': {'type': 'array', 'items': STRING},
      'auto_harmony_mode': {'enum': ['none', 'upper_3rd', 'lower_3rd', 'dual_3rd', 'octave_up', 'octave_down']},
      'svp_version': {'enum': ['sv1_compat', 'sv2_native']}}, []),
    (convert_score_project, '将乐谱或虚拟歌手工程转换到另一种格式。',
     {**PROJECT, 'source': STRING, 'target_format': STRING, 'output_dir': STRING}, ['source', 'target_format']),
    (apply_tuning_style_and_export, '应用唱腔风格文件并导出新的虚拟歌手工程。',
     {**PROJECT, 'source': STRING, 'style': STRING, 'output': STRING, 'strength': STRENGTH, 'overwrite': BOOL}, ['source', 'style', 'output']),
    (analyze_and_correct_chorus, '按工程内参照乐谱修正音高或节奏，并保存新工程。',
     {**PROJECT, 'source': STRING, 'output': STRING, 'layer': {'enum': ['pitch', 'timing', 'both']},
      'pitch_strength': STRENGTH, 'timing_strength': STRENGTH, 'overwrite': BOOL}, ['source', 'output']),
    (chorus_ops, '精细操控修音工程（支持观测曲线/音符、DP 和声、区间移调、分句绑轨、检查点、对比报告、工单扫描、A/B 矩阵渲染与批量事务）。',
     {**PROJECT, 'source': STRING, 'action': {'enum': [
         'init', 'status', 'add_track', 'update_track', 'import_score', 'set_lane_binding', 'set_pitch_engine',
         'inspect_window', 'report_accuracy', 'diff_report', 'find_issues', 'auto_tune_region',
         'transpose_region', 'harmony_region', 'split_note', 'merge_notes', 'shift_notes', 'set_note_target',
         'snap_notes', 'reset_notes', 'lock_original', 'set_pitch_curve', 'set_timing_edit', 'set_gain_curve',
         'clear_region', 'level_phrases', 'render_clip', 'render_ab_matrix', 'export_stems',
         'checkpoint', 'list_checkpoints', 'restore', 'undo', 'batch',
         'describe_capabilities', 'get_changes', 'scan_recordings', 'find_takes', 'select_take',
         'repair_region', 'detect_artifacts', 'measure_rendered', 'nudge_pitch', 'protect_region',
     ]}, 'args': OBJECT, 'overwrite': BOOL}, ['source', 'action']),
    (export_mixdown, '用混音工作台的处理链导出 WAV。request 使用原生混音参数。',
     {**PROJECT, 'request': {**OBJECT, 'required': ['output_path', 'vocals']},
      'keep_audition': BOOL, 'overwrite': BOOL}, ['request']),
    (package_delivery, '从工程的交付资料生成本地发布包。', PROJECT, ['project']),
    (get_diagnostics, '读取 VWA 版本和近期处理摘要。', {}, []),
    (song_ops, '检查、修改或撤销歌曲工程操作。',
     {**PROJECT, 'action': {'enum': SONG_ACTIONS}, 'args': {**OBJECT, 'description': (
         'audit_score accepts source, track_index and reference_text. inspect_tuning supports compact and curve_summary_only. '
         'audit_tone_alignment also accepts language (auto, zh, yue), include_rescued and min_severity. '
         'rescue_tone_pitch accepts note_ids or min_severity, intensity (light/standard/strong) and dry_run. '
         'inspect_phrases accepts attach_reference_lyrics as text. '
         'generate_harmony_track supports mode, key, scope (all or phrases), phrase_indices and dry_run. '
         'arrange_phrase_styles uses assignments [{phrase_indices, source, card}] (zero-based). '
         'distill_style_card requires name. inject_reference_to_score uses audio_path or voice_sources. '
         'diff_rendered_vocal requires rendered_audio. '
         'finalize_host_project validates host_ready and accepts target_host, voicebank_name, backing_audio, package_dir, dry_run. '
         'Pass if_revision and command_id for song mutations.')}},
     ['action']),
)


def schema(fields, required):
    return {'type': 'object', 'properties': fields, 'required': required, 'additionalProperties': False}


def validate(arguments, fields, required):
    if not isinstance(arguments, dict) or arguments.keys() - fields.keys() or set(required) - arguments.keys():
        raise ValueError('请按工具说明填写必填字段。')
    types = {'string': (str,), 'boolean': (bool,), 'number': (int, float), 'object': (dict,), 'array': (list,)}
    for name, value in arguments.items():
        expected = fields[name]
        if (('type' in expected and type(value) not in types[expected['type']])
                or ('enum' in expected and value not in expected['enum'])
                or ('minLength' in expected and not value.strip())
                or ('minimum' in expected and not expected['minimum'] <= value <= expected['maximum'])):
            raise ValueError(f'检查参数 {name} 的值或类型。')
        if 'items' in expected:
            for item in value:
                validate({name: item}, {name: expected['items']}, [])


def invoke(scope, params):
    from vwa.tuning.edit_policy import HardBoundaryError
    name = params.get('name')
    if name == 'get_project_summary':
        tool = (get_project_summary, '', PROJECT, ['project'])
    else:
        tool = next((entry for entry in TOOLS if entry[0].__name__ == name), None)
    if tool is None:
        return tool_result({'code': 'unknown_tool', 'message': '找不到所请求的工具。'}, failed=True)
    action, _, fields, required = tool
    args = params.get('arguments', {})
    try:
        validate(args, fields, required)
        # Desktop conversion validates its scoped paths before probing LibreSVIP.
        if scope.tier == runtime_tier.LIGHT:
            runtime_tier.require(scope.tier, name, args.get('action'))
        result = action(scope, **args)
        return tool_result(result)
    except runtime_tier.RuntimeRequiredError as error:
        return tool_result(dict(message=str(error), **vars(error)), failed=True)
    except HardBoundaryError as error:
        return tool_result(dict(code=error.code, error_code=error.code, message=str(error),
                                recovery_suggestions=error.conflict.recovery_suggestions), failed=True)
    except song_commands.CommandIdReuseError as error:
        return tool_result(dict(code=error.code, error_code=error.code, message=str(error), **vars(error)), failed=True)
    except song_commands.RevisionConflictError as error:
        return tool_result(dict(code='revision_conflict', message=str(error), **vars(error)), failed=True)
    except (ValueError, TypeError, KeyError, OSError, RuntimeError) as error:
        code = ('invalid_input' if isinstance(error, (ValueError, TypeError, KeyError))
                else 'file_error' if isinstance(error, OSError) else 'operation_failed')
        return tool_result({'code': code, 'message': str(error) or '操作未完成。'}, failed=True)
    except Exception as error:
        print(f'{name}: {type(error).__name__}', file=sys.stderr)
        return tool_result({'code': 'operation_failed', 'message': '操作未完成，请查看诊断摘要。'}, failed=True)


def tool_result(value, *, failed=False):
    return {'content': [{'type': 'text', 'text': json.dumps(value, ensure_ascii=False, default=str, allow_nan=False)}],
            'structuredContent': value, 'isError': failed}


def rpc_error(request_id, code, message):
    return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': message}}


def dispatch(scope, request):
    if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or not isinstance(request.get('method'), str):
        return rpc_error(None, -32600, 'Invalid request')
    method, request_id = request['method'], request.get('id')
    if 'id' not in request:
        return None
    params = request.get('params', {})
    if not isinstance(params, dict):
        return rpc_error(request_id, -32602, 'Invalid params')
    if method == 'initialize':
        agreed = params.get('protocolVersion')
        version = agreed if agreed in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        result = {'protocolVersion': version, 'capabilities': {'tools': {}}, 'serverInfo': SERVER_INFO}
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        result = {'tools': [
            {'name': fn.__name__, 'description': description, 'inputSchema': schema(fields, required)}
            for fn, description, fields, required in TOOLS
        ]}
    elif method == 'tools/call':
        result = invoke(scope, params)
    else:
        return rpc_error(request_id, -32601, 'Method not found')
    return {'jsonrpc': '2.0', 'id': request_id, 'result': result}


def serve(scope, reader, writer):
    while line := reader.readline(MAX_REQUEST_BYTES + 1):
        if len(line) > MAX_REQUEST_BYTES:
            while not line.endswith(b'\n') and (chunk := reader.readline(65536)): line = chunk
            response = rpc_error(None, -32600, f'Request exceeds {MAX_REQUEST_BYTES} byte limit')
        else:
            try:
                response = dispatch(scope, json.loads(line.decode('utf-8')))
            except (UnicodeError, json.JSONDecodeError, RecursionError):
                response = rpc_error(None, -32700, 'Parse error')
        if response is not None:
            writer.write(json.dumps(response, ensure_ascii=False, default=str, allow_nan=False) + '\n')
            writer.flush()


def main():
    cli = argparse.ArgumentParser(description='VWA local MCP service')
    cli.add_argument('--exchange-root', help='Directory for standalone input and output files')
    cli.add_argument('--jobs-dir', help='Parent directory of VWA song projects (VWA_JOBS_DIR)')
    options = cli.parse_args()
    if options.jobs_dir:
        os.environ['VWA_JOBS_DIR'] = str(Path(options.jobs_dir).expanduser().resolve())
    if not os.getenv('VWA_JOBS_DIR') and runtime_tier.detect_runtime_tier() == runtime_tier.LIGHT:
        options.jobs_dir = Path.home() / 'Documents/VWA/jobs'
    scope = Scope(options.exchange_root, options.jobs_dir)
    with os.fdopen(os.dup(sys.stdout.fileno()), 'w', encoding='utf-8', newline='\n') as messages:
        # Existing media services and their child processes may log to descriptor 1.
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        serve(scope, sys.stdin.buffer, messages)


if __name__ == '__main__':
    main()
