"""History library presentation and bounded per-song cleanup."""
from collections import Counter
from datetime import datetime
import logging
from pathlib import Path

from PySide6.QtCore import QObject, Property, Signal, Slot, QUrl

from vwa.app.common import job_directories
from vwa.app.i18n import tr
from vwa.app.process_control import job_lock
from vwa.app.vwa_io import checked_tree, rmtree_checked
from vwa.formats.score_contract import SCORE_SUFFIXES
from vwa.formats.conversion_registry import EXTENSION_TO_FORMAT, SPECS_BY_ID
from vwa.formats.project_io import TUNING_SUFFIXES
from vwa.state import task_contract, task_store
from vwa.state.project_state import read_project, resolve_paths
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
AUDIO = {'.wav', '.flac', '.mp3', '.m4a', '.ogg', '.aac'}
SCORES = frozenset(SCORE_SUFFIXES)
VIDEO = VIDEO_EXTS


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


def _sizes(jobs, stop):
    jobs = [Path(job) for job in jobs]
    refs = {path for path, _, _ in _references(jobs, check=stop.is_set)}
    measurements = {}
    for job in jobs:
        if stop.is_set():
            raise InterruptedError
        total = task_store.size(job, check=stop.is_set)
        cache = sum(task_store.size(path, check=stop.is_set) for path in cache_paths(job, refs))
        measurements[str(job)] = {'bytes': total, 'cache': cache, 'sizeText': task_store.format_size(total),
                                  'stages': _stage_names(job)}
    return measurements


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
            actions.insert(0, ('tuning', '去虚拟歌手调音'))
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
        self._groups = []
        self._group_job = ''
        self._group_detail = None
        self._sort_size = False
        self._indexed_tasks = None
        self._indexed_sizes = None
        self._display_rows = {}
        self._visible_rows = {}
        self._model = VwaListModel(lambda row: row['jobId'], self)
        self.changed.connect(self._sync_rows)
        bridge.taskListChanged.connect(self._sync_rows)
        self._measure_lane = WorkerLane(self, 'vwa-history-sizes')
        bridge.taskChanged.connect(lambda: self._refresh())
        bridge.songs.changed.connect(lambda: self._refresh(force=True))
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
            if job:
                self._open_groups(job)
            else:
                self._groups = []
            self.changed.emit()
        self._measure()

    def _open_groups(self, job):
        self._groups = []
        try:
            root = Path(job)
            doc = resolve_paths(root, read_project(root))
            stage_groups = _song_files(root, doc)
        except (OSError, ValueError):
            return
        stage_files = {stage: [] for _, stages in GROUPS for stage in stages}
        for group in stage_groups:
            for row in group['files']:
                stage = group['stage']
                if stage == 'preparation' and Path(row['path']).suffix.lower() in SCORES:
                    stage = 'tuning'
                stage_files[stage].append({**row, 'actions': _actions(row, stage)})
        self._groups = [{'title': tr(label), 'files': files}
                        for label, stages in GROUPS
                        if (files := [file for stage in stages for file in stage_files[stage]])]

    def _measure(self, *, force=False):
        all_rows = self.bridge.state.task_rows
        jobs = tuple(row['jobId'] for row in all_rows)
        if force:
            self._measured = ()
        if self._measure_lane.kind or jobs == self._measured:
            return
        def finish(value, error):
            if error is None:
                self.sizes = value
                self._measured = jobs
                self._size_revision += 1
                self.sizesChanged.emit()
            self.changed.emit()
            current_jobs = tuple(row['jobId'] for row in self.bridge.state.task_rows)
            if jobs != current_jobs:
                self._measure()
        self._measure_lane.start('measure', lambda stop, _send: _sizes(jobs, stop), finish)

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
            if media.suffix.casefold() in ('.wav', '.mp4') and media.is_file():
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
            if add and (not add.is_file() or add.is_relative_to(job)):
                raise ValueError
            self.bridge.songs._edit_links(lambda rows: [remove] if remove else
                                           [str(add)] if str(add) not in {row.get('path') for row in rows} else [],
                                           remove=bool(remove), job=job)
            self._open_groups(str(job))
            self.changed.emit()
        except (OSError, ValueError):
            self.bridge.pushToast('请选择工程目录以外可以打开的文件。', 'warning')

    @Slot(str, str, result=bool)
    def rename(self, job, name):
        bridge = self.bridge
        if not job or job != bridge.selectedTaskId or not name.strip() or bridge.workBusy:
            return False

        def finish(_value, error):
            if error is None:
                bridge.songs.refreshFiles()
                bridge.songs.refreshRecent()
                self.refresh()
            else:
                bridge.pushToast('无法更改歌名，请确认工程未在处理且目录可写。', 'warning')

        bridge._start_task_mutation('task-edit', job, tr('正在保存歌名…'),
                                    lambda _stop, _send: task_store.rename(job, name), finish)
        return True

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

    @Slot('QVariantList', bool, result=bool)
    def clear(self, jobs, clean_only):
        bridge = self.bridge
        jobs = tuple(dict.fromkeys(jobs))
        if not jobs or bridge.workBusy or bridge.chorusHasUnsavedChanges:
            return False
        allowed = {row['jobId'] for row in bridge.state.task_rows}
        if any(job not in allowed or (not clean_only and bridge._task_blockers(job, canonical=True)) for job in jobs):
            bridge.pushToast('有工程仍在使用这些文件，请停止相关操作后再清理。', 'warning')
            return False

        def finish(_value, error):
            current = bridge.songs.current.get('id', '')
            if not clean_only and current in jobs and not Path(current).is_dir():
                bridge.songs._set_job(None, persist=False)
            if error is None:
                bridge.pushToast('已清除中间缓存。' if clean_only else '已删除选中的工程目录。', 'success')
            elif not isinstance(error, InterruptedError):
                bridge.pushToast('有目录未能清理，请确认文件未被使用、目录可写。', 'warning')
            self.refresh()
            bridge.songs.refreshRecent()

        bridge._start_task_mutation('task-edit', jobs[0], tr('正在清理选中的工程…'),
                                    lambda stop, _send: clear_projects(jobs, clean_only, stop), finish)
        return True

    def close(self, timeout=2.5):
        self._measure_lane.close(timeout=timeout)
