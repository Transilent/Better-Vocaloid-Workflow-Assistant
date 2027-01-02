"""The portable per-song document and preparation status compatibility."""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
import hashlib
from pathlib import Path, PureWindowsPath
from threading import Lock, local as _thread_local
from time import monotonic
import logging
from typing import Any, TypeAlias

from vwa.app.vwa_io import (
    FutureSchemaError,
    atomic_json,
    exclusive_sidecar,
    preserve_corrupt_file,
    read_json_with_recovery,
)
from vwa.app.vwa_paths import app_path, native_path
from vwa.state import legacy_reader

_PathLike: TypeAlias = str | Path
_Stamp: TypeAlias = tuple[int, int, int, int]
_LOG = logging.getLogger(__name__)
_RECOVERY_LOCK = Lock()
_RECOVERED_JOBS: dict[str, str] = {}

PROJECT_FILE: str = 'project.vwa.json'
SCHEMA_VERSION: int = 4
STAGES: dict[str, dict[str, Any]] = {
    'source': {'kind': 'local', 'origin_ref': '', 'media_path': ''},
    'preparation': {'status': 'idle', 'mode': 'separate_and_transcribe',
                    'stems': {}, 'projects': [], 'last_error': None},
    'tuning': {'active_project_path': '', 'reference_vocal_path': '', 'mode': 'reference',
               'style_id': '', 'params': {'strength': .7, 'dynamics': .6, 'tension': .3, 'breathiness': .2},
               'segments': [], 'manual_overrides': {}},
    'chorus': {'tracks': [], 'midi_ref_path': '', 'review_items': [], 'last_export_paths': []},
    'mixdown': {'tracks': [], 'master': {'target_lufs': -14.0}, 'last_export_path': '',
                'timeline': None, 'output_sha256': ''},
    'delivery': {'mix_audio_path': '', 'video_path': '', 'offset_ms': 0, 'cover_path': '',
                 'delivery_task': 'render', 'pv_template': 'classic', 'pv_lyric_style': 'karaoke',
                 'pv_audio_visual': 'waveform', 'pv_range_mode': 'full', 'pv_range_start_frame': 0,
                 'pv_range_end_frame': None, 'pv_translation_path': '', 'pv_director_enabled': False,
                 'pv_flash_enabled': False, 'pv_jizura_restore_mode': 'auto',
                 'handoff_include_ae': True, 'handoff_include_otio': True,
                 'handoff_alpha_preset': 'none', 'handoff_alpha_fps': 30, 'handoff_include_jianying': False,
                 'handoff_include_stems': False, 'handoff_include_cover': True, 'last_handoff_path': '',
                 'pv_mode': 'remux', 'pv_aspect': '16:9', 'pv_lyrics_path': '', 'pv_auto_lyrics_path': '',
                 'pv_clip_enabled': False, 'pv_clip_mode': 'alternate', 'pv_clip_sustain': 'exact',
                 'pv_clip_flip_on_note': True, 'handoff_include_clip_timeline': False,
                 'pv_clip_source_1': '', 'pv_clip_source_2': '', 'pv_clip_source_3': '', 'pv_clip_source_4': '',
                 'pv_pianoroll_enabled': False, 'pv_pianoroll_layout': 'scroll', 'pv_pianoroll_show_f0': True,
                 'pv_pianoroll_score_path': '', 'pv_midivisualizer_path': '', 'handoff_include_pianoroll_overlay': False,
                 'pv_sprite_enabled': False, 'pv_sprite_preset': 'hajimi_bounce',
                 'pv_sprite_closed_path': '', 'pv_sprite_open_path': '',
                 'pv_sprite_high_path': '', 'pv_sprite_blink_path': '',
                 'pv_sprite_flip_on_note': True, 'pv_sprite_bounce_enabled': True,
                 'handoff_include_sprite_overlay': False,
                 'pv_still_image': '', 'pv_still_subtitles': True, 'pv_still_zoom': False,
                 'pv_still_spectrum': True, 'pv_jizura_use_cover': False,
                 'platform': 'bilibili', 'title': '', 'description': '', 'tags': [],
                 'reference_bv': '', 'reference_info': {},
                 'ai_declaration': True, 'last_mp4_path': '', 'last_pack_dir': '', 'export_provenance': None},
}
_PATH_FIELDS = {'path', 'file', 'source_audio', 'input_file', 'audio', 'source_path', 'output',
                'project', 'retained_project', 'reference_calibration', 'last_pack_dir',
                'pv_clip_source_1', 'pv_clip_source_2', 'pv_clip_source_3', 'pv_clip_source_4',
                'pv_pianoroll_score_path', 'pv_midivisualizer_path',
                'pv_sprite_closed_path', 'pv_sprite_open_path', 'pv_sprite_high_path', 'pv_sprite_blink_path',
                'pv_still_image', 'last_export_paths', 'projects', 'stems', 'imported_stems'}
from vwa.formats.conversion_registry import PROJECT_PRIMARY_SUFFIXES as PREPARATION_SCORE_SUFFIXES


def _is_midi_internal(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    norm = value.replace('\\', '/').lstrip('./')
    if norm.lower().startswith('midi/'):
        return True
    parts = [p.lower() for p in Path(norm).parts]
    return len(parts) >= 2 and parts[-2] == 'midi' or (len(parts) >= 3 and parts[-3] == 'midi')


def _clean_preparation_projects(projects: list[Any]) -> list[Any]:
    if not isinstance(projects, list) or not projects:
        return list(projects) if isinstance(projects, list) else []
    non_midi = [p for p in projects if not _is_midi_internal(p)]
    return non_midi if non_midi else list(projects)


class SongWriteGuard:
    """Match watcher notifications to completed writes of the exact file."""

    def __init__(self, ttl: float = 3) -> None:
        self._ttl = ttl
        self._lock = Lock()
        self._active: dict[Path, int] = {}
        self._recent: dict[Path, tuple[float, _Stamp]] = {}

    @staticmethod
    def stamp(path: _PathLike) -> _Stamp | None:
        try:
            info = Path(native_path(path)).stat()
        except OSError:
            return None
        return info.st_mtime_ns, info.st_size, info.st_ctime_ns, info.st_ino

    @contextmanager
    def writing(self, path: _PathLike) -> Iterator[None]:
        resolved = Path(path).resolve()
        before = self.stamp(resolved)
        with self._lock:
            self._active[resolved] = self._active.get(resolved, 0) + 1
        try:
            yield
            after = self.stamp(resolved)
            if after is not None and after != before:
                now = monotonic()
                with self._lock:
                    self._recent = {key: value for key, value in self._recent.items() if value[0] > now}
                    self._recent[resolved] = (now + self._ttl, after)
        finally:
            with self._lock:
                self._active[resolved] -= 1
                if not self._active[resolved]:
                    del self._active[resolved]

    def internal_change(self, path: _PathLike, stamp: _Stamp | None) -> bool | None:
        resolved = Path(path).resolve()
        with self._lock:
            if resolved in self._active:
                return None
            until, written = self._recent.get(resolved, (0.0, None))
            return until > monotonic() and written == stamp


song_writes = SongWriteGuard()


def _merge(base: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    return {**base, **{key: _merge(base[key], value)
                       if isinstance(value, dict) and isinstance(base.get(key), dict)
                       else deepcopy(value) for key, value in changes.items()}}


def resolve_path(job: _PathLike, value: str) -> Path:
    """Resolve stored song paths at their current location."""
    path = Path(value)
    if value == '@jobs' or value.startswith(('@/', '@jobs/')):
        return app_path(value)
    return path if path.is_absolute() or PureWindowsPath(value).is_absolute() else Path(job) / path


def song_directory(source: _PathLike, jobs: _PathLike, *, job: _PathLike | None = None) -> Path:
    if job:
        return Path(job).resolve()
    source_path = Path(source).resolve()
    for directory in source_path.parents:
        if (directory / PROJECT_FILE).is_file() or (directory / 'request.json').is_file():
            return directory
    digest = hashlib.sha256(str(source_path).casefold().encode()).hexdigest()[:12]
    return Path(jobs) / (source_path.stem[:60].strip(' .') + '-' + digest)


def existing_song_directory(
    source: _PathLike | None = None,
    *,
    job: _PathLike | None = None,
) -> Path | None:
    candidates: list[Path] = []
    if job:
        candidates.append(Path(job).resolve())
    if source:
        path = Path(source).resolve()
        if path.is_dir():
            candidates.append(path)
        candidates.extend(path.parents)
    return next((path for path in candidates if
                 (path / PROJECT_FILE).is_file() or (path / 'request.json').is_file()), None)


def _paths(
    value: Any,
    job: Path,
    *,
    absolute: bool = False,
    key: str = '',
    path_group: bool = False,
) -> Any:
    if isinstance(value, dict):
        return {name: _paths(item, job, absolute=absolute, key=name, path_group=key in ('stems', 'imported_stems'))
                for name, item in value.items()}
    if isinstance(value, list):
        return [_paths(item, job, absolute=absolute, key=key) for item in value]
    if not isinstance(value, str) or not value or not (path_group or key in _PATH_FIELDS or key.endswith('_path')):
        return value
    path = resolve_path(job, value)
    if absolute:
        return str(path)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(job).as_posix()
        except ValueError:
            pass
    return value


def resolve_paths(job: _PathLike, document: Mapping[str, Any]) -> dict[str, Any]:
    result = _paths(dict(document), Path(job).resolve(), absolute=True)
    return result if isinstance(result, dict) else {}


def _preparation(legacy: Mapping[str, Any], mode: str) -> dict[str, Any]:
    status = legacy.get('state', 'idle')
    return {'status': {'failed': 'error', 'cancelled': 'idle', 'partial': 'idle',
                       'ready': 'idle'}.get(status, status),
            'mode': mode, 'last_error': legacy.get('error'), 'processor': legacy}


def _upgrade(job: Path, records: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    request, status = records['request'], records['status']
    task, info, artifacts = records['task'], records['source-info'], records['artifacts']
    kind = 'stems' if request.get('imported_stems') else request.get('source_kind', 'local')
    entries = artifacts.get('entries')
    entries = entries if isinstance(entries, dict) else {}
    exported_projects = []
    fallback_projects = []
    for art in entries.values():
        if not isinstance(art, dict) or art.get('active', True) is False:
            continue
        loc = art.get('location')
        if not isinstance(loc, dict):
            continue
        rel = str(loc.get('path', '')).replace('\\', '/')
        if not rel or Path(rel).suffix.lower() not in PREPARATION_SCORE_SUFFIXES:
            continue
        if art.get('producer') == 'exports' or rel.startswith('exports/'):
            if rel not in exported_projects:
                exported_projects.append(rel)
        elif not rel.startswith('midi/'):
            if rel not in exported_projects:
                exported_projects.append(rel)
        elif rel not in fallback_projects:
            fallback_projects.append(rel)
    # Older completed jobs may have an exports directory and no artifact index.
    for path in sorted((job / 'exports').glob('*')):
        if (path.suffix.lower() in PREPARATION_SCORE_SUFFIXES and path.is_file()
                and path.resolve().is_relative_to(job)):
            relative = path.relative_to(job).as_posix()
            if relative not in exported_projects:
                exported_projects.append(relative)
    # Only fall back to midi/* intermediate drafts when no project_formats export is configured.
    if exported_projects:
        projects = exported_projects
    elif request.get('project_formats'):
        projects = []
    else:
        projects = fallback_projects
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


def _validate_project_doc(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    ver = data.get('schema_version')
    if type(ver) is int and ver > SCHEMA_VERSION:
        raise FutureSchemaError(f'future project schema_version={ver}')
    return ver == SCHEMA_VERSION


def _record_project_recovery(job: Path, source: str) -> None:
    key = str(Path(job).resolve()).casefold()
    with _RECOVERY_LOCK:
        _RECOVERED_JOBS[key] = source
    _LOG.warning('Project %s recovered from %s (已从备份恢复)', job, source)


def peek_project_recovery(job: _PathLike) -> str | None:
    key = str(Path(job).resolve()).casefold()
    with _RECOVERY_LOCK:
        return _RECOVERED_JOBS.get(key)


def consume_project_recovery(job: _PathLike) -> str | None:
    key = str(Path(job).resolve()).casefold()
    with _RECOVERY_LOCK:
        return _RECOVERED_JOBS.pop(key, None)


def read_project(job: _PathLike, *, allow_future_readonly: bool = False) -> dict[str, Any]:
    job_path = Path(job).resolve()
    path = job_path / PROJECT_FILE
    raw_data, source = read_json_with_recovery(path, backups=2, validator=_validate_project_doc)
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
    if source == 'future_schema':
        if not allow_future_readonly:
            raise ValueError('无法打开这首歌的工程文件。请检查文件是否完整，或使用更新版本打开。')
        future_version = data.get('schema_version')
        merged = _merge({'schema_version': SCHEMA_VERSION, 'linked_external_files': [], **deepcopy(STAGES)}, data)
        merged['schema_version'] = future_version
        merged['future_readonly'] = True
        resolved_doc: dict[str, Any] = _paths(merged, job_path)
        return resolved_doc
    if source in ('bak-1', 'bak-2'):
        _record_project_recovery(job_path, source)
    elif source == 'corrupt':
        records = legacy_reader.read_job(job_path)
        if any(records.values()):
            preserve_corrupt_file(path)
            data = _upgrade(job_path, records)
            _record_project_recovery(job_path, 'legacy')
        else:
            raise ValueError('无法打开这首歌的工程文件。请检查文件是否完整，或使用更新版本打开。')
    elif source == 'missing':
        data = _upgrade(job_path, legacy_reader.read_job(job_path))
    merged_doc: dict[str, Any] = _paths(_merge({'schema_version': SCHEMA_VERSION, 'song_revision': 0,
                                                'linked_external_files': [], **deepcopy(STAGES)}, data), job_path)
    prep = merged_doc.get('preparation')
    if isinstance(prep, dict) and isinstance(prep.get('projects'), list):
        prep['projects'] = _clean_preparation_projects(prep['projects'])
    return merged_doc


_JOB_STATE_LOCAL = _thread_local()


@contextmanager
def job_state_lock(job: _PathLike, *, timeout: float | None = 20.0) -> Iterator[None]:
    """Single canonical re-entrant file lock for one task directory (unifies project.vwa.json and artifacts.json)."""
    job_path = Path(job).resolve()
    job_path.mkdir(parents=True, exist_ok=True)
    key = str(job_path).casefold()
    held: dict[str, int] | None = getattr(_JOB_STATE_LOCAL, 'held', None)
    if held is None:
        held = {}
        _JOB_STATE_LOCAL.held = held
    depth = held.get(key, 0)
    if depth > 0:
        held[key] = depth + 1
        try:
            yield
        finally:
            held[key] = depth
        return
    with exclusive_sidecar(job_path / (PROJECT_FILE + '.lock'), create=True, blocking=True, timeout=timeout):
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)


def update_project(
    job: _PathLike,
    changes: Mapping[str, Any],
    *,
    replace: Sequence[str | Sequence[str]] = (),
    replace_document: bool = False,
) -> dict[str, Any]:
    job_path = Path(job).resolve()
    job_path.mkdir(parents=True, exist_ok=True)
    with job_state_lock(job_path):
        current = read_project(job_path, allow_future_readonly=False)
        data: dict[str, Any] = deepcopy(dict(changes)) if replace_document else _merge(current, changes)
        for key in replace:
            parts: Sequence[str] = (key,) if isinstance(key, str) else key
            target: Any = data
            incoming: Any = changes
            for part in parts[:-1]:
                target, incoming = target[part], incoming[part]
            target[parts[-1]] = deepcopy(incoming[parts[-1]])
        now = datetime.now().astimezone().isoformat(timespec='seconds')
        data.update(schema_version=SCHEMA_VERSION, created_at=data.get('created_at') or now, updated_at=now)
        data = _paths(data, job_path)
        with song_writes.writing(job_path / PROJECT_FILE):
            atomic_json(job_path / PROJECT_FILE, data, backups=2)
    return data


def read_preparation_status(job: _PathLike) -> dict[str, Any]:
    job_path = Path(job)
    current, _ = read_json_with_recovery(job_path / PROJECT_FILE, backups=2, validator=_validate_project_doc)
    if isinstance(current, dict) and current:
        return current.get('preparation', {}).get('processor') or {}
    return legacy_reader.read_object(job_path / 'status.json')


def save_preparation_status(job: _PathLike, status: Mapping[str, Any]) -> None:
    # Each processor snapshot replaces the last one, including cleared errors.
    job_path = Path(job).resolve()
    with job_state_lock(job_path):
        data = read_project(job_path, allow_future_readonly=False)
        current = data['preparation']
        current.update(_preparation(status, current['mode']))
        discovered = _upgrade(job_path, legacy_reader.read_job(job_path))
        current['stems'] = {**discovered['preparation']['stems'], **current['stems']}
        discovered_projects = discovered['preparation']['projects']
        has_exports = (
            any(not _is_midi_internal(p) for p in discovered_projects)
            or any(not _is_midi_internal(p) for p in current['projects'])
        )
        if has_exports:
            current['projects'] = [p for p in current['projects'] if not _is_midi_internal(p)]
        for path in discovered_projects:
            if has_exports and _is_midi_internal(path):
                continue
            if path not in current['projects']:
                current['projects'].append(path)
        data['source']['media_path'] = data['source']['media_path'] or discovered['source']['media_path']
        if data['title'] in (job_path.name, discovered.get('legacy', {}).get('request', {}).get('bv')):
            data['title'] = discovered['title']
        data['created_at'] = data['created_at'] or datetime.now().astimezone().isoformat(timespec='seconds')
        data['updated_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
        with song_writes.writing(job_path / PROJECT_FILE):
            atomic_json(job_path / PROJECT_FILE, _paths(data, job_path), backups=2)


def save_confirmed_phrases(job: _PathLike, phrases: Sequence[Any]) -> dict[str, Any]:
    """Persist explicit boundaries without replacing other song stages."""
    from dataclasses import asdict
    from vwa.analysis.phrase_segmenter import VocalPhrase
    rows = [asdict(p) if isinstance(p, VocalPhrase) else dict(p) for p in phrases]
    return update_project(job, {'confirmed_phrases': rows})


def load_confirmed_phrases(job: _PathLike) -> tuple[Any, ...]:
    from vwa.analysis.phrase_segmenter import VocalPhrase
    rows = read_project(job).get('confirmed_phrases', ())
    return tuple(VocalPhrase(**{**p, 'note_ids': tuple(p.get('note_ids', ()))}) for p in rows)
