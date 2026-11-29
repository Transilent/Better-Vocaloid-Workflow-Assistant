"""The single-song delivery workflow used by the Quick workspace."""
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication, QImage

from vwa.app.common import ROOT, extract_bv
from vwa.app.i18n import tr
from vwa.delivery import publication
from vwa.app.vwa_io import resilient_tempdir
from vwa.state.project_state import read_project, resolve_paths, update_project


VIDEO_EXTENSIONS = {'.mp4', '.mkv', '.mov'}
AUDIO_EXTENSIONS = {'.wav', '.flac', '.mp3', '.m4a', '.aac', '.ogg'}
def _files(project, groups):
    mix = project.get('mixdown', {}).get('last_export_path', '')
    source = project.get('source', {}).get('media_path', '')
    if not source or Path(source).suffix.lower() not in VIDEO_EXTENSIONS or not Path(source).is_file():
        source = ''
    audio = dict.fromkeys([mix])
    for group in groups:
        for row in group['files']:
            path = row['path']
            if Path(path).suffix.lower() in AUDIO_EXTENSIONS:
                audio[path] = None
            if not source and group['stage'] == 'source' and Path(path).suffix.lower() in VIDEO_EXTENSIONS:
                source = path
            if not mix and group['stage'] == 'mixdown' and Path(path).suffix.lower() == '.wav':
                mix = path
    return (mix, source,
            [{'value': path, 'label': Path(path).name} for path in audio if path and Path(path).is_file()])


class QuickDelivery(QObject):
    changed = Signal()

    def __init__(self, bridge, worker):
        super().__init__(bridge)
        self.bridge, self.worker = bridge, worker
        self.job = ''
        self.draft, self.pending, self.info = {}, {}, {}
        self.audio_options = []
        self.prepared_bv = ""
        self.default_mix = self.prepared_video = self.message = self.cover_preview = self._probed = ''
        self._save = QTimer(self, singleShot=True, interval=240)
        self._save.timeout.connect(self.flush)
        bridge.songs.changed.connect(self._reload)
        worker.changed.connect(self.changed)
        worker.activityChanged.connect(self.changed)
        self._reload()

    @Property('QVariantMap', notify=changed)
    def view(self):
        from vwa.state.project_state import STAGES
        draft = {**STAGES['delivery'], **self.draft}
        draft['mix_audio_path'] = draft['mix_audio_path'] or self.default_mix
        operation = self.worker.activity
        progress = {}
        if operation.get('kind') in ('delivery-align', 'delivery-export'):
            progress = {'label': tr(operation.get('detail') or operation.get('label', '')),
                        'done': operation.get('done'), 'total': operation.get('total'),
                        'action': operation['kind']}
        return {**draft, 'progress': progress, 'audio_options': self.audio_options, 'prepared_video': self.prepared_video,
                'video_info': self.info, 'cover_preview': self.cover_preview, 'message': self.message,
                'busy': bool(self.worker.kind), 'job': self.job,
                'reference_bv': draft.get('reference_bv') or self.prepared_bv,
                'title_limit': publication.DELIVERY_TITLE_LIMITS.get(draft['platform'], 80)}

    def _reload(self):
        song = self.bridge.songs.current
        job = song.get('id', '')
        if job != self.job:
            self.flush()
            self.job = job
            self.draft, self.info = {}, {}
            self.message = self.cover_preview = self._probed = ''
        try:
            project = resolve_paths(job, read_project(job)) if job else {}
            self.draft = {**self.draft, **project.get('delivery', {}), **self.pending}
            self.default_mix, self.prepared_video, self.audio_options = _files(project, self.bridge.songs.files)
            self.prepared_bv = ''
            source = project.get('source', {}).get('origin_ref', '')
            try:
                self.prepared_bv = extract_bv(str(source or ''))
            except ValueError:
                cached = publication.cached_source_info(job) if job else {}
                self.prepared_bv = cached.get('bvid') or ''
            if self.prepared_video and not self.draft.get('video_path'):
                self.draft['video_path'] = self.prepared_video
        except (OSError, ValueError):
            self.message = tr('无法读取这首歌的交付资料，请检查工程目录。')
        self.changed.emit()
        if self.bridge.route in ('video_mixdown', 'publishing'):
            QTimer.singleShot(0, self.inspect)

    @Slot()
    def flush(self):
        self._save.stop()
        if self.job and self.pending:
            try:
                update_project(self.job, {'delivery': self.pending})
            except (OSError, ValueError):
                self.bridge.pushToast('交付资料未能保存，请检查工程目录是否可写。', 'warning')
        self.pending = {}

    def _change(self, **values):
        self.draft.update(values)
        self.pending.update(values)
        if self.job:
            self._save.start()
        self.changed.emit()

    @Slot(str, 'QVariant')
    def edit(self, key, value):
        if key == 'platform' and value in publication.DELIVERY_TITLE_LIMITS:
            self._change(platform=value)
        elif key in ('title', 'description'):
            self._change(**{key: str(value)})
        elif key == 'tags' and isinstance(value, (list, tuple)):
            tags = [str(tag).strip().lstrip('#').strip() for tag in value]
            self._change(tags=list(dict.fromkeys(filter(None, tags))))
        elif key == 'offset_ms':
            try:
                offset = round(float(value))
            except (ValueError, TypeError, OverflowError):
                return
            self._change(offset_ms=max(-3600000, min(3600000, offset)))
        elif key == 'ai_declaration':
            self._change(ai_declaration=bool(value))

    @staticmethod
    def _media_path(key, url):
        allowed = {'video_path': VIDEO_EXTENSIONS, 'mix_audio_path': AUDIO_EXTENSIONS,
                   'cover_path': {'.png', '.jpg', '.jpeg', '.webp'}}
        if not isinstance(url, QUrl):
            url = QUrl(url) if isinstance(url, str) else QUrl()
        if not url.isLocalFile():
            return None
        path = Path(url.toLocalFile())
        return path if path.suffix.lower() in allowed.get(key, ()) and path.is_file() else None

    @Slot(str, 'QVariantList', result=bool)
    def canDropMedia(self, key, urls):
        return not self.worker.kind and len(urls) == 1 and self._media_path(key, urls[0]) is not None

    @Slot(str, QUrl)
    def pick(self, key, url):
        if self.worker.kind:
            return
        path = self._media_path(key, url)
        if path is None:
            self.bridge.pushToast('请选用支持的本地文件格式。', 'warning')
            return
        if key == 'cover_path':
            if QImage(str(path)).isNull():
                self.bridge.pushToast('无法打开图片，请更换封面。', 'warning')
                return
            self.cover_preview = ''
        if key == 'video_path':
            self.info = {}
            self._probed = ''
        self._change(**{key: str(path.resolve())})
        if key == 'video_path':
            self.inspect()

    def accept_handoff(self, route, job, rows):
        if self.worker.kind or not rows:
            return False
        if job and self.job != str(job):
            try:
                self.bridge.songs._set_job(job, persist=True)
            except (OSError, ValueError):
                return False
        if route == 'video_mixdown':
            self.info = {}
            self._probed = ''
            self._change(mix_audio_path=rows[0]['path'], **({'video_path': rows[1]['path']} if len(rows) > 1 else {}))
        else:
            self._change(last_mp4_path=rows[0]['path'])
        return True

    @Slot()
    def inspect(self):
        from vwa.formats.project_io import inspect_video
        path = self.draft.get('video_path')
        if path and path != self._probed and not self.worker.kind:
            self._probed = path
            self.info = {}
            self._start('probe', '读取视频资料', lambda *_: inspect_video(path, require_audio=False),
                        lambda info: self._set_info(path, info),
                        '无法读取视频，请检查文件能否正常播放。', quiet=True)

    def _set_info(self, path, info):
        if path == self.draft.get('video_path'):
            self.info = info

    def _start(self, action, label, work, finish, failure, *, quiet=False):
        job = self.job
        if self.worker.kind:
            return
        self.message = '' if quiet else tr(label) + '…'
        def done(value, error):
            if job != self.job:
                return
            if error is None:
                self.message = ''
                finish(value)
            elif not isinstance(error, InterruptedError) and not quiet:
                self.message = tr(failure)
            else:
                self.message = ''
            self.changed.emit()
        self.worker.start('delivery-' + action, work, done, route='video_mixdown', label=tr(label),
                          facts={'job': job} if job else None)
        self.changed.emit()

    def _reference(self, source):
        try:
            from vwa.preparation.source_contract import reject_unsupported_bilibili_subpage
            reject_unsupported_bilibili_subpage(source)
            return extract_bv(source)
        except ValueError:
            self.bridge.pushToast('请输入有效的本家 BV 号或 B 站视频链接。', 'warning')
            return ''

    @Slot(str)
    def readReference(self, source):
        bv = self._reference(source)
        if not bv or self.worker.kind:
            return
        job, saved = self.job, self.draft.get('reference_info', {})
        def work(stop, _send):
            info = publication.get_bilibili_reference(bv, job, saved)
            if stop.is_set():
                raise InterruptedError
            return info, publication.reference_text(info)
        def finish(result):
            info, text = result
            current = self.draft.get('description', '').rstrip()
            if text not in current:
                current = '\n\n'.join(filter(None, (current, text)))
            self._change(reference_bv=bv, reference_info=info, description=current)
            self.message = tr('已将本家资料加到简介。')
        self._start('reference', '读取本家资料', work, finish,
                    '未能读取本家资料，请核对 BV 号和网络连接后重试。')

    @Slot(str)
    def fetchOriginalCover(self, source):
        bv = self._reference(source)
        if not bv or self.worker.kind:
            return
        from vwa.delivery.cover_art import cached_cover, original_cover
        job, saved = self.job, self.draft.get('reference_info', {})
        folder = (Path(job) / 'delivery' if job else ROOT / 'cache' / 'delivery') / 'original-covers' / bv
        def work(stop, _send):
            info = publication.get_bilibili_reference(bv, job, saved)
            found = cached_cover(info, folder)
            if found is None and job:
                found = cached_cover(info, job)
            if stop.is_set():
                raise InterruptedError
            image, _record = found or original_cover(info, folder)
            if stop.is_set():
                raise InterruptedError
            return info, image
        def finish(result):
            info, image = result
            self.cover_preview = ''
            self._change(reference_bv=bv, reference_info=info, cover_path=str(image))
            self.message = tr('已选用本家原始封面。')
        self._start('original-cover', '获取本家原始封面', work, finish,
                    '未能取得本家封面，请检查网络，或选择本地图片。')

    def _media(self):
        view = self.view
        return view['video_path'], view['mix_audio_path'], view['offset_ms'] / 1000

    @Slot()
    def align(self):
        from vwa.delivery import video_mixdown
        video, audio, _offset = self._media()
        def work(stop, send):
            def progress(row):
                if stop.is_set():
                    raise InterruptedError
                send(row)

            with resilient_tempdir(prefix='delivery-align-') as job:
                report = video_mixdown.analyze_alignment(job, video, audio, progress=progress)
                if stop.is_set():
                    raise InterruptedError
                return report
        def finish(report):
            if report.get('accepted'):
                self._change(offset_ms=round(report['offset_seconds'] * 1000))
                self.message = tr('已算出偏移，可试看 5 秒确认音画是否同步。')
            else:
                self.message = tr('没找到可靠的对齐位置，请手动微调偏移。')
        self._start('align', '计算音画对齐', work, finish,
                    '无法自动对齐，请确认原视频里有声音，再试一次或手动微调。')

    @Slot()
    def preview(self):
        from vwa.delivery.video_mixdown import preview_alignment
        video, audio, offset = self._media()
        # Keep the preview available to the external player after this worker returns.
        def work(stop, _send):
            output = self._preview_directory() / (uuid4().hex + '.mp4')
            return preview_alignment(video, audio, offset, output, stop.is_set)
        self._start('preview', '生成 5 秒试看片段', work,
                    self._open, '无法生成试看片段，请检查视频、混音和偏移量。')

    def _preview_directory(self):
        from vwa.app.common import ROOT
        folder = Path(self.job or ROOT) / 'cache' / 'delivery-preview'
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @Slot(QUrl)
    def export(self, url):
        from vwa.delivery import video_mixdown
        video, audio, offset = self._media()
        if url.isLocalFile():
            output = Path(url.toLocalFile())
        elif self.job:
            output = Path(self.job) / 'delivery' / '成品.mp4'
            if output.exists():
                output = output.with_stem('成品-' + uuid4().hex[:8])
        else:
            return
        duration = self.info.get('duration', 0)

        def work(stop, send):
            ranges = {'muxing': (.05, .80, '正在封装成品 MP4'),
                      'validation': (.85, .13, '正在检查成品能否播放')}

            def progress(row):
                if stop.is_set():
                    raise InterruptedError
                phase = row.get('phase')
                if phase in ranges:
                    start, width, label = ranges[phase]
                elif phase == 'hashing':
                    start, width, label = .98, 0, '正在核对成品文件'
                else:
                    start, width, label = 0, 0, '正在检查视频与混音'
                position = row.get('media_seconds', 0)
                fraction = start + width * min(1, position / duration) if duration else 0
                send({'phase': phase, 'message': label, 'done': fraction,
                      'total': 1 if duration else 0, 'unit': 'fraction'})

            with resilient_tempdir(prefix='delivery-mux-') as job:
                if stop.is_set():
                    raise InterruptedError
                video_mixdown.render(job, video, audio, output, offset=offset, progress=progress)
            return str(output)
        def finish(path):
            self._change(last_mp4_path=path)
            self.flush()
            self.bridge.songs.refreshFiles()
            self.message = tr('成品 MP4 已导出，可用外部播放器检查。')
        self._start('export', '封装成品 MP4', work, finish,
                    '未能封装 MP4，请检查原视频、混音文件和输出目录。')

    @Slot(float, bool)
    def frame(self, seconds, save):
        from vwa.delivery.publication import extract_cover
        video = self.draft.get('video_path', '')
        def work(stop, _send):
            folder = self._preview_directory()
            image = folder / (uuid4().hex + '.jpg')
            extract_cover(video, image, seconds, require_audio=False)
            if stop.is_set():
                image.unlink(missing_ok=True)
                raise InterruptedError
            if not save:
                return image
            output = Path(self.job) / 'delivery' / 'cover.png' if self.job else image.with_suffix('.png')
            output.parent.mkdir(parents=True, exist_ok=True)
            pending = output.with_name('.' + uuid4().hex + '.png')
            try:
                if not QImage(str(image)).save(str(pending)):
                    raise ValueError('无法保存封面。')
                pending.replace(output)
            finally:
                pending.unlink(missing_ok=True)
                image.unlink(missing_ok=True)
            return output
        def finish(path):
            self.cover_preview = QUrl.fromLocalFile(str(path)).toString()
            if save:
                self._change(cover_path=str(path))
        self._start('cover', '读取视频画面', work, finish,
                    '无法读取这一帧，请换一个时间位置再试。')

    @Slot()
    def copy(self):
        QGuiApplication.clipboard().setText(publication.publication_text(self.view))
        self.bridge.pushToast('发布文案已复制。', 'success')

    @Slot()
    def pack(self):
        if not self.job:
            self.bridge.pushToast('请先打开一首歌的工程。', 'warning')
            return
        draft, job = self.view, self.job
        self.flush()
        def finish(path):
            self._change(last_pack_dir=str(path))
            self.flush()
            self.bridge.songs.refreshFiles()
            self._open(path)
        self._start('pack', '整理本地发布包', lambda stop, _send: publication.build_pack(job, draft, stop), finish,
                    '发布包未能生成，请检查标题、成品视频和封面后再试。')

    def _open(self, path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.bridge.pushToast('系统无法打开这个文件，请在工程目录中查看。', 'warning')

    @Slot(bool)
    def openResult(self, folder):
        result = self.draft.get('last_mp4_path')
        if result and Path(result).is_file():
            self._open(Path(result).parent if folder else result)
