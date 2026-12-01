"""Project selection and the docked file list shared by the Quick pages."""

import os
from pathlib import Path
import subprocess

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from vwa.app.common import ROOT, app_path, job_directories, remember_job
from vwa.app.i18n import tr
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.state import legacy_reader
from vwa.state.project_state import PREPARATION_SCORE_SUFFIXES, PROJECT_FILE, read_project, resolve_paths, update_project
from vwa.state.ui_state import load_ui_state, save_ui_state
from vwa.ui.quick_work import WorkerLane


STAGE_LABELS = (
    ('source', '原曲'), ('preparation', '准备'), ('tuning', '虚拟歌手调音'),
    ('chorus', '人声修音'), ('mixdown', '混音'), ('delivery', '交付'),
    ('external', '关联文件'),
)
PIPELINE_STAGES = ('preparation', 'tuning', 'chorus', 'mixdown', 'delivery')
INDEX_STAGES = {
    'download': 'source', 'metadata': 'source', 'audio': 'source',
    'separation': 'preparation', 'midi': 'preparation', 'exports': 'preparation',
    'subtitles': 'preparation', 'tuning': 'tuning', 'chorus': 'chorus',
    'mixdown': 'mixdown', 'video': 'delivery', 'video_source': 'delivery',
    'publication': 'delivery',
}
TRACKED_FILES = {'path', 'audio', 'source_audio', 'file', 'project', 'stems', 'projects', 'last_export_paths', 'last_pack_dir'}


def _paths(node, key='', inherited=False):
    path_value = inherited or key in TRACKED_FILES or key.endswith('_path')
    if isinstance(node, str) and path_value:
        if node:
            yield node
    elif isinstance(node, dict):
        for field, value in node.items():
            yield from _paths(value, field, key == 'stems')
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _paths(value, key, inherited)


def _song_files(job, project):
    grouped = {key: [] for key, _label in STAGE_LABELS}
    seen = set()

    def add(stage, value, removable=False):
        try:
            path = Path(value).resolve()
            if path in seen or not (path.is_file() or path.is_dir()):
                return
            size = path.stat().st_size if path.is_file() else None
        except (OSError, TypeError, ValueError):
            return
        seen.add(path)
        url = QUrl.fromLocalFile(str(path)).toString(QUrl.ComponentFormattingOption.FullyEncoded)
        from vwa.state.task_store import format_size
        suffix = path.suffix.casefold()
        glyph = ('waveform' if suffix in ('.wav', '.mp3', '.flac', '.m4a', '.ogg', '.aac')
                 else 'nav_video' if suffix in ('.mp4', '.mov', '.mkv', '.webm')
                 else 'nav_tuning' if suffix in ('.svp', '.ustx', '.vpr', '.vsqx', '.acep', '.vwachorus', '.mid', '.midi')
                 else 'folder' if size is None else 'file')
        if stage == 'preparation' and suffix in PREPARATION_SCORE_SUFFIXES:
            stage = 'tuning'
        grouped[stage].append({'path': str(path), 'name': path.name, 'url': url, 'removable': removable,
                               'glyph': glyph, 'sizeText': format_size(size) if size is not None else ''})

    for stage, _label in STAGE_LABELS[:-1]:
        for value in _paths(project.get(stage)):
            add(stage, value)
    for value in project.get('linked_external_files') or ():
        if isinstance(value, dict) and value.get('path'):
            add('external', value['path'], True)
    entries = legacy_reader.read_object(job / 'artifacts.json').get('entries', {})
    for entry in entries.values() if isinstance(entries, dict) else ():
        if not isinstance(entry, dict):
            continue
        location = entry.get('location') or {}
        if not isinstance(location, dict) or not location.get('path'):
            continue
        value = Path(location['path'])
        candidate = value if value.is_absolute() else job / value
        if not value.is_absolute() and not candidate.resolve().is_relative_to(job):
            continue
        add(INDEX_STAGES.get(entry.get('producer'), 'preparation'), candidate)
    return [{'stage': key, 'title': tr(label), 'files': grouped[key]}
            for key, label in STAGE_LABELS if grouped[key] or key in PIPELINE_STAGES]


def file_action(action, raw_path):
    path = Path(raw_path)
    if action == 'copy':
        QGuiApplication.clipboard().setText(str(path))
    elif action == 'reveal' and os.name == 'nt':
        try:
            subprocess.Popen(['explorer.exe', '/select,', str(path)])
        except OSError:
            QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(path.parent)))
    elif action in ('open', 'reveal'):
        QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(path if action == 'open' else path.parent)))


class QuickSongWorkspace(QObject):
    changed = Signal()
    recentChanged = Signal()

    def __init__(self, bridge):
        super().__init__(bridge)
        self.bridge = bridge
        self._job = None
        self._project = {}
        self._files = []
        self._recent = []
        self._applied = set(bridge.state.available_routes)
        self._lane = WorkerLane(self, 'vwa-recent-songs')
        self._file_timer = QTimer(self)
        self._file_timer.setSingleShot(True)
        self._file_timer.setInterval(150)
        self._file_timer.timeout.connect(self._refresh_files)
        bridge.preparationTaskChanged.connect(self._preparation_changed)
        state = load_ui_state(ROOT)
        saved = state.get('last_song_path')
        if saved:
            try:
                self._set_job(app_path(saved), persist=False)
            except (OSError, ValueError):
                pass

    @Property('QVariantMap', notify=changed)
    def current(self):
        return {'id': str(self._job), 'title': str(self._project.get('title') or self._job.name)} if self._job else {}

    @Property('QVariantList', notify=recentChanged)
    def recent(self):
        return self._recent

    @Property('QVariantList', notify=changed)
    def files(self):
        return self._files

    @Property('QVariantMap', notify=changed)
    def pipeline(self):
        counts = {group['stage']: len(group['files']) for group in self._files}
        prep = self._project.get('preparation', {})
        rows = {key: {'count': counts.get(key, 0), 'state': 'ready' if counts.get(key) else 'idle'}
                for key in PIPELINE_STAGES}
        if prep.get('status') in ('done', 'completed'):
            rows['preparation']['state'] = 'ready'
        elif prep.get('status') in ('failed', 'error'):
            rows['preparation']['state'] = 'error'
            rows['preparation']['summary'] = tr('准备未完成。请打开准备页查看原因。')
        return rows

    @Property(int, notify=changed)
    def fileCount(self):
        return sum(len(row['files']) for row in self._files)

    @Slot()
    def refreshFiles(self):
        if self._job:
            self._file_timer.start()

    def _refresh_files(self):
        if not self._job:
            return
        try:
            self._project = resolve_paths(self._job, read_project(self._job))
            self._files = _song_files(self._job, self._project)
        except (OSError, ValueError):
            self._files = []
        self.changed.emit()

    def _set_job(self, job, *, persist):
        job = Path(job).resolve() if job else None
        if job == self._job:
            self.refreshFiles()
            return
        if job and not ((job / PROJECT_FILE).is_file() or (job / 'request.json').is_file()):
            raise ValueError('找不到这首歌的工程。')
        project = resolve_paths(job, read_project(job)) if job else {}
        if persist:
            if job:
                remember_job(job)
            else:
                save_ui_state({'last_song_id': '', 'last_song_path': ''}, ROOT)
        self._job, self._project, self._files = job, project, []
        self._applied.clear()
        self.changed.emit()
        self.refreshFiles()

    @Slot()
    def refreshRecent(self):
        if self._lane.kind:
            return

        def work(stop, _send):
            rows = []
            for job in job_directories():
                if stop.is_set():
                    return []
                try:
                    path = job / PROJECT_FILE
                    modified = path.stat().st_mtime if path.is_file() else job.stat().st_mtime
                    rows.append((modified, job))
                except OSError:
                    continue
            result = []
            for _modified, job in sorted(rows, key=lambda row: row[0], reverse=True):
                try:
                    project = read_project(job)
                except (OSError, ValueError):
                    continue
                result.append({'id': str(job.resolve()), 'title': str(project.get('title') or job.name)})
                if len(result) == 8:
                    break
            return result

        def finish(result, error):
            if error is None:
                self._recent = result
                self.recentChanged.emit()

        self._lane.start('scan', work, finish)

    def _can_switch(self):
        bridge = self.bridge
        if bridge.preparationBusy or bridge.workBusy or bridge.chorusHasUnsavedChanges:
            bridge.pushToast('请先保存修音，或等当前处理结束后再切换歌曲。', 'warning')
            return False
        chorus = bridge.loaded_panel('chorus')
        if chorus is not None and chorus.worker.kind:
            bridge.pushToast('请等当前修音处理结束后再切换歌曲。', 'warning')
            return False
        return True

    @Slot(str, result=bool)
    def switchSong(self, selected):
        if str(self._job) == selected:
            return True
        if not self._can_switch() or selected not in {song['id'] for song in self._recent}:
            return False
        try:
            self._set_job(selected, persist=True)
            self.apply_to_page(self.bridge.route)
            return True
        except (OSError, ValueError) as error:
            self.bridge.pushToast(str(error), 'warning')
            return False

    @Slot(result=bool)
    def newSong(self):
        if not self._can_switch():
            return False
        try:
            self._set_job(None, persist=True)
            self._applied.clear()
            self.apply_to_page('processing')
            return True
        except (OSError, ValueError) as error:
            self.bridge.pushToast(str(error), 'warning')
            return False

    def _preparation_changed(self):
        task = self.bridge.preparationTask
        job = task.get('job')
        if job and (self.bridge.preparationBusy or task.get('state') == 'done'):
            try:
                self._set_job(job, persist=False)
                self._applied.add('processing')
            except (OSError, ValueError):
                pass
        self.refreshFiles()

    def apply_to_page(self, route, *, tuning_source=None):
        if route in self._applied and tuning_source is None:
            return
        bridge = self.bridge
        project = self._project
        if route == 'processing':
            bridge.restore_song_preparation(project)
        elif route == 'tuning':
            tuning = project.get('tuning', {})
            candidates = [tuning.get('active_project_path', ''), *(project.get('preparation', {}).get('projects') or [])]
            source = tuning_source or next(
                (path for path in candidates if isinstance(path, str) and path and Path(path).is_file()), '',
            )
            bridge.tuning.load_song_project(source, self._job)
        elif route == 'chorus':
            bridge.chorus.load_song_project(project.get('chorus', {}))
        elif route == 'audio_mixdown':
            bridge.mixdown.load_song_project(self._job, project.get('mixdown', {}))
        elif route == 'results' and self._job:
            bridge.focus_song_task(str(self._job))
        self._applied.add(route)

    @Slot('QVariantList')
    def linkFiles(self, urls):
        if not self._job:
            return
        paths = set()
        for value in urls:
            url = value if isinstance(value, QUrl) else QUrl(value)
            if url.isLocalFile():
                path = Path(url.toLocalFile()).resolve()
                if path.is_file() and not path.is_relative_to(self._job):
                    paths.add(str(path))
        if not paths:
            return
        self._edit_links(lambda rows: sorted(paths - {row.get('path') for row in rows}))

    def _edit_links(self, edit, *, remove=False, job=None):
        job = job or self._job
        try:
            document = resolve_paths(job, read_project(job))
            rows = [row for row in document.get('linked_external_files', []) if isinstance(row, dict)]
            selected = edit(rows)
            if remove:
                rows = [row for row in rows if row.get('path') not in selected]
            else:
                rows.extend({'path': path} for path in selected)
            update_project(job, {'linked_external_files': rows})
            if job == self._job:
                self._refresh_files()
        except (OSError, ValueError) as error:
            self.bridge.pushToast(str(error), 'warning')

    @Slot(str)
    def unlinkFile(self, path):
        if self._job:
            self._edit_links(lambda _rows: [path], remove=True)

    @Slot(str, str)
    def fileAction(self, action, raw_path):
        if not any(row['path'] == raw_path for group in self._files for row in group['files']):
            return
        file_action(action, raw_path)

    def close(self):
        self._file_timer.stop()
        self._lane.close()
