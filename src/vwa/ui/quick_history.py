"""History library presentation and bounded per-song cleanup."""
from collections import Counter
from datetime import datetime
import logging
import os
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, Property, QTimer, Signal, Slot, QUrl

from vwa.app.common import job_directories
from vwa.app.i18n import tr
from vwa.app.process_control import job_lock
from vwa.app.vwa_io import checked_tree, rmtree_checked
from vwa.formats.conversion_registry import EXTENSION_TO_FORMAT, SPECS_BY_ID
from vwa.formats.project_io import TUNING_SUFFIXES
from vwa.state import task_contract, task_store
from vwa.state.project_state import PREPARATION_SCORE_SUFFIXES, read_project, resolve_paths
from vwa.state.ui_state import VIDEO_EXTS
from vwa.ui.quick_list_model import VwaListModel
from vwa.ui.quick_song_workspace import _paths, _song_files, file_action
from vwa.ui.quick_work import WorkerLane


_LOG = logging.getLogger(__name__)

GROUPS = (
    ('素材与分轨', ('source', 'preparation')),
    ('虚拟歌手工程与调音', ('tuning',)),
    ('修音、混音与交付', ('chorus', 'mixdown', 'delivery')),
    ('关联文件', ('external',)),
)
CACHE_PATHS = ('cache/analysis', 'cache/delivery-preview', 'temp')
AUDIO = {'.wav', '.flac', '.mp3', '.m4a', '.ogg', '.aac', '.opus', '.aif', '.aiff'}
PLAYABLE_MEDIA = AUDIO | VIDEO_EXTS | {'.mp4', '.mkv', '.mov', '.webm', '.avi', '.flv', '.ts'}
SCORES = PREPARATION_SCORE_SUFFIXES | {'.midi'}
VIDEO = VIDEO_EXTS
MEASURE_DELAY_MS = 250


def _overlaps(target, references):
    return any(path == target or path.is_relative_to(target) or target.is_relative_to(path)
               for path in references)


def _references(jobs, check=None):
    references = task_contract.protected_references(jobs, check=check)
    for job in jobs:
        if check is not None and check():
            raise InterruptedError()
        try:
            document = resolve_paths(job, read_project(job))
            references.extend((Path(path).resolve(), job, 'project') for path in _paths(document))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            _LOG.warning('Could not read song references during cleanup', exc_info=True)
            references.append((job, job, 'unreadable_task'))
    return references


def cache_paths(job, references):
    return [path for name in CACHE_PATHS if (path := job / name).is_dir()
            and not _overlaps(path, references)]


def _stage_names(job):
    try:
        project = read_project(job)
    except (OSError, ValueError):
        return []
    tests = (
        ('分轨', project['preparation'].get('stems')),
        ('调音', project['tuning'].get('active_project_path') or project['preparation'].get('projects')),
        ('修音', project['chorus'].get('last_export_paths')),
        ('混音', project['mixdown'].get('last_export_path')),
        ('交付', project['delivery'].get('last_mp4_path') or project['delivery'].get('last_pack_dir')),
    )
    return [tr(label) for label, present in tests if present]


def _job_key(job):
    """Normalize a task id the same way the old ``str(Path(job))`` keys did."""
    try:
        return str(Path(job))
    except (TypeError, ValueError):
        return str(job)


def _modified_stamp(row):
    try:
        return float(row.get('modified') or 0)
    except (TypeError, ValueError):
        return 0.0


def _task_signature(rows):
    """Order-independent cache key for the current task library."""
    return tuple(sorted((_job_key(row['jobId']), _modified_stamp(row)) for row in rows))


class _SizeResult(dict):
    """Measurement mapping that also carries per-job cache entries to the UI commit."""

    __slots__ = ('cache_entries',)

    def __init__(self, measurements, cache_entries):
        super().__init__(measurements)
        self.cache_entries = cache_entries


def _sizes(jobs, stop, *, cache=None, priority=(), modified=None, progress=None):
    """Measure task sizes, reusing unchanged per-job cache entries when given."""
    measurements, updated = _measure_sizes(jobs, stop, cache=cache, priority=priority,
                                            modified=modified, progress=progress)
    return _SizeResult(measurements, updated)


# Kept so the worker can still honor a harness that monkeypatches ``_sizes``
# with the legacy ``(jobs, stop)`` signature.
_ORIGINAL_SIZES = _sizes


def _measure_sizes(jobs, stop, *, cache=None, priority=(), modified=None, progress=None):
    """Worker body for size/stage measurement.

    ``cache`` maps a task key to ``{'modified', 'measurement', 'references'}``.
    Jobs whose modified stamp still matches are reused without touching disk;
    the rest are measured in ``priority`` order (selected/visible tasks first)
    and partial results are sent through ``progress`` for safe UI commits.
    Only plain Python values cross the thread boundary.
    """
    job_list = [Path(job) for job in jobs]
    keys = [str(job) for job in job_list]
    by_key = dict(zip(keys, job_list))
    stamps = modified or {key: None for key in keys}
    cache = cache or {}
    reuse, changed = {}, []
    for key in keys:
        entry = cache.get(key)
        if entry is not None and key in by_key and entry.get('modified') == stamps.get(key):
            reuse[key] = entry
        else:
            changed.append(key)
    refs = set()
    for entry in reuse.values():
        refs.update(entry.get('references') or ())
    measurements = {}
    for key in keys:
        if key in reuse:
            measurements[key] = dict(reuse[key].get('measurement') or {})
    if reuse and progress is not None:
        progress(dict(measurements))
    new_entries = {}
    if changed:
        changed_paths = [by_key[key] for key in changed]
        rows = _references(changed_paths, check=stop.is_set)
        refs.update(path for path, _, _ in rows)
        own_refs = {key: set() for key in changed}
        # ``_references`` owners are Paths; match them case-insensitively on Windows.
        lookup = {os.path.normcase(key): key for key in own_refs}
        for path, owner, _ in rows:
            owner_key = lookup.get(os.path.normcase(_job_key(owner)))
            if owner_key is not None:
                own_refs[owner_key].add(path)
        ordered = []
        seen = set()
        for key in (*priority, *changed):
            if key in own_refs and key not in seen:
                seen.add(key)
                ordered.append(key)
        for key in ordered:
            if stop.is_set():
                raise InterruptedError
            job = by_key[key]
            total = task_store.size(job, check=stop.is_set)
            cache_total = sum(task_store.size(path, check=stop.is_set) for path in cache_paths(job, refs))
            measurements[key] = {'bytes': total, 'cache': cache_total, 'sizeText': task_store.format_size(total),
                                 'stages': _stage_names(job)}
            new_entries[key] = {'modified': stamps.get(key), 'measurement': dict(measurements[key]),
                                'references': frozenset(own_refs[key])}
            if progress is not None:
                progress(dict(measurements))
    updated = {}
    for key in keys:
        entry = reuse.get(key) or new_entries.get(key)
        if entry is not None:
            updated[key] = entry
    return measurements, updated


def _group_rows(job, check=None):
    """Traverse one task's project and build display groups on a worker lane.

    ``check`` is the lane's cancellation predicate.  A cancelled traversal
    raises ``InterruptedError`` so superseded reads never commit; unreadable
    projects simply return an empty group list.  Only plain values are
    returned (no QObject, timers or models are touched off the UI thread).
    """
    def verify():
        if check is not None and check():
            raise InterruptedError

    verify()
    try:
        root = Path(job)
        doc = resolve_paths(root, read_project(root))
        verify()
        stage_groups = _song_files(root, doc)
    except InterruptedError:
        raise
    except (OSError, ValueError):
        return []
    verify()
    stage_files = {stage: [] for _, stages in GROUPS for stage in stages}
    root_resolved = root.resolve()
    for group in stage_groups:
        verify()
        for row in group['files']:
            verify()
            stage = group['stage']
            row_path = Path(row['path'])
            try:
                rel_parts = row_path.resolve().relative_to(root_resolved).parts
            except (OSError, ValueError):
                rel_parts = ()
            in_midi_internal = bool(rel_parts and rel_parts[0].casefold() == 'midi')
            if stage == 'preparation' and row_path.suffix.lower() in SCORES and not in_midi_internal:
                stage = 'tuning'
            stage_files[stage].append({**row, 'actions': _actions(row, stage)})
    return [{'title': tr(label), 'files': files}
            for label, stages in GROUPS
            if (files := [file for stage in stages for file in stage_files[stage]])]


def clear_projects(jobs, clean_only, stop):
    """Recheck registered roots, retained files and directory boundaries immediately before mutation."""
    known = set(job_directories(check=stop.is_set))
    if stop.is_set():
        raise InterruptedError()
    jobs = [task_store.known_job(job, known=known) for job in jobs]
    rows = _references(known, check=stop.is_set)
    references = {path for path, _, _ in rows}
    if not clean_only:
        # References to a task folder or its ancestors also protect that folder.
        targets = set(jobs)
        ancestors = {}
        for job in jobs:
            for parent in job.parents:
                ancestors.setdefault(parent, set()).add(job)
        for path, owner, _ in rows:
            if any(target != owner for target in ancestors.get(path, ())):
                raise ValueError('其他歌曲仍在使用这首歌的文件。')
            if any(target != owner and target in targets for target in (path, *path.parents)):
                raise ValueError('其他歌曲仍在使用这首歌的文件。')
    plans = {}
    for job in jobs:
        if clean_only:
            targets = cache_paths(job, references)
            plans[job] = [checked_tree(path, job) for path in targets]
        else:
            checked_tree(job, job.parent)
    for job in jobs:
        if stop.is_set():
            raise InterruptedError
        if clean_only:
            with job_lock(job):
                for target in plans[job]:
                    if target.is_dir():
                        checked_tree(target, job)
                        rmtree_checked(target)
        else:
            task_store.delete(job, known=known, references=())


def _actions(row, stage):
    ext = Path(row['path']).suffix.lower()
    actions = []
    if (fmt := EXTENSION_TO_FORMAT.get(ext)) is not None and SPECS_BY_ID[fmt].can_read:
        actions = [('project_convert', '格式互转')]
        if ext in TUNING_SUFFIXES:
            actions.insert(0, ('tuning', '前往校对与快速调教'))
        if ext in SCORES:
            actions.append(('chorus', '去人声修音'))
    elif ext in AUDIO:
        if stage == 'mixdown':
            actions = [('video_mixdown', '去交付')]
        elif stage != 'source':
            actions = [('audio_mixdown', '去混音')]
            if stage in ('preparation', 'external') and not any(
                    label in row['name'].casefold() for label in ('伴奏', 'instrumental', 'accompaniment')):
                actions.insert(0, ('chorus', '去人声修音'))
    elif ext in VIDEO:
        actions = [('video_mixdown', '去交付')]
    return [{'id': route, 'text': tr(label)} for route, label in actions]


def _same_title_locations(rows):
    """Distinguish matching display titles without changing job identity or order."""
    def title(row):
        return str(row.get('title') or '').strip().casefold()

    sources = {}
    for row in rows:
        if name := title(row):
            if job := row.get('jobId'):
                sources[job] = (name, Path(job).parent)
    titles = Counter(name for name, _ in sources.values())
    parents = Counter(sources.values())
    return {job: str(Path(job) if parents[name, parent] > 1 else parent)
            for job, (name, parent) in sources.items() if titles[name] > 1}


class QuickHistory(QObject):
    changed = Signal()
    rowsChanged = Signal()
    sizesChanged = Signal()

    def __init__(self, bridge):
        super().__init__(bridge)
        self.bridge = bridge
        self.sizes = {}
        self._size_revision = 0
        self._measured = ()
        self._measured_signature = None
        self._size_cache = {}
        self._measure_revision = 0
        self._measure_pending = False
        self._measure_due = False
        self._measure_force = False
        self._measure_running_signature = None
        self._closed = False
        self._groups = []
        self._group_job = ''
        self._group_detail = None
        self._group_shown_job = ''
        self._group_revision = 0
        self._pending_group = None
        self._sort_size = False
        self._indexed_tasks = None
        self._indexed_sizes = None
        self._display_rows = {}
        self._visible_rows = {}
        self._model = VwaListModel(lambda row: row['jobId'], self)
        self.changed.connect(self._sync_rows)
        bridge.taskListChanged.connect(self._sync_rows)
        self._group_lane = WorkerLane(self, 'vwa-history-groups')
        self._measure_lane = WorkerLane(self, 'vwa-history-sizes')
        self._measure_timer = QTimer(self)
        self._measure_timer.setSingleShot(True)
        self._measure_timer.setInterval(MEASURE_DELAY_MS)
        self._measure_timer.timeout.connect(self._on_measure_timeout)
        bridge.taskChanged.connect(lambda: self._refresh())
        bridge.songs.changed.connect(lambda: self._refresh(force=True))
        navigation_changed = getattr(bridge, 'navigationChanged', None)
        if navigation_changed is not None:
            navigation_changed.connect(self._on_navigation)
        self._refresh(force=True)

    @Property(QObject, constant=True)
    def model(self):
        return self._model

    @Property('QVariantMap', notify=rowsChanged)
    def selectedRow(self):
        return self._visible_rows.get(self.bridge.selectedTaskId, {})

    @Property('QVariantList', notify=rowsChanged)
    def rows(self):
        self._index_rows()
        rows = [self._display_rows[row['jobId']] for row in self.bridge._task_rows()]
        if self._sort_size:
            rows.sort(key=lambda row: row.get('bytes', -1), reverse=True)
        return rows

    def _index_rows(self):
        tasks = self.bridge.state.task_rows
        if tasks is self._indexed_tasks and self.sizes is self._indexed_sizes:
            return
        locations = _same_title_locations(tasks)
        self._display_rows = {row['jobId']: {**self._row(row), 'sameTitleLocation': locations.get(row['jobId'], '')}
                              for row in tasks}
        self._indexed_tasks, self._indexed_sizes = tasks, self.sizes

    def _sync_rows(self):
        rows = self.rows
        self._visible_rows = {row['jobId']: row for row in rows}
        self._model.sync_rows(rows, replace_dense_projection=True)
        self.rowsChanged.emit()

    @Property('QVariantList', notify=changed)
    def groups(self):
        return self._groups

    @Property('QVariantMap', notify=changed)
    def selectedSize(self):
        return self.sizes.get(self.bridge.selectedTaskId, {})

    @Property(int, notify=sizesChanged)
    def sizeRevision(self):
        return self._size_revision

    @Property(int, notify=changed)
    def fileCount(self):
        return sum(len(group['files']) for group in self._groups)

    def _row(self, row):
        modified = row.get('modified')
        stats = self.sizes.get(row['jobId'], {})
        return {**row, **stats, 'updatedText': datetime.fromtimestamp(modified).strftime('%Y-%m-%d %H:%M') if modified else ''}

    def _refresh(self, *, force=False):
        job = self.bridge.selectedTaskId
        detail = self.bridge.state.task_detail
        if force or job != self._group_job or detail is not self._group_detail:
            self._group_job, self._group_detail = job, detail
            self._open_groups(job)
        self._measure()

    def _open_groups(self, job):
        """Request a non-blocking refresh of one task's file groups.

        The project/file traversal runs on ``_group_lane``.  Every request bumps
        a monotonic revision; changing the job clears stale groups and notifies
        QML immediately.  Superseded reads are cancelled and only the latest
        request is queued behind an in-flight read.
        """
        job = str(job or '')
        shown = _job_key(job)
        self._group_revision += 1
        revision = self._group_revision
        if shown != self._group_shown_job:
            # Different task: old files are stale, clear and notify immediately
            # while the new traversal runs in the background.  A same-task
            # refresh (links/song edits) keeps the previous list visible until
            # the fresh result commits to avoid flicker.
            self._groups = []
            self._group_shown_job = shown
            self.changed.emit()
        self._pending_group = None
        if not job or self._closed:
            if self._group_lane.kind:
                self._group_lane.cancel()
            return
        self._pending_group = (revision, job, self._group_detail)
        self._pump_groups()

    def _pump_groups(self):
        pending = self._pending_group
        if pending is None or self._closed:
            return
        if self._group_lane.kind:
            # A readable traversal cannot be interrupted mid-call; ask it to
            # stop and start the queued latest request from its finish callback.
            self._group_lane.cancel()
            return
        if self._group_lane.is_closed:
            self._pending_group = None
            return
        revision, job, detail = pending
        self._pending_group = None

        def finish(value, error):
            self._finish_groups(revision, job, detail, value, error)

        if not self._group_lane.start('groups', lambda stop, _send: _group_rows(job, stop.is_set), finish):
            self._pending_group = (revision, job, detail)
            if not self._closed:
                self._group_lane.cancel()

    def _finish_groups(self, revision, job, detail, value, error):
        if self._closed:
            return
        if isinstance(error, InterruptedError):
            self._after_group_read()
            return
        current = _job_key(self.bridge.selectedTaskId or '')
        superseded = (revision != self._group_revision or _job_key(job) != current
                      or detail is not self._group_detail)
        if error is not None:
            value = []
        if superseded:
            self._after_group_read()
            return
        self._groups = value if isinstance(value, list) else []
        self._group_shown_job = _job_key(job)
        self.changed.emit()
        if self._pending_group is not None:
            self._pump_groups()
        else:
            self._measure()

    def _after_group_read(self):
        if self._pending_group is not None:
            self._pump_groups()
        elif self._measure_due or self._measure_pending:
            self._resume_pending_measure()

    def _on_navigation(self):
        if self._closed:
            return
        if getattr(self.bridge, 'route', 'results') != 'results':
            # Leaving the task page: stop the deferred timer and any scan that
            # has not produced a result yet so background disk work is cancelled.
            self._measure_timer.stop()
            self._measure_due = False
            self._measure_pending = False
            self._measure_force = False
            if self._measure_lane.kind:
                self._measure_revision += 1
                self._cancel_measure_lane()
            return
        self._measure()

    def _on_measure_timeout(self):
        if self._closed:
            return
        self._measure_due = True
        self._start_measure_if_ready()

    def _cancel_measure_lane(self):
        """Cancel the in-flight size scan; its finish is treated as stale."""
        if self._measure_lane.kind:
            self._measure_running_signature = None
            self._measure_lane.cancel()

    def _measure(self, *, force=False):
        """Schedule a deferred, cancellable size scan; never scans the click frame."""
        if self._closed:
            return
        if force:
            self._measure_force = True
            self._size_cache.clear()
            self._measured_signature = None
            if self._measure_lane.kind:
                # Supersede the in-flight scan; the latest request is queued below.
                self._measure_revision += 1
                self._measure_pending = True
                self._measure_due = False
                self._cancel_measure_lane()
        if getattr(self.bridge, 'route', 'results') != 'results':
            self._measure_timer.stop()
            self._measure_due = False
            self._measure_pending = False
            self._measure_force = False
            if self._measure_lane.kind:
                self._measure_revision += 1
                self._cancel_measure_lane()
            return
        rows = self.bridge.state.task_rows
        if not rows:
            self._measure_timer.stop()
            self._measure_due = False
            self._measure_pending = False
            self._measure_force = False
            if self._measure_lane.kind:
                self._measure_revision += 1
                self._cancel_measure_lane()
            if self.sizes or self._measured or self._measured_signature not in (None, ()):
                self.sizes = {}
                self._size_cache.clear()
                self._measured = ()
                self._measured_signature = ()
                self._size_revision += 1
                self.sizesChanged.emit()
                self.changed.emit()
            return
        signature = _task_signature(rows)
        if (not force and not self._measure_pending and not self._measure_lane.kind
                and self._measured_signature == signature):
            return
        if (not force and self._measure_lane.kind
                and self._measure_running_signature == signature):
            # An in-flight scan already covers exactly this row set; fold this
            # request into it instead of cancelling and restarting it.
            return
        if (self._measure_lane.kind and self._measure_running_signature not in (None, signature)):
            # Rows changed while a scan is running: cancel it and queue the latest.
            self._measure_revision += 1
            self._measure_due = False
            self._cancel_measure_lane()
        self._measure_pending = True
        if self._measure_due:
            self._start_measure_if_ready()
        elif not self._measure_timer.isActive():
            self._measure_timer.start()

    def _start_measure_if_ready(self):
        if self._closed or not self._measure_pending:
            return
        if getattr(self.bridge, 'route', 'results') != 'results':
            self._measure_timer.stop()
            self._measure_due = False
            self._measure_pending = False
            self._measure_force = False
            return
        if self._group_lane.kind or self._pending_group is not None:
            # Let the selected job's group read finish; its completion calls _measure().
            return
        if self._measure_lane.kind:
            self._cancel_measure_lane()
            return
        self._start_measure()

    def _start_measure(self):
        if self._closed:
            return
        rows = self.bridge.state.task_rows
        if not rows:
            self._measure_pending = False
            self._measure_due = False
            return
        jobs = tuple(_job_key(row['jobId']) for row in rows)
        job_set = set(jobs)
        signature = _task_signature(rows)
        force = self._measure_force
        if not force and signature == self._measured_signature:
            self._measure_pending = False
            self._measure_due = False
            self._measure_force = False
            return
        try:
            visible = self.rows
        except (AttributeError, KeyError, TypeError):
            visible = rows
        selected = _job_key(self.bridge.selectedTaskId) if self.bridge.selectedTaskId else ''
        priority, seen = [], set()
        for job in (selected, *(row['jobId'] for row in visible)):
            key = _job_key(job)
            if key in seen or key not in job_set:
                continue
            seen.add(key)
            priority.append(key)
        modified = {_job_key(row['jobId']): _modified_stamp(row) for row in rows}
        cache = {} if force else dict(self._size_cache)
        self._measure_revision += 1
        revision = self._measure_revision
        self._measure_pending = False
        self._measure_due = False
        self._measure_force = False
        self._measure_running_signature = signature
        self._measure_timer.stop()

        def work(stop, send):
            if _sizes is _ORIGINAL_SIZES:
                result = _sizes(jobs, stop, cache=cache, priority=tuple(priority),
                                modified=modified, progress=send)
            else:
                try:
                    result = _sizes(jobs, stop, cache=cache, priority=tuple(priority),
                                    modified=modified, progress=send)
                except TypeError:
                    # A harness replaced the worker body with the legacy (jobs, stop) contract.
                    result = _sizes(jobs, stop)
            if isinstance(result, tuple) and len(result) == 2:
                return result
            if isinstance(result, _SizeResult):
                return result
            return result, {}

        def progress(value):
            if self._closed or revision != self._measure_revision:
                return
            if not isinstance(value, dict) or not value:
                return
            current = {_job_key(row['jobId']) for row in self.bridge.state.task_rows}
            incoming = {key: row for key, row in value.items() if key in current}
            if not incoming:
                return
            merged = {key: row for key, row in self.sizes.items() if key in current}
            merged.update(incoming)
            self.sizes = merged
            self._size_revision += 1
            self.sizesChanged.emit()
            self.changed.emit()

        def finish(value, error):
            self._finish_measure(revision, jobs, signature, value, error)

        if not self._measure_lane.start('measure', work, finish, progress):
            self._measure_running_signature = None
            if self._closed or self._measure_lane.is_closed:
                self._measure_pending = False
                return
            self._measure_pending = True
            if not self._measure_timer.isActive():
                self._measure_due = False
                self._measure_timer.start()

    def _finish_measure(self, revision, jobs, signature, value, error):
        if self._closed:
            return
        self._measure_running_signature = None
        if revision != self._measure_revision:
            self._resume_pending_measure()
            return
        if isinstance(error, InterruptedError):
            self._resume_pending_measure()
            return
        if error is not None:
            self._measure_pending = False
            self._measure_due = False
            self._measure_force = False
            self.changed.emit()
            return
        current_rows = self.bridge.state.task_rows
        if _task_signature(current_rows) != signature:
            self._measured_signature = None
            self._measure_pending = True
            self._measure_due = False
            self._measure_force = False
            self._resume_pending_measure()
            return
        if isinstance(value, tuple) and len(value) == 2:
            measurements, updated_cache = value
        else:
            measurements, updated_cache = value, getattr(value, 'cache_entries', {})
        self.sizes = dict(measurements) if isinstance(measurements, dict) else {}
        self._size_cache = updated_cache if isinstance(updated_cache, dict) else {}
        self._measured = jobs
        self._measured_signature = signature
        self._measure_pending = False
        self._measure_due = False
        self._measure_force = False
        self._size_revision += 1
        self.sizesChanged.emit()
        self.changed.emit()
        if self._measure_pending:
            self._resume_pending_measure()

    def _resume_pending_measure(self):
        if self._closed or not self._measure_pending:
            return
        if getattr(self.bridge, 'route', 'results') != 'results':
            self._measure_pending = False
            self._measure_due = False
            self._measure_force = False
            return
        if self._measure_due:
            self._start_measure_if_ready()
        elif not self._measure_timer.isActive():
            self._measure_timer.start()

    @Slot(str)
    def sort(self, rule):
        self._sort_size = rule == 'size'
        self.bridge.setTaskSort('recent' if self._sort_size else rule)
        self.changed.emit()

    @Slot()
    def refresh(self):
        self.bridge.refreshTasks()
        self._measure(force=True)

    @Slot('QVariantList', result='QVariantMap')
    def totals(self, jobs):
        ready = all(job in self.sizes for job in jobs)
        return {'ready': ready, 'bytes': sum(self.sizes.get(job, {}).get('bytes', 0) for job in jobs),
                'cache': sum(self.sizes.get(job, {}).get('cache', 0) for job in jobs)}

    @Slot(str, result=bool)
    def use(self, job):
        workspace = self.bridge.songs
        if not any(row['jobId'] == job for row in self.bridge.state.task_rows) or not workspace._can_switch():
            return False
        try:
            workspace._set_job(job, persist=True)
        except (OSError, ValueError):
            self.bridge.pushToast('这首歌的工程无法打开，请检查目录。', 'warning')
            return False
        return True

    def _file(self, path):
        return next((row for group in self._groups for row in group['files'] if row['path'] == path), None)

    @Slot(str, str)
    def fileAction(self, action, path):
        row = self._file(path)
        job = self.bridge.selectedTaskId
        if row is None:
            return
        if action in ('open', 'reveal'):
            file_action(action, row['path'])
        elif action == 'play':
            media = Path(row['path'])
            if media.suffix.casefold() in PLAYABLE_MEDIA and media.is_file():
                file_action('open', row['path'])
            else:
                self.bridge.pushToast(tr('找不到这份音频或视频，请检查文件位置。'), 'warning')
        elif action == 'unlink' and row.get('removable'):
            self._edit_links(job, remove=path)
        elif any(action == item['id'] for item in row['actions']) and self.use(job):
            bridge = self.bridge
            if action == 'tuning':
                bridge.navigate(action, tuning_source=path)
                return
            from vwa.app.vwa_paths import strip_extended_prefix
            bridge.navigate(action, skip_song_apply=True)
            url = QUrl.fromLocalFile(strip_extended_prefix(path))
            if action == 'project_convert':
                bridge.converter.loadSource(url)
            elif action == 'chorus':
                suffix = Path(path).suffix.casefold()
                if suffix in SCORES:
                    bridge.chorus.importScore(url)
                else:
                    stem = Path(path).stem.casefold()
                    role = 'backing' if ('instrumental' in stem or '伴奏' in stem) else 'vocal'
                    bridge.chorus.importAudio(role, [url])
            elif action == 'audio_mixdown':
                mix = bridge.mixdown
                first = next((r['id'] for r in mix.tracks if r['id'] != 'instrumental'), '')
                if first:
                    backing = 'instrumental' in Path(path).stem.casefold() or '伴奏' in Path(path).stem
                    mix.chooseSource('instrumental' if backing else first, url)
            elif action == 'video_mixdown':
                if Path(path).suffix.lower() not in VIDEO:
                    bridge.delivery.pick('mix_audio_path', url)
                elif Path(path).resolve() != Path(bridge.delivery.view.get('last_mp4_path') or '.').resolve():
                    bridge.delivery.pick('video_path', url)

    @Slot(QUrl, str)
    def link(self, url, job):
        if url.isLocalFile() and job == self.bridge.selectedTaskId and url.toLocalFile():
            self._edit_links(job, add=Path(url.toLocalFile()).resolve())

    def _edit_links(self, job, *, add=None, remove=None):
        if not job or not any(row['jobId'] == job for row in self.bridge.state.task_rows):
            return
        try:
            job = task_store.known_job(job)
            if add and not add.is_file():
                raise ValueError
            self.bridge.songs._edit_links(lambda rows: [remove] if remove else
                                           [str(add)] if str(add) not in {row.get('path') for row in rows} else [],
                                           remove=bool(remove), job=job)
            # Non-blocking: traverses the updated project on _group_lane.
            self._open_groups(str(job))
            self.changed.emit()
        except (OSError, ValueError):
            self.bridge.pushToast('请选择可以打开的本地文件。', 'warning')

    @Slot(str, str, result=bool)
    def rename(self, job, name):
        bridge = self.bridge
        if not job or job != bridge.selectedTaskId or not name.strip():
            return False
        if bridge.workBusy or bridge.taskMutationBusy:
            bridge.pushToast(tr('当前有后台处理正在进行，请稍后再重命名。'), 'warning')
            return False

        def finish(_value, error):
            if error is None:
                bridge.songs.refreshFiles()
                bridge.songs.refreshRecent()
                self.refresh()
                bridge.pushToast(tr('已保存歌名。'), 'success')
            else:
                bridge.pushToast(tr('无法更改歌名，请确认工程未在处理且目录可写。'), 'warning')

        return bool(bridge._start_task_mutation('task-edit', job, tr('正在保存歌名…'),
                                                lambda _stop, _send: task_store.rename(job, name), finish))

    @Slot(result=str)
    def log(self):
        job = self.bridge.selectedTaskId
        if not job or not any(row['jobId'] == job for row in self.bridge.state.task_rows):
            return ''
        from vwa.preparation.preparation_commands import read_log_tail
        from vwa.ui.quick_results import task_log
        try:
            return read_log_tail(task_log(job))
        except (OSError, ValueError):
            return tr('这首歌没有可读取的处理日志。')

    @Slot('QVariantList', bool, result='QVariantMap')
    def preflightClear(self, jobs, clean_only):
        bridge = self.bridge
        jobs = tuple(dict.fromkeys(str(j) for j in (jobs or ()) if j))
        if not jobs:
            return {'ok': False, 'error': tr('未选择需要清理的工程。'), 'blocked': [], 'clearable': []}
        if bridge.workBusy or bridge.taskMutationBusy:
            return {'ok': False, 'error': tr('当前有其他处理正在进行，请等待完成后再清理。'), 'blocked': [], 'clearable': []}
        rows_by_id = {row['jobId']: row for row in bridge.state.task_rows}
        cross_refs = {}
        if not clean_only and self._size_cache:
            target_paths = []
            for j in jobs:
                try:
                    target_paths.append((j, Path(j).resolve()))
                except OSError:
                    continue
            for owner_key, entry in self._size_cache.items():
                try:
                    owner_path = Path(owner_key).resolve()
                except OSError:
                    continue
                for path in (entry.get('references') or ()):
                    for raw_job, target_path in target_paths:
                        if owner_path == target_path:
                            continue
                        if (path == target_path
                                or path.is_relative_to(target_path)
                                or target_path.is_relative_to(path)):
                            cross_refs.setdefault(raw_job, tr('其他歌曲仍在使用这首歌的文件'))
        blocked = []
        clearable = []
        for job in jobs:
            row = rows_by_id.get(job)
            if row is None:
                blocked.append({'jobId': job, 'title': Path(job).name, 'reasons': [tr('工程已不在列表中')]})
                continue
            reasons = []
            if not clean_only:
                for item in bridge._task_blockers(job, canonical=True):
                    label = str(item.get('label') or tr('正在使用中'))
                    if label not in reasons:
                        reasons.append(label)
                if job in cross_refs and cross_refs[job] not in reasons:
                    reasons.append(cross_refs[job])
            if reasons:
                blocked.append({'jobId': job, 'title': row.get('title') or Path(job).name, 'reasons': reasons})
            else:
                clearable.append(job)
        if blocked:
            summary = '；'.join(f"{b['title']}（{'、'.join(b['reasons'])}）" for b in blocked[:3])
            return {
                'ok': False,
                'error': tr('以下工程正在处理或有未保存修改，暂不能删除：') + summary,
                'blocked': blocked,
                'clearable': clearable,
            }
        return {'ok': True, 'error': '', 'blocked': [], 'clearable': clearable}

    @Slot('QVariantList', bool, result=bool)
    def clear(self, jobs, clean_only):
        bridge = self.bridge
        check = self.preflightClear(jobs, clean_only)
        if not check['ok']:
            bridge.pushToast(check['error'], 'warning')
            return False
        jobs = tuple(check['clearable'])
        if not clean_only:
            bridge._release_idle_references(jobs)

        def finish(_value, error):
            current = bridge.songs.current.get('id', '')
            if not clean_only and current in jobs and not Path(current).is_dir():
                bridge.songs._set_job(None, persist=False)
            if error is None:
                bridge.pushToast(tr('已清除中间缓存。') if clean_only else tr('已删除选中的工程目录。'), 'success')
            elif not isinstance(error, InterruptedError):
                bridge.pushToast(tr('有目录未能清理，请确认文件未被使用、目录可写。'), 'warning')
            self.refresh()
            bridge.songs.refreshRecent()

        return bool(bridge._start_task_mutation('task-edit', jobs[0], tr('正在清理选中的工程…'),
                                                lambda stop, _send: clear_projects(jobs, clean_only, stop), finish))

    def close(self, timeout=2.5):
        self._closed = True
        self._measure_timer.stop()
        self._group_revision += 1
        self._measure_revision += 1
        self._pending_group = None
        self._measure_pending = False
        self._measure_due = False
        self._measure_force = False
        deadline = monotonic() + max(0.0, float(timeout))
        self._group_lane.close(timeout=max(0.0, deadline - monotonic()))
        self._measure_lane.close(timeout=max(0.0, deadline - monotonic()))
