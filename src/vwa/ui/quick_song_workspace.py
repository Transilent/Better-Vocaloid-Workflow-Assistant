"""Project selection and the docked file list shared by the Quick pages."""

import os
from pathlib import Path
import subprocess

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from vwa.app.common import ROOT, app_path, effective_data_root, job_directories, remember_job
from vwa.app.i18n import tr
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.state import legacy_reader
from vwa.formats.score_contract import SCORE_SUFFIXES
from vwa.formats.conversion_registry import EXTENSION_TO_FORMAT, SPECS_BY_ID
from vwa.state.project_state import (
    PREPARATION_SCORE_SUFFIXES, PROJECT_FILE, existing_song_directory, read_project, resolve_paths, update_project,
)
from vwa.state.ui_state import VIDEO_EXTS, load_ui_state, save_ui_state
from vwa.ui.quick_work import WorkerLane


STAGE_LABELS = (
    ('source', '原曲'), ('preparation', '准备'), ('tuning', '校对与快速调教'),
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
    if key == 'export_provenance':
        return  # Historical render inputs are not new artifacts to show or manage.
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


_HANDOFF_AUDIO = {'.wav', '.flac', '.mp3', '.m4a', '.ogg', '.aac'}
_HANDOFF_VIDEO = VIDEO_EXTS
_HANDOFF_SCORES = frozenset(SCORE_SUFFIXES)


def _file_handoff_actions(path: Path) -> list[dict[str, str]]:
    suffix = path.suffix.casefold()
    actions: list[dict[str, str]] = []
    from vwa.formats.project_io import TUNING_SUFFIXES
    if suffix in TUNING_SUFFIXES:
        actions.append({'id': 'tuning', 'label': tr('前往校对与快速调教')})
    if suffix in _HANDOFF_SCORES:
        actions.append({'id': 'chorus', 'label': tr('作人声修音参考谱')})
    if (fmt := EXTENSION_TO_FORMAT.get(suffix)) is not None and SPECS_BY_ID[fmt].can_read:
        actions.append({'id': 'project_convert', 'label': tr('送入格式互转')})
    elif suffix in _HANDOFF_AUDIO:
        actions.append({'id': 'chorus', 'label': tr('送入人声修音')})
        actions.append({'id': 'audio_mixdown', 'label': tr('送入混音')})
        actions.append({'id': 'video_mixdown', 'label': tr('送入 PV 制作')})
    elif suffix in _HANDOFF_VIDEO:
        actions.append({'id': 'video_mixdown', 'label': tr('送入 PV 制作')})
    return actions


def _song_files(job, project):
    job_root = Path(job).resolve()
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
        url = QUrl.fromLocalFile(strip_extended_prefix(path)).toString(QUrl.ComponentFormattingOption.FullyEncoded)
        from vwa.state.task_store import format_size
        suffix = path.suffix.casefold()
        glyph = ('waveform' if suffix in ('.wav', '.mp3', '.flac', '.m4a', '.ogg', '.aac')
                 else 'nav_video' if suffix in ('.mp4', '.mov', '.mkv', '.webm')
                 else 'nav_tuning' if suffix in PREPARATION_SCORE_SUFFIXES or suffix in ('.vwachorus', '.midi')
                 else 'folder' if size is None else 'file')
        try:
            rel_parts = path.relative_to(job_root).parts
        except ValueError:
            rel_parts = ()
        in_midi_internal = bool(rel_parts and rel_parts[0].casefold() == 'midi')
        if stage == 'preparation' and suffix in PREPARATION_SCORE_SUFFIXES and not in_midi_internal:
            stage = 'tuning'
        grouped[stage].append({'path': str(path), 'name': path.name, 'url': url, 'removable': removable,
                               'glyph': glyph, 'sizeText': format_size(size) if size is not None else '',
                               'actions': _file_handoff_actions(path) if size is not None else []})

    request_doc = legacy_reader.read_object(job / 'request.json')
    wav_depth = str(request_doc.get('wav_bit_depth') or 'float32') if isinstance(request_doc, dict) else 'float32'
    exported_wav_names = set()
    if wav_depth != 'float32' and (job / 'exports/audio').is_dir():
        for wav in sorted((job / 'exports/audio').glob('*.wav')):
            if wav.is_file():
                exported_wav_names.add(wav.name.casefold())
                add('preparation', wav)

    def _superseded_internal_wav(raw_path):
        if not exported_wav_names:
            return False
        try:
            rel = Path(raw_path).resolve().relative_to(job_root).parts
        except (OSError, TypeError, ValueError):
            return False
        return len(rel) == 2 and rel[0].casefold() == 'audio' and rel[1].casefold() in exported_wav_names

    for stage, _label in STAGE_LABELS[:-1]:
        for value in _paths(project.get(stage)):
            if stage == 'preparation' and _superseded_internal_wav(value):
                continue
            add(stage, value)
    for value in project.get('linked_external_files') or ():
        if isinstance(value, dict) and value.get('path'):
            add('external', value['path'], True)
    entries = legacy_reader.read_object(job / 'artifacts.json').get('entries', {})
    for entry in entries.values() if isinstance(entries, dict) else ():
        if not isinstance(entry, dict) or entry.get('active') is False:
            continue
        location = entry.get('location') or {}
        if not isinstance(location, dict) or not location.get('path'):
            continue
        value = Path(location['path'])
        candidate = value if value.is_absolute() else job / value
        if not value.is_absolute() and not candidate.resolve().is_relative_to(job):
            continue
        stage = INDEX_STAGES.get(entry.get('producer'), 'preparation')
        if stage == 'preparation' and _superseded_internal_wav(candidate):
            continue
        add(stage, candidate)
    return [{'stage': key, 'title': tr(label), 'files': grouped[key]}
            for key, label in STAGE_LABELS if grouped[key] or key in PIPELINE_STAGES]


def _song_stage_dots(project: dict) -> list[str]:
    """Fast pure-JSON 5-stage progress summary for recent-song selector dots."""
    dots: list[str] = []
    prep = project.get('preparation') if isinstance(project, dict) else None
    for stage in PIPELINE_STAGES:
        section = project.get(stage) if isinstance(project, dict) else None
        if stage == 'preparation' and isinstance(prep, dict):
            st = str(prep.get('status') or '').lower()
            if st in ('failed', 'error'):
                dots.append('error')
                continue
            if st in ('done', 'completed'):
                dots.append('ready')
                continue
        has_paths = any(True for _ in _paths(section)) if section else False
        dots.append('ready' if has_paths else 'idle')
    return dots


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
        self._guidance = {}
        self._recent = []
        self._applied = set(bridge.state.available_routes)
        self._lane = WorkerLane(self, 'vwa-recent-songs')
        self._files_lane = WorkerLane(self, 'vwa-song-files')
        self._guidance_lane = WorkerLane(self, 'vwa-song-guidance')
        self._files_revision = 0
        self._files_pending = False
        self._file_timer = QTimer(self)
        self._file_timer.setSingleShot(True)
        self._file_timer.setInterval(150)
        self._file_timer.timeout.connect(self._refresh_files)
        bridge.preparationTaskChanged.connect(self._preparation_changed)
        state = load_ui_state(effective_data_root(ROOT))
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

    @Property('QVariantList', notify=changed)
    def nextSteps(self):
        from vwa.app.i18n import tr
        return [dict(step, title=tr(step['title_zh']), reason=tr(step['reason_zh']))
                for step in self._guidance.get('next_steps', [])]

    @Property('QVariantMap', notify=changed)
    def readiness(self):
        return self._guidance.get('readiness', {})

    @Slot(str)
    def runNextStep(self, action_id):
        step = next((row for row in self.nextSteps if row['action_id'] == action_id), None)
        if not step:
            return
        route = {'preparation': 'processing', 'mixdown': 'audio_mixdown',
                 'delivery': 'video_mixdown'}.get(step['stage'], step['stage'])
        if action_id == 'package_delivery':
            route = 'publishing'
        self.bridge.navigate(route)
        if route == 'tuning':
            self.bridge.setTuningTab(0)
            self.bridge.tuning.setReviewPanelOpen(False)
            if action_id == 'review_negotiation':
                self.bridge.tuning.request_negotiation()

    @Slot()
    def refreshFiles(self):
        if self._job:
            self._files_revision += 1
            self._file_timer.start()

    def _refresh_files(self):
        job = self._job
        if job is None:
            return
        if self._files_lane.kind:
            self._files_pending = True
            return
        revision = self._files_revision

        def work(stop, _send):
            project = resolve_paths(job, read_project(job))
            return project, _song_files(job, project) if not stop.is_set() else []

        def finish(result, error):
            if job == self._job and revision == self._files_revision:
                if error is None:
                    self._project, self._files = result
                    self._refresh_guidance()
                else:
                    self._files, self._guidance = [], {}
                self.changed.emit()
            if self._files_pending:
                self._files_pending = False
                self._refresh_files()

        self._files_lane.start('song-files', work, finish)

    def _refresh_guidance(self):
        if self._guidance_lane.kind or not self._job:
            return
        job, revision = self._job, self._files_revision

        def work(stop, send):
            from vwa.state.song_ops_service import inspect_song
            info = inspect_song(job)
            return {key: info[key] for key in ('next_steps', 'readiness')}

        def finish(result, error):
            if job != self._job or revision != self._files_revision:
                self._refresh_guidance()
                return
            self._guidance = result if error is None else {}
            self.changed.emit()

        self._guidance_lane.start('song-guidance', work, finish)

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
                save_ui_state({'last_song_id': '', 'last_song_path': ''}, effective_data_root(ROOT))
        self._guidance = {}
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
            for job in job_directories(check=stop.is_set):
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
                result.append({
                    'id': str(job),
                    'title': str(project.get('title') or job.name),
                    'stages': _song_stage_dots(project),
                })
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
        if bridge.chorusHasUnsavedChanges:
            bridge.pushToast(tr('请先保存修音中的未保存修改，再切换歌曲。'), 'warning')
            return False
        if bridge.preparationBusy:
            bridge.pushToast(tr('正在准备歌曲，请等当前准备结束或暂停后再切换歌曲。'), 'warning')
            return False
        chorus = bridge.loaded_panel('chorus')
        if chorus is not None and chorus.worker.kind:
            bridge.pushToast(tr('请等当前修音处理结束后再切换歌曲。'), 'warning')
            return False
        writes = (
            ('_tuning_work', {'tuning-running', 'tuning-exporting', 'tuning-registering'}),
            ('_mixdown_work', {'mixdown-export', 'mixdown-register'}),
            ('_delivery_work', {'delivery-export', 'delivery-pack', 'delivery-cover', 'delivery-original-cover', 'delivery-still-pv'}),
        )
        if any(getattr(getattr(bridge, name, None), 'kind', '') in kinds for name, kinds in writes):
            bridge.pushToast(tr('请等当前导出或后台处理结束后再切换歌曲。'), 'warning')
            return False
        return True

    @Slot(str, result=bool)
    def switchSong(self, selected):
        if str(self._job) == selected:
            return True
        if not self._can_switch():
            return False
        known = {song['id'] for song in self._recent}
        if selected not in known:
            try:
                target = Path(selected).resolve()
                registered = {job.resolve() for job in job_directories()}
                if target not in registered:
                    return False
            except (OSError, ValueError):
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
            self.bridge.resetPreparationOutput()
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

    def mark_applied(self, route):
        if route:
            self._applied.add(route)

    def existing_song_for(self, source=None, *, job=None):
        """Return an existing song directory without creating orphan folders under jobs/."""
        try:
            if found := existing_song_directory(source, job=job):
                return found
            if source and self._job:
                candidate = Path(source).resolve()
                if any(Path(row.get('path') or '.').resolve() == candidate
                       for row in self._project.get('linked_external_files', ()) if isinstance(row, dict)):
                    return existing_song_directory(job=self._job)
        except (OSError, TypeError, ValueError):
            pass
        return None

    def record_stage_output(self, stage, changes, *, job=None, source=None, replace=()):
        """Persist stage output fields into an existing song's project.vwa.json and refresh UI."""
        if not stage or not isinstance(changes, dict):
            return False
        target = self.existing_song_for(source, job=job)
        if target is None:
            return False
        try:
            update_project(target, {stage: changes}, replace=replace)
        except (OSError, ValueError):
            return False
        if self._job and target == self._job:
            self.refreshFiles()
        return True

    def apply_to_page(self, route, *, tuning_source=None, preparation_draft=None, generation=None):
        bridge = self.bridge

        def current():
            return generation is None or (generation == bridge.navigationGeneration and bridge.route == route)

        if not current():
            return False
        if route in self._applied and tuning_source is None:
            return
        project = self._project
        if route == 'processing':
            bridge.restore_song_preparation(project, base_draft=preparation_draft)
        elif route == 'tuning':
            tuning = project.get('tuning', {})
            prepared = project.get('preparation', {}).get('projects') or []
            preferred = sorted((path for path in prepared if isinstance(path, str)),
                               key=lambda path: Path(path).name.casefold() != 'voices.svp')
            candidates = [tuning.get('active_project_path', ''), *preferred]
            source = tuning_source or next(
                (path for path in candidates if isinstance(path, str) and path and Path(path).is_file()), '',
            )
            bridge.tuning.load_song_project(source, self._job)
        elif route == 'chorus':
            bridge.chorus.load_song_project(project.get('chorus', {}))
        elif route == 'audio_mixdown':
            bridge.mixdown.load_song_project(self._job, project.get('mixdown', {}), song_project=project)
        elif route in ('video_mixdown', 'publishing'):
            if (dlv := bridge.loaded_panel('delivery')) is not None:
                dlv._reload()
        elif route == 'results' and self._job:
            bridge.focus_song_task(str(self._job))
        if current():
            self._applied.add(route)

    @Slot('QVariantList', result=bool)
    def linkFiles(self, urls):
        if not self._job:
            return False
        paths = set()
        for value in urls:
            url = value if isinstance(value, QUrl) else QUrl(value)
            if url.isLocalFile():
                path = Path(url.toLocalFile()).resolve()
                if path.is_file():
                    paths.add(str(path))
        if not paths:
            return False
        return self._edit_links(lambda rows: sorted(paths - {row.get('path') for row in rows}))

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
                self.refreshFiles()
            return True
        except (OSError, ValueError) as error:
            self.bridge.pushToast(str(error), 'warning')
            return False

    @Slot(str)
    def unlinkFile(self, path):
        if self._job:
            self._edit_links(lambda _rows: [path], remove=True)

    @Slot(str)
    def openSongFolder(self, song_id=''):
        """Open the active song directory or one of the known recent song directories."""
        target = None
        if not song_id:
            target = self._job
        elif self._job and str(self._job) == song_id:
            target = self._job
        elif any(row.get('id') == song_id for row in self._recent):
            target = Path(song_id)
        if target is not None and target.is_dir():
            file_action('open', str(target))

    @Slot(str, str)
    def fileAction(self, action, raw_path):
        if not any(row['path'] == raw_path for group in self._files for row in group['files']):
            return
        file_action(action, raw_path)

    @Slot(str, str)
    def sendFileTo(self, route, raw_path):
        """Send a song artifact directly to a target workshop using the zero-race navigation protocol."""
        row = next((item for group in self._files for item in group['files'] if item['path'] == raw_path), None)
        if row is None or not Path(raw_path).is_file():
            return
        bridge = self.bridge
        path = strip_extended_prefix(Path(raw_path).resolve())
        url = QUrl.fromLocalFile(path)
        suffix = Path(path).suffix.casefold()
        if route == 'tuning':
            bridge.navigate('tuning', tuning_source=path)
        elif route == 'project_convert':
            bridge.navigate('project_convert', skip_song_apply=True)
            bridge.converter.loadSource(url)
        elif route == 'chorus':
            bridge.navigate('chorus', skip_song_apply=True)
            if suffix in _HANDOFF_SCORES:
                bridge.chorus.importScore(url)
            else:
                stem = Path(path).stem.casefold()
                role = 'backing' if ('instrumental' in stem or '伴奏' in stem) else 'vocal'
                bridge.chorus.importAudio(role, [url])
        elif route == 'audio_mixdown':
            bridge.navigate('audio_mixdown', skip_song_apply=True)
            mix = bridge.mixdown
            first = next((r['id'] for r in mix.tracks if r['id'] != 'instrumental'), '')
            if first:
                backing = 'instrumental' in Path(path).stem.casefold() or '伴奏' in Path(path).stem
                mix.chooseSource('instrumental' if backing else first, url)
        elif route == 'video_mixdown':
            bridge.navigate('video_mixdown', skip_song_apply=True)
            if suffix in _HANDOFF_VIDEO:
                bridge.delivery.pick('video_path', url)
            else:
                bridge.delivery.pick('mix_audio_path', url)

    def close(self, timeout=2.5):
        self._file_timer.stop()
        from vwa.ui.quick_work import SHUTDOWN_TIMEOUT, wait_for_lanes

        lanes = self._lane, self._files_lane, self._guidance_lane
        for lane in lanes:
            if not lane.is_closed:
                lane.begin_close()
        wait_for_lanes(lanes, SHUTDOWN_TIMEOUT if timeout is None else timeout)
