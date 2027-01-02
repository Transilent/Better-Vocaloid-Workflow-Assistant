"""Versioned job artifacts and human handoff, layered over producer receipts.

The index is evidence about files, never permission to delete them. Request and
producer receipts remain authoritative for inference and export cache reuse.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
import copy
import hashlib
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat as _stat
import threading
import time
from typing import Any, TypeAlias
from vwa.app.common import app_path, atomic_json, file_hash, locked, native_path, saved_path
from vwa.formats.conversion_registry import (
    BINDABLE_PROJECT_SUFFIXES as _BINDABLE_PROJECT_SUFFIXES,
    EDITOR_PROJECT_SUFFIXES as _EDITOR_PROJECT_SUFFIXES,
    MIDI_SUFFIXES as _MIDI_SUFFIXES,
    NATIVE_INSPECT_SUFFIXES as _NATIVE_INSPECT_SUFFIXES,
)
from vwa.state.project_state import read_preparation_status
from vwa.app.vwa_io import (
    SidecarBusy, cached_file_hash, file_hash as _RAW_FILE_HASH,
)
from vwa.app.vwa_paths import is_link_reparse

_PathLike: TypeAlias = str | Path
_NATIVE_INSPECT_NON_SVP_USTX: frozenset[str] = _NATIVE_INSPECT_SUFFIXES - {'.svp', '.ustx'}
SCHEMA: int = 1
STYLE_PROFILE_FILE: str = 'exports/style_profile.json'
STYLE_PROFILE_SCHEMA: int = 1
STYLE_PROFILE_CHANNELS: tuple[str, ...] = ('pitch', 'loudness', 'tension', 'breathiness', 'voicing')
_LOG = logging.getLogger(__name__)
MAX_BYTES: int = 8 * 1024**2
MAX_ENTRIES: int = 4096
STAGES: tuple[str, ...] = ('metadata', 'download', 'audio', 'separation', 'midi', 'subtitles', 'exports')
REQUIRED: dict[str, list[str]] = {
    'metadata': ['source-info.json', 'upstream-info.json', '发布简介草稿.txt'],
    'download': ['video/source.mp4', 'download-report.json'],
    'audio': ['audio/source.wav', 'cover.jpg', 'audio-info.json'],
    'separation': ['audio/vocals.wav', 'audio/instrumental.wav', 'separation-report.json'],
    'midi': ['midi/vocals.mid', 'midi/report.json'],
    'subtitles': ['subtitles/report.json'],
    'exports': ['exports/report.json'],
}


def requirements(key: str, request: Mapping[str, Any], *, job: _PathLike | None = None) -> list[str]:
    if key == 'audio' and job is not None and request.get('source_kind') == 'bilibili':
        if _json(Path(job) / 'audio-info.json').get('cover_kind') == 'deferred':
            return ['audio/source.wav', 'audio-info.json']
    if key == 'exports' and request.get('injection'):
        suffix = Path(request['injection']['score_path']).suffix.lower()
        if suffix not in _EDITOR_PROJECT_SUFFIXES:
            raise ContractError('Invalid injection score suffix')
        return ['exports/voices' + suffix, 'injection_receipt.json']
    if key == 'subtitles':
        return REQUIRED[key]
    if request.get('source_kind') == 'local':
        if key == 'download':
            return [request['input_file'], 'import-report.json']
        if key == 'audio':
            return ['audio/source.wav', 'audio-info.json']
    if key == 'separation' and request.get('imported_stems'):
        return ['audio/vocals.wav', 'separation-report.json'] + [
            f'audio/{name}.wav' for name in ('lead', 'backing', 'instrumental') if name in request['imported_stems']]
    if request.get('voice_mode', 'single') != 'single':
        if key == 'separation':
            return REQUIRED[key] + ['audio/lead.wav', 'audio/backing.wav']
        if key == 'midi':
            return ['midi/voices.mid', 'midi/report.json', 'midi/lead/lead.mid', 'midi/backing/backing.mid', 'midi/需要核对的音符.csv']
    return REQUIRED[key]
PARENTS = {'metadata': (), 'download': ('metadata',), 'audio': ('download',),
           'separation': ('audio',), 'midi': ('separation',),
           'subtitles': ('midi',), 'exports': ('midi', 'separation')}
NEXT = {'processing': '等待处理结束', 'retry': '继续 / 重试', 'continue': '继续处理',
        'audio_ready': '分轨音频已就绪', 'awaiting_tuning': '在编辑器中调音并导出 Mixdown',
        'mixdown_ready': '合成视频，或直接登记成品', 'video_ready': '准备封面与发布文案',
        'awaiting_upload': '上传并核对发布内容', 'awaiting_publish': '在创作中心核对并发布',
        'needs_review': '检查文件与依赖', 'ready': '开始处理'}
_LOCK = threading.RLock()


class ContractError(ValueError):
    pass


def _json(path: _PathLike, default: dict[str, Any] | None = None) -> dict[str, Any]:
    path = Path(path)
    io_path = Path(native_path(path))
    try:
        info = io_path.lstat()
    except FileNotFoundError:
        return copy.deepcopy(default if default is not None else {})
    if is_link_reparse(info, io_path) or not _stat.S_ISREG(info.st_mode):
        raise ContractError('任务记录不能是链接：' + path.name)
    if info.st_size > MAX_BYTES:
        raise ContractError('任务记录超出大小限制：' + path.name)
    try:
        value = json.loads(io_path.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, UnicodeError) as exc:
        raise ContractError('任务记录无法读取：' + path.name + '。请先检查文件。') from exc


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def _sha(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None


def _safe(path: _PathLike, boundary: _PathLike | None = None, *, _verified_dirs: set[Path] | None = None) -> Path:
    path = Path(os.path.abspath(path))
    if boundary is not None:
        boundary = Path(os.path.abspath(boundary))
        if path == boundary or not path.is_relative_to(boundary):
            raise ContractError('任务产物路径超出任务目录。')
        # Check relative segments strictly inside boundary so an internal symlink
        # cannot escape the task directory, without walking ancestors above it.
        verified = []
        current = path
        while current != boundary and current.parent != current:
            if _verified_dirs is not None and current in _verified_dirs:
                break
            native = native_path(current)
            try:
                info = os.lstat(native)
            except FileNotFoundError:
                current = current.parent
                continue
            if is_link_reparse(info, native):
                raise ContractError('文件路径包含链接或重解析点：' + str(path))
            if current != path and _stat.S_ISDIR(info.st_mode):
                verified.append(current)
            current = current.parent
        if _verified_dirs is not None:
            _verified_dirs.update(verified)
    return path


def location(job: _PathLike, path: _PathLike) -> dict[str, str]:
    job, path = Path(job).resolve(), _safe(path)
    if path.is_relative_to(job):
        return {'kind': 'task', 'path': path.relative_to(job).as_posix()}
    return {'kind': 'external', 'path': saved_path(path)}


def resolve(job: _PathLike, entry: Mapping[str, Any], *, _job_root: Path | None = None,
            _verified_dirs: set[Path] | None = None) -> Path:
    loc = entry['location']
    if not isinstance(loc, dict) or not isinstance(loc.get('path'), str):
        raise ContractError('产物位置无效。')
    name = loc['path']
    if loc.get('kind') == 'task':
        relative = PurePosixPath(name)
        if (not name or relative.is_absolute() or '..' in relative.parts or '\\' in name
                or ':' in name or name in ('.', '')):
            raise ContractError('产物相对路径无效。')
        root = _job_root if _job_root is not None else Path(job).resolve()
        return _safe(root / name, root, _verified_dirs=_verified_dirs)
    if loc.get('kind') != 'external' or not (name.startswith('@/') or Path(name).is_absolute()):
        raise ContractError('外部引用必须使用明确的完整路径。')
    return _safe(app_path(name, resolve_links=False), _verified_dirs=_verified_dirs)


def style_profile_path(job: _PathLike, name: str) -> Path:
    return resolve(job, {'location': {'kind': 'task', 'path': name}})


def record_skipped_style_profile(job: _PathLike, reason: str) -> None:
    path = style_profile_path(job, 'exports/report.json')
    report = _json(path)
    report['style_profile'] = {'status': 'skipped', 'reason': reason}
    atomic_json(path, report)


def read_style_profile(job: _PathLike) -> dict[str, Any]:
    """Read an advertised snapshot and verify its recipe and job-local sources."""
    from vwa.tuning.preset_documents import STYLE_STRUCTURE_CONTRACT, validate_document
    from vwa.tuning.style_patch import MEASUREMENT_COUNTS, REFERENCE_MEASUREMENT, reference_measurement

    report = _json(style_profile_path(job, 'exports/report.json')).get('style_profile')
    if not isinstance(report, dict) or report.get('status') != 'ready' or report.get('file') != STYLE_PROFILE_FILE:
        return {}
    path = style_profile_path(job, STYLE_PROFILE_FILE)
    if not path.is_file() or file_hash(path) != report.get('sha256'):
        return {}
    profile = _json(path)
    if profile.get('schema_version') != STYLE_PROFILE_SCHEMA or profile.get('status') != 'ready':
        return {}
    audio_name, project_name = profile['audio_path'], profile['project_path']
    if (audio_name not in ('audio/lead.wav', 'audio/vocals.wav')
            or not isinstance(project_name, str) or not project_name.startswith('exports/')
            or Path(project_name).suffix not in _NATIVE_INSPECT_SUFFIXES):
        return {}
    for key in ('audio', 'project'):
        source = style_profile_path(job, profile[key + '_path'])
        if not source.is_file() or cached_file_hash(source) != profile[key + '_sha256']:
            return {}
    span = profile['span']
    if (not isinstance(span, list) or len(span) != 2
            or not all(type(value) in (int, float) and math.isfinite(value) for value in span)
            or span[1] <= span[0] or type(profile['note_count']) is not int or profile['note_count'] <= 0
            or profile['quality_tier'] not in ('high', 'medium', 'low')
            or profile['source_purity'] not in ('independent_lead', 'mixed_vocal')
            or any(not isinstance(profile[key], dict) for key in ('summary', 'evidence'))
            or not isinstance(profile['warnings'], list)
            or profile['voice'] != Path(audio_name).stem
            or not isinstance(profile['channels'], list) or not profile['channels']
            or any(channel not in STYLE_PROFILE_CHANNELS for channel in profile['channels'])
            or type(profile['track_index']) is not int or profile['track_index'] < 0):
        return {}
    recipe = validate_document(profile['recipe'])
    if recipe['type'] != 'style_recipe' or recipe['requires']['engine_contract'] != STYLE_STRUCTURE_CONTRACT:
        return {}
    counts = {'notes': profile['note_count'], **{key: profile['summary'].get(key, 0) for key in MEASUREMENT_COUNTS[1:]}}
    evidence, _, _ = reference_measurement([
        {'kind': REFERENCE_MEASUREMENT, 'curves': profile['evidence'], 'counts': counts},
    ])
    return {**profile, 'recipe': recipe, 'evidence': evidence}


def _is_unsafe_task_location(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    loc = entry.get('location')
    if not isinstance(loc, dict) or loc.get('kind') != 'task':
        return False
    name = loc.get('path')
    if not isinstance(name, str):
        return False
    relative = PurePosixPath(name)
    return (not name or relative.is_absolute() or '..' in relative.parts
            or '\\' in name or ':' in name or name in ('.', ''))


def read(job: _PathLike, *, _resolved_cache: dict[str, Path] | None = None,
         _job_root: Path | None = None, _verified_dirs: set[Path] | None = None) -> dict[str, Any]:
    data = _json(Path(job) / 'artifacts.json', {'schema': SCHEMA, 'entries': {}, 'stages': {}})
    if data.get('schema') != SCHEMA:
        raise ContractError('产物清单版本不受支持，请升级助手后继续。')
    entries, stages = data.get('entries'), data.get('stages')
    if not isinstance(entries, dict) or len(entries) > MAX_ENTRIES or not isinstance(stages, dict):
        raise ContractError('产物清单结构无效。')
    job_root = Path(job).resolve() if _job_root is None else _job_root
    verified_dirs = set() if _verified_dirs is None else _verified_dirs
    valid_entries = {}
    quarantined = []
    for key, entry in entries.items():
        # Preserve Bucket C path-traversal fail-closed protection.
        if _is_unsafe_task_location(entry):
            raise ContractError('产物相对路径无效。')
        try:
            resolved = _validate_entry(job, key, entry, _job_root=job_root, _verified_dirs=verified_dirs)
        except ContractError as exc:
            if '超出任务目录' in str(exc) or '重解析点' in str(exc):
                raise
            quarantined.append(str(key))
            _LOG.warning('Quarantined malformed artifact entry %s in %s: %s', key, job_root.name, exc)
            continue
        valid_entries[key] = entry
        if _resolved_cache is not None:
            _resolved_cache[key] = resolved
    if quarantined:
        data['entries'] = valid_entries
        data['quarantined_entries'] = quarantined
    valid_stages = {}
    for key, value in stages.items():
        if (key not in STAGES or not isinstance(value, dict)
                or value.get('state') not in ('ready', 'running', 'paused', 'failed', 'cancelled', 'invalidated')
                or (value.get('generation') is not None and not _sha(value['generation']))):
            _LOG.warning('Skipped malformed stage entry %s in %s', key, job_root.name)
            continue
        valid_stages[key] = value
    if len(valid_stages) != len(stages):
        data['stages'] = valid_stages
    return data


def _validate_entry(job: _PathLike, key: Any, entry: Any, *, _job_root: Path | None = None,
                    _verified_dirs: set[Path] | None = None) -> Path:
    if (not isinstance(entry, dict) or not isinstance(key, str) or not re.fullmatch('[a-f0-9]{32}', key)
            or not _sha(entry.get('sha256')) or not _sha(entry.get('revision')) or type(entry.get('bytes')) is not int
            or entry['bytes'] < 0 or entry.get('retention') not in ('source', 'result', 'reference', 'cache')
            or not isinstance(entry.get('producer'), str) or not isinstance(entry.get('role'), str)
            or not isinstance(entry.get('dependencies'), list) or len(entry['dependencies']) > MAX_ENTRIES):
        raise ContractError('产物条目无效：' + str(key))
    resolved = resolve(job, entry, _job_root=_job_root, _verified_dirs=_verified_dirs)
    for dep in entry['dependencies']:
        if (not isinstance(dep, dict) or not isinstance(dep.get('id'), str)
                or not re.fullmatch('[a-f0-9]{32}', dep['id']) or not _sha(dep.get('revision'))):
            raise ContractError('产物依赖无效。')
    return resolved


def _metadata(job: _PathLike, *, _resolved_cache: dict[str, Path] | None = None,
              _job_root: Path | None = None, _verified_dirs: set[Path] | None = None) -> dict[str, Any]:
    value = _json(Path(job) / 'task.json')
    if value.get('schema') not in (None, SCHEMA): raise ContractError('任务登记版本不受支持。')
    bindings = value.get('bindings', {})
    if not isinstance(bindings, dict) or set(bindings) - {'project', 'mixdown', 'video'}:
        raise ContractError('人工成果登记无效。')
    publication = value.get('publication')
    if publication is not None and not isinstance(publication, dict): raise ContractError('发布登记无效。')
    sessions = value.get('calibration_sessions', {})
    if not isinstance(sessions, dict) or len(sessions) > 128: raise ContractError('校准任务登记无效。')
    job_root = Path(job).resolve() if _job_root is None else _job_root
    verified_dirs = set() if _verified_dirs is None else _verified_dirs
    for row in [*bindings.values(), *sessions.values(), *([publication] if publication else [])]:
        if not isinstance(row, dict) or 'id' not in row or 'entry' not in row:
            raise ContractError('成果登记缺少文件记录。')
        files = row.get('files', {})
        if not isinstance(files, dict):
            raise ContractError('关联文件登记无效。')
        for key, entry in [(row['id'], row['entry']), *files.items()]:
            resolved = _validate_entry(job, key, entry, _job_root=job_root, _verified_dirs=verified_dirs)
            if _resolved_cache is not None:
                _resolved_cache[key] = resolved
    if publication and not isinstance(publication.get('platforms', {}), dict):
        raise ContractError('发布登记无效。')
    value.setdefault('schema', SCHEMA)
    return value


@contextmanager
def _locked(job: _PathLike) -> Iterator[None]:
    """Unified single job-state lock shared with project_state.py (independent of run.lock)."""
    from vwa.state.project_state import PROJECT_FILE, job_state_lock

    job = Path(job).resolve()
    with _LOCK:
        _safe(job / (PROJECT_FILE + '.lock'), job)
        try:
            with job_state_lock(job, timeout=20.0):
                yield
        except SidecarBusy as error:
            raise ContractError('任务文件记录正在使用，请稍后重试。') from error


def _write(job: _PathLike, data: dict[str, Any]) -> None:
    data['updated_at'] = time.time()
    if len(data['entries']) > MAX_ENTRIES:
        raise ContractError('产物条目过多，请另建任务。')
    atomic_json(Path(job) / 'artifacts.json', data)


def legacy_voice_vsqx(entry: Mapping[str, Any]) -> bool:
    """Match only the old automatically published, unvoiced backend scratch."""
    location = entry.get('location') or {}
    return (entry.get('producer') == 'midi' and entry.get('role') == 'editor_project'
            and location.get('kind') == 'task' and location.get('path') in (
                'midi/vocals.vsqx', 'midi/lead/lead.vsqx', 'midi/backing/backing.vsqx'))


def _dependencies(data: Mapping[str, Any], producers: Iterable[str]) -> list[dict[str, Any]]:
    return [{'id': key, 'revision': entry['revision']} for key, entry in data['entries'].items()
            if entry['producer'] in producers and entry.get('active', True)
            and entry['role'] not in ('report', 'description_draft', 'publication_asset')
            and not legacy_voice_vsqx(entry)]


def _entry(job: _PathLike, path: _PathLike, role: str, producer: str, *, expected: str | None = None,
           signature: Any = None, retention: str = 'result', check: Callable[[], Any] | None = None) -> tuple[str, dict[str, Any]]:
    path = _safe(path)
    if producer in STAGES and not path.is_relative_to(Path(job).resolve()):
        raise ContractError('自动产物必须位于任务目录内。')
    exists = path.is_file()
    if not exists and not expected:
        raise FileNotFoundError(str(path))
    before = path.stat() if exists else None
    digest = expected or (file_hash(path, check=check) if check is not None else file_hash(path))
    if expected is None and before is not None:
        after = path.stat()
        if before.st_size != after.st_size:
            # Retry once if the file was still finishing a write; ignore benign mtime touches.
            before = after
            digest = file_hash(path, check=check) if check is not None else file_hash(path)
            if before.st_size != path.stat().st_size:
                raise ContractError('登记期间文件大小发生变化，请保存完成后重试。')
    if not _sha(digest):
        raise ContractError('产物校验值无效。')
    loc = location(job, path)
    key = _digest([producer, role, loc])[:32]
    row = {'location': loc, 'role': role, 'producer': producer, 'retention': retention,
           'bytes': path.stat().st_size if exists else 0, 'sha256': digest,
           'revision': _digest([digest, signature]), 'input_signature': signature,
           'dependencies': [], 'active': True, 'recorded_at': time.time()}
    return key, row


def register(job: _PathLike, specs: Iterable[Mapping[str, Any]], producer: str, *, signature: Any = None,
             replace: bool = True, parents: Iterable[str] | None = None, state: str | None = None,
             links: Iterable[str] = ()) -> list[str]:
    """Commit producer evidence. Never learn a new hash merely by inspecting a file."""
    job = Path(job).resolve()
    known = read(job)['entries'] if not replace else {}
    prepared, keys = [], []
    for spec in specs:
        key = _digest([producer, spec['role'], location(job, spec['path'])])[:32]
        keys.append(key)
        if key not in known:
            prepared.append(_entry(job, **spec, producer=producer, signature=signature))
    with _locked(job):
        data = read(job)
        deps = _dependencies(data, PARENTS.get(producer, ()) if parents is None else parents)
        deps.extend({'id': key, 'revision': data['entries'][key]['revision']} for key in links)
        for key, row in prepared:
            if replace or key not in data['entries']:
                row['dependencies'] = [dep for dep in deps if dep['id'] != key]
                row['generation'] = data['stages'].get(producer, {}).get('generation')
                data['entries'][key] = row
        if state and producer in STAGES:
            previous = data['stages'].get(producer, {})
            if replace or previous.get('state') not in ('invalidated', 'failed', 'cancelled', 'paused'):
                data['stages'][producer] = {'state': state, 'updated_at': time.time(),
                                           'generation': previous.get('generation')}
        _write(job, data)
    return keys


def begin_stage(job: _PathLike, stage: str) -> None:
    if stage not in STAGES:
        raise ContractError('未知处理阶段。')
    affected = {stage}
    for key in STAGES:
        if affected.intersection(PARENTS[key]):
            affected.add(key)
    with _locked(job):
        data = read(job)
        for key in affected:
            data['stages'][key] = {'state': 'running' if key == stage else 'invalidated',
                                   'reason': '上游阶段重新处理', 'updated_at': time.time(),
                                   'generation': _digest([time.time_ns(), os.getpid(), key])}
        _write(job, data)


def fail_stage(job: _PathLike, stage: str, state: str, error: Any) -> None:
    if stage not in STAGES:
        return
    with _locked(job):
        data = read(job)
        data['stages'].setdefault(stage, {}).update(state=state, error=str(error)[:2000], updated_at=time.time())
        _write(job, data)


def _role(name: str) -> str:
    if name in ('source-info.json', 'upstream-info.json'): return 'source_metadata'
    if name == '发布简介草稿.txt': return 'description_draft'
    suffix = Path(name).suffix.lower()
    if suffix in _MIDI_SUFFIXES: return 'midi'
    if suffix in _EDITOR_PROJECT_SUFFIXES: return 'editor_project'
    if name.endswith('.pitch.npz'): return 'absolute_pitch'
    if suffix in ('.wav', '.mp3', '.flac', '.ogg'): return 'audio'
    if suffix in ('.srt', '.ass', '.lrc'): return 'subtitles'
    if suffix in ('.mp4', '.mkv'): return 'source_video'
    if suffix in ('.jpg', '.png', '.webp'): return 'cover'
    return 'report'


def index_stage(job: _PathLike, stage: str, files: Iterable[str] = (), *,
                receipt: Mapping[str, Any] | None = None, replace: bool = False) -> list[str]:
    expected = dict((receipt or {}).get('sha256', {}))
    if stage == 'midi':
        report = _json(Path(job) / 'midi/report.json')
        if report.get('merged_sha256'): expected['midi/voices.mid'] = report['merged_sha256']
        files = [name for name in files if not any(
            name == f'midi/{voice}/{voice}.mid' and (Path(job) / f'midi/{voice}/report.json').is_file()
            for voice in ('lead', 'backing')) and not (
                name == 'midi/vocals.mid' and report.get('midi_sha256'))]
        if report.get('merged_ustx_sha256') and (Path(job) / 'midi/voices.ustx').is_file():
            expected['midi/voices.ustx'] = report['merged_ustx_sha256']
            if 'midi/voices.ustx' not in files:
                files.append('midi/voices.ustx')
    specs = [{'path': Path(job) / name, 'role': _role(name), 'expected': expected.get(name),
              'retention': 'source' if stage in ('download', 'audio') else 'result'} for name in files]
    # Optional original artwork is a real cover; a decoded video frame has its own role.
    if stage == 'metadata':
        from vwa.delivery.cover_art import cached_cover
        info = _json(Path(job) / 'source-info.json')
        cover = cached_cover(info, Path(job))
        if cover:
            image, _ = cover
            specs.extend({'path': p, 'role': 'original_cover' if p == image else 'report'}
                         for p in (image, Path(job) / 'original-cover.json'))
    return register(job, specs, stage, signature=(receipt or {}).get('signature'),
                    replace=replace, state='ready')


def index_voice(job: _PathLike, voice: str, *, replace: bool = False) -> list[str]:
    folder = Path(job) / 'midi' / ('' if voice == 'vocals' else voice)
    report = _json(folder / 'report.json')
    hashes = {**report.get('native_sha256', {}), **report.get('output_sha256', {})}
    if report.get('midi_sha256'): hashes.setdefault('mid', report['midi_sha256'])
    specs = [{'path': folder / (voice + '.' + suffix), 'role': _role(voice + '.' + suffix),
              'expected': digest} for suffix, digest in hashes.items()]
    if not specs:
        return []
    specs.append({'path': folder / 'report.json', 'role': 'report'})
    return register(job, specs, 'midi', signature=report.get('input_signature'), replace=replace)


def retire_exports(job: _PathLike, files: Iterable[str]) -> None:
    """Deactivate superseded export records while preserving their files."""
    names = set(files)
    for name in names:
        resolve(job, {'location': {'kind': 'task', 'path': name}})
    with _locked(job):
        data = read(job)
        changed = False
        for row in data['entries'].values():
            loc = row.get('location', {})
            if row.get('producer') == 'exports' and loc.get('kind') == 'task' and loc.get('path') in names:
                if row.get('active', True):
                    row['active'] = False
                    changed = True
        if changed:
            _write(job, data)


def index_export(job: _PathLike, item: Mapping[str, Any], *, replace: bool = False) -> list[str]:
    if item.get('kind') == 'clean_base':
        return []
    if item.get('active') is False:
        retire_exports(job, [item['file']])
        return []
    path = resolve(job, {'location': {'kind': 'task', 'path': item['file']}})
    role = _role(item['file'])
    key = _digest(['exports', role, location(job, path)])[:32]
    # Missing/changed legacy exports still have useful receipt evidence. Do not
    # parse their current contents or adopt new attached audio while rebuilding.
    needs_links = role == 'editor_project' and (replace or key not in read(job)['entries'])
    can_read = needs_links and path.is_file() and (replace or file_hash(path) == item['sha256'])
    links = _index_project_audio(job, path, accept=replace) if can_read else []
    parents = (('separation',) if _role(item['file']) == 'audio' else
               ('midi', 'separation', 'calibration') if path.suffix.lower() == '.svp' else ('midi', 'separation'))
    return register(job, [{'path': path, 'role': _role(item['file']), 'expected': item['sha256']}],
                    'exports', signature=item.get('input_signature'), replace=replace, parents=parents, links=links)


def _project_audio_paths(path: Path) -> list[Path]:
    if path.suffix.lower() == '.vprx':
        return []  # Backing tracks are embedded in the project archive.
    if path.stat().st_size > 64 * 1024**2: raise ContractError('工程文件过大。')
    base = path.parent
    if path.suffix.lower() == '.svp':
        from vwa.formats.project_io import project_data
        value = project_data(path)
        names = [t.get('mainRef', {}).get('audio', {}).get('filename') for t in value.get('tracks', [])
                 if t.get('mainRef', {}).get('isInstrumental')]
    elif path.suffix.lower() == '.ustx':
        from vwa.formats.project_io import read_ustx
        names = [part.get('relative_path') or part.get('file_path') for part in read_ustx(path).get('wave_parts', [])]
    elif path.suffix.lower() == '.vsqx':
        import xml.etree.ElementTree as ET
        names = [element.text for element in ET.parse(path).iter() if element.tag.rsplit('}', 1)[-1] == 'filePath']
        base = path.parent / (path.stem + '.wavparts')
    else:
        return []
    result = set()
    for name in names:
        if not isinstance(name, str) or not name.strip(): continue
        resource = Path(name)
        resolved = _safe(resource if resource.is_absolute() else base / resource)
        if resolved == path: raise ContractError('工程的音频引用不能指向工程自身。')
        result.add(resolved)
    return sorted(result)


def _index_project_audio(job: _PathLike, path: Path, *, accept: bool) -> list[str]:
    known = read(job)['entries']
    specs = []
    for audio in _project_audio_paths(path):
        expected = None
        if not accept:
            expected = next((row['sha256'] for row in known.values()
                             if resolve(job, row) == audio and row['role'] in ('audio','project_audio')), None)
        specs.append({'path':audio, 'role':'project_audio', 'expected':expected, 'retention':'cache'})
    return register(job, specs, 'project_reference', replace=accept, parents=()) if specs else []


def reconcile(job: _PathLike) -> dict[str, Any]:
    """Migrate known producer receipts, including successfully committed partial outputs."""
    job = Path(job).resolve()
    read(job)  # Refuse an unsupported/corrupt index before writing anything.
    status = read_preparation_status(job)
    request = _json(job / 'request.json')
    for stage in STAGES:
        if stage == 'midi':
            for voice in ('vocals', 'lead', 'backing'):
                if (job / 'midi' / ('' if voice == 'vocals' else voice) / 'report.json').is_file():
                    index_voice(job, voice)
        row = status.get('steps', {}).get(stage, {})
        if row.get('state') == 'done':
            files = requirements(stage, request, job=job)
            expected = row.get('receipt', {}).get('sha256', {})
            available = [name for name in files if name in expected or (job / name).is_file()]
            index_stage(job, stage, available, receipt=row.get('receipt'))
    for item in _json(job / 'exports/receipts.json').values():
        if isinstance(item, dict) and isinstance(item.get('file'), str) and _sha(item.get('sha256')):
            index_export(job, item)
    for row in _json(job / 'expression-result.json').get('tracks', {}).values():
        if _sha(row.get('sha256')):
            register(job, [{'path':app_path(row['project']), 'role':'calibrated_project', 'expected':row['sha256']}],
                     'calibration_result', replace=False, parents=('audio','midi'))
    report = _json(job / 'subtitles/report.json')
    if report.get('sha256'):
        register(job, [{'path': resolve(job, {'location': {'kind': 'task', 'path': name}}),
                        'role': 'subtitles', 'expected': digest} for name, digest in report['sha256'].items()],
                 'subtitles', replace=False)
    # User selections live outside the rebuildable artifact index.
    meta = _metadata(job)
    bindings = meta.get('bindings', {})
    publication = meta.get('publication')
    sessions = meta.get('calibration_sessions', {})
    if bindings or publication or sessions:
        with _locked(job):
            data = read(job)
            def restore(key, row):
                previous = data['entries'].get(key)
                if not previous or previous.get('recorded_at', 0) < row.get('recorded_at', 0):
                    data['entries'][key] = row
            for binding in [*bindings.values(), *sessions.values(), *([publication] if publication else [])]:
                key, row = binding['id'], binding['entry']
                resolve(job, row)
                restore(key, row)
                for key, row in binding.get('files', {}).items():
                    restore(key, row)
            if publication and publication.get('files'):
                for key, row in publication['files'].items():
                    resolve(job, row)
                    data['entries'].setdefault(key, row)
            elif publication:
                bundle = resolve(job, publication['entry']).parent
                for item in _json(bundle / 'cleanup-inventory.json').get('entries', []):
                    name = item['file']
                    if Path(name).name != name or name in ('.', '..'): raise ContractError('发布产物路径无效。')
                    if name == 'manifest.json': continue
                    k, row = _entry(job, bundle / name, 'publication_asset', 'publication', expected=item['sha256'])
                    data['entries'].setdefault(k, row)
            _write(job, data)
    return read(job)


def rebuild(job: _PathLike) -> Path | None:
    """Explicit recovery: preserve the old index and rebuild from producer evidence."""
    job = Path(job).resolve()
    if locked(job): raise ContractError('任务正在运行，暂不能重建清单。')
    original = job / 'artifacts.json'
    backup = job / ('artifacts.backup-' + str(time.time_ns()) + '.json')
    with _locked(job):
        if original.exists(): original.replace(backup)
    try:
        reconcile(job)
    except BaseException:
        with _locked(job):
            if backup.exists(): backup.replace(original)
        raise
    return backup if backup.exists() else None


def inspect(job: _PathLike, *, verify: bool = True, check: Callable[[], Any] | None = None,
            artifact_ids: Iterable[str] | None = None, publication_platform: str | None = None) -> list[dict[str, Any]]:
    resolved_cache: dict[str, Path] = {}
    data = read(job, _resolved_cache=resolved_cache)
    entries = data['entries']
    if publication_platform is not None and publication_platform not in ('bilibili', 'xiaohongshu'):
        raise ContractError('未知发布平台。')

    def dependencies(entry):
        for dep in entry['dependencies']:
            if legacy_voice_vsqx(entries.get(dep['id'], {})):
                # The final exporter never read this derived scratch file.
                continue
            if publication_platform is not None and entry['role'] == 'publication':
                asset = entries.get(dep['id'])
                if asset and asset['role'] == 'publication_asset':
                    name = (resolved_cache.get(dep['id']) or resolve(job, asset)).name
                    # Only the fixed, generated assets of the other platform are
                    # optional. A bad manifest, video, base cover or source is
                    # a failure on both paths.
                    other = 'xiaohongshu' if publication_platform == 'bilibili' else 'bilibili'
                    other_names = {other + '_标题.txt', other + '_简介.txt'}
                    if other == 'bilibili':
                        other_names.update(('cover-bilibili-4-3.jpg', 'cover-bilibili-16-9.jpg'))
                    if name in other_names:
                        continue
            yield dep

    scope = None
    if artifact_ids is not None:
        scope, pending = set(), list(artifact_ids)
        while pending:
            key = pending.pop()
            if key not in scope and key in entries:
                scope.add(key)
                pending.extend(dep['id'] for dep in dependencies(entries[key]))
    results, own = {}, {}
    for key, entry in entries.items():
        if scope is not None and key not in scope:
            continue
        if check is not None and check():
            raise InterruptedError('已取消产物校验。')
        if not entry.get('active', True) or legacy_voice_vsqx(entry):
            continue
        try:
            path = resolved_cache.get(key) or resolve(job, entry)
            stat = os.stat(native_path(path))
            if not _stat.S_ISREG(stat.st_mode) or stat.st_size != entry['bytes']:
                own[key] = 'modified'
            elif not verify:
                own[key] = 'unchecked'
            else:
                digest = cached_file_hash(path, stat, check=check) if file_hash is _RAW_FILE_HASH else file_hash(path, check=check)
                own[key] = 'verified' if digest == entry['sha256'] else 'modified'
        except FileNotFoundError:
            own[key] = 'missing'
        except InterruptedError:
            raise
        except (OSError, ValueError):
            own[key] = 'unreadable'
    def state(key, visiting):
        if key in results: return results[key]
        if key in visiting: return 'invalid_dependency'
        entry = data['entries'].get(key)
        if not entry or key not in own: return 'missing_dependency'
        value = own[key]
        if value not in ('verified', 'unchecked'):
            results[key] = value; return value
        stage = data['stages'].get(entry['producer'], {})
        if stage.get('state') == 'invalidated' or (stage.get('generation')
                and stage.get('generation') != entry.get('generation')):
            value = 'stale'
        for dep in dependencies(entry):
            other = data['entries'].get(dep['id'])
            if (not other or other['revision'] != dep['revision']
                    or state(dep['id'], visiting | {key}) not in ('verified', 'unchecked')):
                value = 'stale'; break
        results[key] = value
        return value
    for key in own: state(key, set())
    return [{'id': key, **data['entries'][key], 'state': value,
             'path': str(resolved_cache.get(key) or resolve(job, data['entries'][key]))} for key, value in results.items()]


def _probe_ffmpeg_audio_readable(path: Path) -> None:
    """Verify any FFmpeg-readable audio container has a non-empty audio stream."""
    import subprocess
    from vwa.app.common import load_config, resolve_tools

    tools = resolve_tools(load_config(resolve_paths=False))
    ffmpeg = tools.get('ffmpeg')
    if not ffmpeg or not Path(ffmpeg).is_file():
        raise ContractError('Mixdown 音频格式需要 FFmpeg 读取，但未找到可用 FFmpeg。')
    ffprobe = Path(ffmpeg).with_name('ffprobe.exe' if os.name == 'nt' else 'ffprobe')
    kwargs: dict[str, Any] = {'stdout': subprocess.PIPE, 'stderr': subprocess.PIPE}
    if os.name == 'nt':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    if ffprobe.is_file():
        proc = subprocess.run(
            [str(ffprobe), '-v', 'error', '-select_streams', 'a:0',
             '-show_entries', 'stream=codec_type,sample_rate,duration', '-of', 'json', str(path)],
            timeout=20, **kwargs,
        )
        if proc.returncode == 0:
            payload = json.loads(proc.stdout.decode('utf-8', errors='replace') or '{}')
            if payload.get('streams'):
                return
    proc = subprocess.run(
        [str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-i', str(path),
         '-map', '0:a:0', '-t', '0.1', '-f', 'null', '-'],
        timeout=20, **kwargs,
    )
    if proc.returncode != 0:
        raise ContractError('Mixdown 音频无法读取或不含有效音轨。')


def bind(job: _PathLike, kind: str, path: _PathLike, *, validate: bool = True,
         dependencies: Sequence[Mapping[str, Any]] | None = None, expected_sha256: str | None = None,
         video_source: Mapping[str, Any] | None = None, check: Callable[[], Any] | None = None,
         only_unbound: bool = False) -> str:
    """Explicitly accept a user's completed file without changing automatic outputs."""
    if kind not in ('project', 'mixdown', 'video'):
        raise ContractError('未知人工产物类型。')
    job, path = Path(job).resolve(), _safe(path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise ContractError('请选择存在且非空的文件。')
    if validate:
        if kind == 'video':
            from vwa.formats.project_io import inspect_video
            inspect_video(path)
        elif kind == 'mixdown':
            import numpy as np
            import soundfile as sf
            try:
                info = sf.info(str(path))
                if info.frames <= 0 or info.samplerate <= 0:
                    raise ContractError('Mixdown 音频为空。')
                bad, total = 0, 0
                for block in sf.blocks(str(path), blocksize=65536, dtype='float32', always_2d=True):
                    total += block.size
                    bad += int(np.count_nonzero(~np.isfinite(block)))
                if total <= 0 or bad / total >= 0.01:
                    raise ContractError('Mixdown 含有大量无效采样。')
                if bad:
                    _LOG.warning('Mixdown %s contains %d sparse non-finite samples (<1%%); continuing.', path.name, bad)
            except (sf.LibsndfileError, RuntimeError):
                _probe_ffmpeg_audio_readable(path)
        elif path.suffix.lower() == '.svp':
            if path.stat().st_size > 64 * 1024**2: raise ContractError('工程文件过大。')
            from vwa.formats.project_io import project_data
            project_data(path)
        elif path.suffix.lower() in _NATIVE_INSPECT_NON_SVP_USTX:
            from vwa.formats.project_io import inspect_project
            inspect_project(path)
        elif path.suffix.lower() == '.ustx':
            if path.stat().st_size > 64 * 1024**2: raise ContractError('工程文件过大。')
            from vwa.formats.project_io import read_ustx
            read_ustx(path)
        elif path.suffix.lower() in _BINDABLE_PROJECT_SUFFIXES:
            if path.stat().st_size > 64 * 1024**2: raise ContractError('工程文件过大。')
        else:
            raise ContractError('请选择受支持的虚拟歌手工程文件。')
    key, entry = _entry(job, path, 'tuned_project' if kind == 'project' else kind, 'human', check=check)
    if expected_sha256 is not None and entry['sha256'] != expected_sha256:
        raise ContractError('待登记文件与已核验的导出摘要不符。')
    links = _index_project_audio(job, path, accept=True) if kind == 'project' else []
    source_entry = None
    if video_source is not None:
        if kind != 'video' or not isinstance(video_source, dict) or not _sha(video_source.get('sha256')):
            raise ContractError('视频来源回执无效。')
        source = _safe(video_source['path'])
        if source == path:
            raise ContractError('视频来源不能是本次成品。')
        source_entry = _entry(job, source, 'source_video', 'video_source', retention='reference', check=check)
        if source_entry[1]['sha256'] != video_source['sha256']:
            raise ContractError('手选原视频与合成回执不一致，请重新合成。')
    with _locked(job):
        data, meta = read(job), _metadata(job)
        if check and check():
            raise InterruptedError('已取消产物登记。')
        bindings = meta.setdefault('bindings', {})
        if only_unbound and (bindings.get(kind) or (kind == 'video' and meta.get('publication'))):
            raise ContractError('任务已登记此类产物或发布资料；不会替换现有登记。')
        if dependencies is None:
            # A deliberately edited score may replace a generated project. Bind
            # to source and MIDI, not the mutable generated editor project.
            producers = ('audio', 'midi') if kind == 'project' else ('audio', 'separation', 'midi') if kind == 'mixdown' else ('audio',)
            deps = [{'id': k, 'revision': row['revision']} for k, row in data['entries'].items()
                    if row['producer'] in producers and row['role'] in ('audio', 'midi') and row.get('active', True)]
            prior = bindings.get({'mixdown': 'project', 'video': 'mixdown'}.get(kind))
            if prior: deps.append({'id': prior['id'], 'revision': prior['entry']['revision']})
        else:
            deps = [dict(dep) for dep in dependencies]
            for dep in deps:
                current = data['entries'].get(dep.get('id'))
                if (not current or not current.get('active', True)
                        or current['revision'] != dep.get('revision')):
                    raise ContractError('待登记文件的上游修订已改变。')
        if source_entry:
            source_id, source_row = source_entry
            data['entries'][source_id] = source_row
            links.append(source_id)
        deps.extend({'id': k, 'revision': data['entries'][k]['revision']} for k in links)
        entry['dependencies'] = deps
        old = bindings.get(kind)
        if old and old['id'] != key and old['id'] in data['entries']:
            data['entries'][old['id']]['active'] = False
        if kind == 'video' and old and old['id'] != key and meta.get('publication'):
            meta.pop('publication', None)
            for row in data['entries'].values():
                if row.get('producer') == 'publication':
                    row['active'] = False
        data['entries'][key] = entry
        bindings[kind] = {'id': key, 'entry': entry, 'files': {k:data['entries'][k] for k in links}}
        # Authoritative user selection first; reconcile repairs an interrupted index write.
        atomic_json(job / 'task.json', meta)
        _write(job, data)
    return key


def update_metadata(job: _PathLike, **values: Any) -> None:
    with _locked(job):
        meta = _metadata(job)
        meta.update(values)
        atomic_json(Path(job) / 'task.json', meta)


def unbind(job: _PathLike, kind: str) -> None:
    if kind not in ('project', 'mixdown', 'video'): raise ContractError('未知人工产物类型。')
    with _locked(job):
        data, meta = read(job), _metadata(job)
        binding = meta.get('bindings', {}).pop(kind, None)
        if binding and binding['id'] in data['entries']: data['entries'][binding['id']]['active'] = False
        if kind == 'video':
            meta.pop('publication', None)
            for row in data['entries'].values():
                if row['producer'] == 'publication': row['active'] = False
        atomic_json(Path(job) / 'task.json', meta)
        _write(job, data)


def register_calibration(job: _PathLike, request: Mapping[str, Any]) -> None:
    specs = []
    profile = request.get('reference_calibration')
    if profile:
        path = app_path(profile)
        from vwa.tuning.tuning_expression_helpers import read_profile
        value = read_profile(path)
        specs.append({'path': path, 'role': 'calibration_profile', 'retention': 'reference'})
        for row in value['tracks'].values():
            for path in (row['baseline'], *(p['audio'] for p in row['probes'])):
                specs.append({'path': Path(path), 'role': 'calibration_audio', 'retention': 'reference'})
    for row in request.get('retained_expression', {}).get('tracks', {}).values():
        path = resolve(job, {'location': {'kind': 'task', 'path': row['file']}})
        specs.append({'path': path, 'role': 'retained_expression', 'expected': row['sha256'], 'retention': 'reference'})
    if specs:
        register(job, specs, 'calibration', replace=False)


def register_session(session: _PathLike) -> None:
    """Link an SV render handoff to its actual source task, when one exists."""
    session = Path(session).resolve()
    spec = _json(session)
    reference = Path(spec['reference']).resolve()
    job = reference.parent.parent
    if reference != job/'audio'/(spec['voice']+'.wav') or not (job/'request.json').is_file(): return
    keys = register(job, [{'path':session, 'role':'calibration_session', 'retention':'reference'},
                   {'path':Path(spec['project']), 'role':'calibration_input', 'expected':spec['project_sha256'], 'retention':'reference'},
                   {'path':reference, 'role':'calibration_input', 'expected':spec['reference_sha256'], 'retention':'reference'}],
             'calibration_session', parents=('audio','midi'))
    with _locked(job):
        data, meta = read(job), _metadata(job)
        entry = data['entries'][keys[0]]
        entry['dependencies'].extend({'id': k, 'revision': data['entries'][k]['revision']} for k in keys[1:])
        meta.setdefault('calibration_sessions', {})[keys[0]] = {'id':keys[0], 'entry':entry,
            'files':{k:data['entries'][k] for k in keys[1:]}}
        if len(meta['calibration_sessions']) > 128: raise ContractError('校准记录过多，请另建任务。')
        atomic_json(job/'task.json', meta)
        _write(job, data)


def selected(job: _PathLike, kind: str, *, verify: bool = True,
             rows: Sequence[Mapping[str, Any]] | None = None) -> Path | None:
    binding = _metadata(job).get('bindings', {}).get(kind)
    if not binding: return None
    entries = inspect(job, verify=verify) if rows is None else rows
    row = next((item for item in entries if item['id'] == binding['id']), None)
    if not row or row['state'] not in ('verified', 'unchecked'):
        raise ContractError('已登记的文件或其依赖已改变，请在“文件与下一步”中检查并重新登记。')
    return Path(row['path'])


def _midi_artifacts_complete(job: _PathLike, request: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> bool:
    """Check stage requirements instead of accepting any one MIDI file."""
    root = Path(job).resolve()
    expected = {root / name for name in requirements('midi', request)}
    states = {Path(row['path']): row.get('state') for row in rows if isinstance(row.get('path'), str)}
    return bool(expected) and all(states.get(path) in ('verified', 'unchecked') for path in expected)


def handoff(job: _PathLike, *, verify: bool = False, rows: Sequence[Mapping[str, Any]] | None = None) -> str:
    status = read_preparation_status(job)
    state = status.get('state', 'ready')
    if state == 'running':
        return 'processing' if locked(job) else 'retry'
    if state == 'paused':
        return 'continue'
    if state in ('failed', 'cancelled', 'interrupted'): return 'retry'
    rows = inspect(job, verify=verify) if rows is None else rows
    meta = _metadata(job)
    active = {row['id']: row for row in rows}
    for binding in meta.get('bindings', {}).values():
        if active.get(binding['id'], {}).get('state') not in ('verified', 'unchecked'):
            return 'needs_review'
    publication = meta.get('publication', {})
    if publication:
        entry = active.get(publication.get('id'), {})
        if entry.get('state') not in ('verified', 'unchecked'): return 'needs_review'
        return 'awaiting_publish' if 'waiting_review' in publication.get('platforms', {}).values() else 'awaiting_upload'
    for kind, action in (('video', 'video_ready'), ('mixdown', 'mixdown_ready')):
        if kind in meta.get('bindings', {}): return action
    if state == 'partial': return 'continue'
    if state == 'done':
        request = _json(Path(job) / 'request.json')
        if request.get('injection'):
            ready = any(row.get('role') == 'editor_project' and row.get('producer') == 'exports'
                        and row.get('state') in ('verified', 'unchecked') for row in rows)
            return 'awaiting_tuning' if ready else 'needs_review'
        if (any(row.get('role') == 'midi' and row.get('state') in ('verified', 'unchecked') for row in rows)
                and _midi_artifacts_complete(job, request, rows)):
            return 'awaiting_tuning'
        if 'midi' in status.get('planned_steps', ()) or status.get('steps', {}).get('midi', {}).get('state') == 'done':
            return 'needs_review'
        return 'audio_ready'
    return 'ready'


def register_publication(job: _PathLike, bundle: _PathLike, *, expected_video: Mapping[str, Any] | None = None,
                         new_video_binding: tuple[str, str] | None = None,
                         check: Callable[[], Any] | None = None) -> dict[str, dict[str, Any]]:
    job = Path(job).resolve()
    bundle = _safe(bundle)
    manifest = _json(bundle / 'manifest.json')
    if Path(manifest['source_job']).resolve() != Path(job).resolve():
        raise ContractError('发布资料与来源任务不一致。')
    video = _safe(manifest['video']['path'])
    video_sha = manifest['video']['sha256']
    video_stat = video.stat()
    if file_hash(video, check=check) != video_sha:
        raise ContractError('成品视频在准备发布期间发生变化。')
    new_entry = None
    if new_video_binding is not None:
        if (expected_video is not None or not isinstance(new_video_binding, tuple)
                or len(new_video_binding) != 2):
            raise ContractError('待登记成品的原绑定版本无效。')
        new_entry = _entry(job, video, 'video', 'human', expected=video_sha, check=check)
    if expected_video is not None:
        if (expected_video.get('role') != 'video' or expected_video.get('sha256') != video_sha
                or Path(expected_video.get('path', '')).resolve() != video):
            raise ContractError('发布资料未使用已核验的成品视频。')
    inventory = _json(bundle / 'cleanup-inventory.json')
    assets = []
    for item in inventory.get('entries', []):
        name = item['file']
        if Path(name).name != name or name in ('.', '..'): raise ContractError('发布产物路径无效。')
        if name == 'manifest.json': continue
        row = _entry(job, bundle / name, 'publication_asset', 'publication', check=check)
        if row[1]['sha256'] != item['sha256']:
            raise ContractError('发布文件在登记前已改变：' + name)
        assets.append(row)
    sources = []
    for name in ('source-info.json', 'upstream-info.json', '发布简介草稿.txt'):
        path = Path(job) / name
        if path.is_file(): sources.append(_entry(job, path, 'publication_source', 'publication'))
    key, entry = _entry(job, bundle / 'manifest.json', 'publication', 'publication')

    def matching_video(binding):
        if not binding:
            return False
        row = binding['entry']
        return (resolve(job, row) == video and row['sha256'] == video_sha
                and (expected_video is None or (binding['id'], row['revision']) ==
                     (expected_video.get('id'), expected_video.get('revision'))))

    if check and check():
        raise InterruptedError('已取消发布资料登记。')
    # Older clients can deliberately prepare an unregistered local clip. If a
    # matching binding exists, preserve its exact producer dependencies.
    before = _metadata(job).get('bindings', {}).get('video')
    if expected_video is None and new_entry is None and not matching_video(before):
        bind(job, 'video', video, validate=False, expected_sha256=video_sha)
    with _locked(job):
        data, meta = read(job), _metadata(job)
        binding = meta.get('bindings', {}).get('video')
        now = video.stat()
        if (now.st_size, now.st_mtime_ns, now.st_ctime_ns, now.st_ino) != (
                video_stat.st_size, video_stat.st_mtime_ns, video_stat.st_ctime_ns, video_stat.st_ino):
            raise ContractError('成品在登记前已改变，请重新选择。')
        if new_entry is not None:
            actual = (binding['id'], binding['entry']['revision']) if binding else ('', '')
            if actual != new_video_binding:
                raise ContractError('已有成品登记在准备期间变化，请重新选择。')
            video_id, video_row = new_entry
            if binding and binding['id'] != video_id and binding['id'] in data['entries']:
                data['entries'][binding['id']]['active'] = False
            binding = {'id': video_id, 'entry': video_row, 'files': {}}
            data['entries'][video_id] = video_row
            meta.setdefault('bindings', {})['video'] = binding
        else:
            if not matching_video(binding):
                raise ContractError('登记前成品视频或上游修订已变化，请重新交接。')
            current = inspect(job, verify=False, check=check, artifact_ids=(binding['id'],))
            if not any(row['id'] == binding['id'] and row['state'] == 'unchecked'
                       and row['revision'] == binding['entry']['revision'] for row in current):
                raise ContractError('登记前成品视频已失效，请重新交接。')
        if check and check():
            raise InterruptedError('已取消发布资料登记。')
        entry['dependencies'] = [{'id': binding['id'], 'revision': binding['entry']['revision']}]
        entry['dependencies'].extend({'id': k, 'revision': row['revision']} for k, row in assets)
        entry['dependencies'].extend({'id': k, 'revision': row['revision']} for k, row in sources)
        for row in data['entries'].values():
            if row['producer'] == 'publication': row['active'] = False
        data['entries'].update(assets)
        data['entries'].update(sources)
        data['entries'][key] = entry
        meta['publication'] = {'id': key, 'entry': entry, 'platforms': {}, 'final_publish': 'human_only',
                               'files': dict(assets + sources)}
        if len(data['entries']) > MAX_ENTRIES:
            raise ContractError('产物条目过多，请另建任务。')
        atomic_json(Path(job) / 'task.json', meta)
        _write(job, data)
    return {'video': {'id': binding['id'], **binding['entry'], 'path': str(video), 'state': 'verified'},
            'bundle': {'id': key, **entry, 'path': str(bundle / 'manifest.json'), 'state': 'verified'}}


def publication_state(bundle: _PathLike, platform: str, state: str) -> None:
    """Mirror upload assistance only. A website's final publish remains human controlled."""
    manifest = _json(Path(bundle) / 'manifest.json')
    if not manifest.get('source_job'): return
    job = Path(manifest['source_job'])
    if not (job / 'task.json').is_file(): return
    with _locked(job):
        meta = _metadata(job)
        item = meta.get('publication', {})
        if not item or resolve(job, item['entry']) != (Path(bundle) / 'manifest.json').resolve(): return
        states = item.setdefault('platforms', {})
        if not (states.get(platform) == 'waiting_review' and state in ('cancelled', 'login_window_closed')):
            states[platform] = state
        atomic_json(job / 'task.json', meta)


def protected_references(jobs: Iterable[_PathLike], *,
                         check: Callable[[], Any] | None = None) -> list[tuple[Path, Path, str]]:
    """Keep known references and protect the directory of an unreadable job."""
    result = []
    for job in jobs:
        if check is not None and check():
            raise InterruptedError('Storage scan cancelled')
        job = Path(os.path.abspath(job))
        try:
            job = job.resolve()
            _protected_for_job(job, result)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            _LOG.warning('Could not read task references during cleanup', exc_info=True)
            result.append((job, job, 'unreadable_task'))
    return result


def _protected_for_job(job: Path, result: list[tuple[Path, Path, str]]) -> None:
    resolved, verified = {}, set()
    context = {'_job_root': job, '_verified_dirs': verified}
    data = read(job, _resolved_cache=resolved, **context)
    meta = _metadata(job, _resolved_cache=resolved, **context)
    entries = dict(data['entries'])
    for binding in meta.get('bindings', {}).values():
        entries[binding['id']] = binding['entry']
        entries.update(binding.get('files', {}))
    publication = meta.get('publication')
    if publication:
        entries[publication['id']] = publication['entry']
        entries.update(publication.get('files', {}))
    for session in meta.get('calibration_sessions', {}).values():
        entries[session['id']] = session['entry']
        entries.update(session.get('files', {}))
    pending = [k for k, e in entries.items() if e.get('active', True) and e.get('retention') != 'cache']
    visited = set()
    while pending:
        key = pending.pop()
        if key in visited or key not in entries: continue
        visited.add(key); entry = entries[key]
        result.append((resolved[key], job, entry.get('role', 'reference')))
        pending.extend(dep['id'] for dep in entry.get('dependencies', []))
    request = _json(job / 'request.json')
    profile = request.get('reference_calibration')
    if profile:
        path = _safe(app_path(profile, resolve_links=False), _verified_dirs=verified); result.append((path, job, 'calibration_profile'))
        if path.is_file():
            from vwa.tuning.tuning_expression_helpers import read_profile
            value = read_profile(path, require_audio=False)
            for track in value['tracks'].values():
                for value in [track['baseline'], *(p['audio'] for p in track['probes'])]:
                    p = Path(value); p = p if p.is_absolute() else path.parent / p
                    result.append((_safe(p, _verified_dirs=verified), job, 'calibration_audio'))
    retained = request.get('retained_expression', {}).get('tracks', {})
    for item in retained.values():
        result.append((resolve(job, {'location': {'kind': 'task', 'path': item['file']}}, **context), job, 'retained_expression'))
    expression = _json(job / 'expression-result.json')
    for item in expression.get('tracks', {}).values():
        result.append((_safe(app_path(item['project'], resolve_links=False), _verified_dirs=verified), job, 'calibrated_project'))
    sessions = set(list(job.glob('calibration*/session.json'))[:128])
    sessions.update(resolved[key] for key, row in entries.items()
                    if row.get('role') == 'calibration_session' and row.get('active', True))
    for session in sessions:
        value = _json(session)
        for key in ('project', 'reference'):
            if value.get(key): result.append((_safe(app_path(value[key], resolve_links=False), _verified_dirs=verified), job, 'calibration_input'))
        folder = value.get('render_folder')
        if folder: result.append((_safe(app_path(folder, resolve_links=False), _verified_dirs=verified), job, 'calibration_renders'))
