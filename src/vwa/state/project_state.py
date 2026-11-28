"""The portable per-song document and preparation status compatibility."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from pathlib import Path, PureWindowsPath

from vwa.app.vwa_io import atomic_json, exclusive_sidecar
from vwa.app.vwa_paths import app_path
from vwa.state import legacy_reader

PROJECT_FILE = 'project.vwa.json'
SCHEMA_VERSION = 4
STAGES = {
    'source': {'kind': 'local', 'origin_ref': '', 'media_path': ''},
    'preparation': {'status': 'idle', 'mode': 'separate_and_transcribe',
                    'stems': {}, 'projects': [], 'last_error': None},
    'tuning': {'active_project_path': '', 'reference_vocal_path': '', 'mode': 'reference',
               'style_id': '', 'params': {'strength': .7, 'dynamics': .6, 'tension': .3, 'breathiness': .2},
               'segments': [], 'manual_overrides': {}},
    'chorus': {'tracks': [], 'midi_ref_path': '', 'review_items': [], 'last_export_paths': []},
    'mixdown': {'tracks': [], 'master': {'target_lufs': -14.0}, 'last_export_path': ''},
    'delivery': {'mix_audio_path': '', 'video_path': '', 'offset_ms': 0, 'cover_path': '',
                 'platform': 'bilibili', 'title': '', 'description': '', 'tags': [],
                 'ai_declaration': True, 'last_mp4_path': '', 'last_pack_dir': ''},
}
_PATH_FIELDS = {'path', 'file', 'source_audio', 'input_file', 'audio', 'source_path',
                'last_pack_dir', 'last_export_paths', 'projects', 'stems', 'imported_stems'}


def _merge(base, changes):
    return {**base, **{key: _merge(base[key], value)
                       if isinstance(value, dict) and isinstance(base.get(key), dict)
                       else deepcopy(value) for key, value in changes.items()}}


def resolve_path(job, value):
    """Resolve stored song paths at their current location."""
    path = Path(value)
    if value.startswith('@/'):
        return app_path(value)
    return path if path.is_absolute() or PureWindowsPath(value).is_absolute() else Path(job) / path


def _portable(value, job, key='', path_group=False):
    if isinstance(value, dict):
        return {name: _portable(item, job, name, key in ('stems', 'imported_stems'))
                for name, item in value.items()}
    if isinstance(value, list):
        return [_portable(item, job, key) for item in value]
    if not isinstance(value, str) or not value or not (path_group or key in _PATH_FIELDS or key.endswith('_path')):
        return value
    path = resolve_path(job, value)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(job).as_posix()
        except ValueError:
            pass
    return value


def _preparation(legacy, mode):
    status = legacy.get('state', 'idle')
    return {'status': {'failed': 'error', 'cancelled': 'idle', 'partial': 'idle',
                       'ready': 'idle'}.get(status, status),
            'mode': mode, 'last_error': legacy.get('error'), 'processor': legacy}


def _upgrade(job, records):
    request, status = records['request'], records['status']
    task, info, artifacts = records['task'], records['source-info'], records['artifacts']
    kind = 'stems' if request.get('imported_stems') else request.get('source_kind', 'local')
    entries = artifacts.get('entries')
    entries = entries if isinstance(entries, dict) else {}
    paths = [art.get('location', {}) for art in entries.values() if isinstance(art, dict)]
    projects = [row['path'] for row in paths if isinstance(row, dict)
                and str(row.get('path', '')).lower().endswith(('.svp', '.vpr', '.vsqx', '.ustx', '.acep'))]
    stems = dict(request.get('imported_stems') or {})
    for voice in ('vocals', 'lead', 'backing', 'instrumental'):
        stem = f'audio/{voice}.wav'
        if (job / stem).is_file():
            stems[voice] = stem
    created = request.get('created_at', '')
    return {
        'song_id': job.name,
        'title': task.get('name') or info.get('title') or request.get('source_title') or request.get('bv') or job.name,
        'created_at': created, 'updated_at': status.get('updated_at', created),
        'source': {'kind': kind, 'origin_ref': request.get('bv') or request.get('source_audio') or '',
                   'media_path': request.get('input_file') or ('video/source.mp4' if (job / 'video/source.mp4').is_file() else '')},
        'preparation': {**_preparation(status, 'separate_only' if request.get('prepare_only') == 'separation'
                                      else 'separate_and_transcribe'), 'stems': stems, 'projects': projects},
        'legacy': {key: value for key, value in records.items() if value and key not in ('status', 'artifacts')},
        **{name: status[name] for name in ('tuning', 'chorus', 'mixdown', 'delivery', 'linked_external_files')
           if name in status},
    }


def read_project(job):
    job = Path(job).resolve()
    path = job / PROJECT_FILE
    data = legacy_reader.read_object(path) if path.exists() else _upgrade(job, legacy_reader.read_job(job))
    if path.exists() and data.get('schema_version') != SCHEMA_VERSION:
        raise ValueError('无法打开这首歌的工程文件。请检查文件是否完整，或使用更新版本打开。')
    return _portable(_merge({'schema_version': SCHEMA_VERSION, 'linked_external_files': [], **deepcopy(STAGES)}, data), job)


def update_project(job, changes):
    job = Path(job).resolve()
    with exclusive_sidecar(job / (PROJECT_FILE + '.lock'), blocking=True):
        data = _merge(read_project(job), changes)
        now = datetime.now().astimezone().isoformat(timespec='seconds')
        data.update(schema_version=SCHEMA_VERSION, created_at=data.get('created_at') or now, updated_at=now)
        data = _portable(data, job)
        atomic_json(job / PROJECT_FILE, data)
    return data


def read_preparation_status(job):
    job = Path(job)
    current = legacy_reader.read_object(job / PROJECT_FILE)
    if current:
        return current.get('preparation', {}).get('processor') or {}
    return legacy_reader.read_object(job / 'status.json')


def save_preparation_status(job, status):
    # Each processor snapshot replaces the last one, including cleared errors.
    job = Path(job).resolve()
    with exclusive_sidecar(job / (PROJECT_FILE + '.lock'), blocking=True):
        data = read_project(job)
        current = data['preparation']
        current.update(_preparation(status, current['mode']))
        discovered = _upgrade(job, legacy_reader.read_job(job))
        current['stems'] = {**discovered['preparation']['stems'], **current['stems']}
        for path in discovered['preparation']['projects']:
            if path not in current['projects']:
                current['projects'].append(path)
        data['source']['media_path'] = data['source']['media_path'] or discovered['source']['media_path']
        if data['title'] in (job.name, discovered.get('legacy', {}).get('request', {}).get('bv')):
            data['title'] = discovered['title']
        data['created_at'] = data['created_at'] or datetime.now().astimezone().isoformat(timespec='seconds')
        data['updated_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
        atomic_json(job / PROJECT_FILE, _portable(data, job))
