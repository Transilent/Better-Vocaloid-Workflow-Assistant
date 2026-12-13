"""Qt projection for the standalone Project Format Converter tool page."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from vwa.app.i18n import tr
from vwa.formats import ace_bridge
from vwa.formats import project_convert_service as _svc
from vwa.formats.project_convert_compat import strip_extended_prefix
from vwa.ui.quick_work import SHUTDOWN_TIMEOUT, WorkerLane


def _local_path(value) -> str:
    if isinstance(value, QUrl):
        return strip_extended_prefix(value.toLocalFile()) if value.isLocalFile() else ''
    text = str(value or '').strip()
    if text.startswith('file://'):
        return strip_extended_prefix(QUrl(text).toLocalFile())
    return strip_extended_prefix(text)


class QuickConvert(QObject):
    changed = Signal()
    tuningHandoffRequested = Signal(str)
    chorusScoreHandoffRequested = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        journal = getattr(parent, 'journal', None)
        self.worker = WorkerLane(self, 'vwa-convert', journal=journal, poll_ms=12)
        self.worker.changed.connect(self.changed)
        self._catalog = _svc.catalog()
        self._inspection: dict | None = None
        self._copy_source = ''
        self._selected_tracks: list[int] = []
        self._target_format: str = 'ustx'
        self._output_dir: str = ''
        self._custom_output_dir: bool = False
        self._pitch_mode: str = 'keep'
        self._lyric_mode: str = 'adapt'
        self._include_instrumental: bool = True
        self._split_tracks: bool = False
        self._export_lyrics = False
        self._receipt: dict | None = None
        self._notice: str = ''
        self._error: bool = False
        self._closed: bool = False
        self._ace_plan = None
        self._ace_open = False
        self._ace_sent = False

    def _say(self, message, *, error: bool = False):
        text = str(message or '')
        self._notice = tr(text) if text else ''
        self._error = bool(error)
        self.changed.emit()

    @Slot()
    def openRuntimeSupport(self):
        bridge = self.parent()
        bridge.openSettingsTab('about')
        bridge.support.showDiagnostics()

    def _current_options(self) -> dict:
        return {
            'pitch_mode': self._pitch_mode,
            'lyric_mode': self._lyric_mode,
            'include_instrumental': self._include_instrumental,
            'split_tracks': self._split_tracks,
            'selected_tracks': list(self._selected_tracks) if self._inspection else None,
        }

    def _planned_preview(self) -> list[dict]:
        if not self._inspection:
            return []
        vocals = [
            t for t in self._inspection.get('tracks', [])
            if t.get('kind') == 'vocal' and t.get('vocalIndex') in self._selected_tracks
        ]
        if self._inspection.get('format') == 'ustx' and self._target_format != 'ustx':
            vocals = [t for t in vocals if t['noteCount'] > sum((t.get('ustxMarkers') or {}).values())]
        if not vocals and self._inspection.get('format') != self._target_format:
            return []
        try:
            return _svc.plan_output_paths(
                self._inspection['path'],
                self._target_format,
                self._output_dir or self._inspection.get('defaultOutputDir') or '',
                vocal_track_names=[t['name'] for t in vocals],
                split_tracks=self._split_tracks,
            )
        except (OSError, ValueError):
            return []

    @Property('QVariantMap', constant=True)
    def catalog(self):
        return self._catalog

    @Property('QVariantMap', notify=changed)
    def view(self):
        info = self._inspection
        tracks = []
        if info:
            selected_set = set(self._selected_tracks)
            for row in info.get('tracks', []):
                item = dict(row)
                item['selected'] = (row.get('kind') == 'vocal' and row.get('vocalIndex') in selected_set)
                tracks.append(item)
        target_spec = _svc.spec_to_dict(_svc.SPECS_BY_ID[self._target_format])
        warnings = _svc.build_precheck_warnings(info, self._target_format, self._current_options()) if info else []
        planned = self._planned_preview()
        busy = bool(self.worker.kind)
        native_format = (self._target_format if info and info.get('format') == self._target_format
                         and self._target_format in ('mid', 'ustx', 'musicxml') else '')
        can_convert = bool(
            info
            and not busy
            and (self._selected_tracks or native_format == 'musicxml')
            and planned
            and (native_format != 'ustx' or self._pitch_mode == 'keep')
            and (native_format or self._catalog.get('runtimeAvailable', False))
            and (info.get('format') != 'svip3' or self._target_format in ('mid', 'ustx'))
            and (info.get('format') != 'musicxml'
                 or (native_format == 'musicxml' and info['musicxmlCanUnpack']
                     and not self._split_tracks and self._pitch_mode == 'keep'
                     and all(not t['noteCount'] or t['selected'] for t in tracks))
                 or (native_format != 'musicxml' and info['musicxmlBridgeReady']))
        )
        return {
            'busy': busy,
            'busyDetail': self.worker.activity.get('detail', '') if self.worker.activity else '',
            'hasSource': info is not None,
            'source': {
                'path': info['path'],
                'fileName': info['fileName'],
                'format': info['format'],
                'formatLabel': info['formatLabel'],
                'formatShort': info['formatShort'],
                'formatVersion': info['formatVersion'],
                'engineSource': info['engineSource'],
                'tempoSummary': info['tempoSummary'],
                'meterSummary': info['meterSummary'],
                'durationSeconds': info['durationSeconds'],
                'totalNotes': info['totalNotes'],
                'vocalTrackCount': info['vocalTrackCount'],
                'instrumentalTrackCount': info['instrumentalTrackCount'],
            } if info else {},
            'tracks': tracks,
            'selectedVocalCount': len(self._selected_tracks),
            'targetFormat': self._target_format,
            'targetSpec': target_spec,
            'outputDir': self._output_dir or (info.get('defaultOutputDir', '') if info else ''),
            'pitchMode': self._pitch_mode,
            'lyricMode': self._lyric_mode,
            'includeInstrumental': self._include_instrumental,
            'splitTracks': self._split_tracks,
            'exportLyrics': self._export_lyrics,
            'warnings': warnings,
            'knownLosses': _svc.known_conversion_losses(info, self._target_format, self._current_options()),
            'plannedOutputs': planned,
            'canConvert': can_convert,
            'aceOpen': self._ace_open,
            'aceReady': self._ace_plan is not None,
            'aceSent': self._ace_sent,
            'aceEligible': bool(info and self._selected_tracks and info['format'] != 'svip3'
                                and (info['format'] != 'musicxml' or info.get('musicxmlBridgeReady'))
                                and (info['format'] == 'ufdata' or self._catalog.get('runtimeAvailable'))),
            'nativeFormat': native_format,
            'canSaveCopy': bool(self._copy_source and not busy),
            'runtimeAvailable': bool(self._catalog.get('runtimeAvailable', False)),
            'receipt': self._receipt or {},
            'hasReceipt': bool(self._receipt),
            'notice': self._notice,
            'error': self._error,
        }

    @Slot('QVariant')
    def loadSource(self, path_or_url):
        self._load_source(path_or_url, False)

    def load_for_ace(self, path):
        self._load_source(path, True)

    def _load_source(self, path_or_url, for_ace):
        if self._closed or self.worker.kind:
            return
        local = _local_path(path_or_url)
        if not local:
            self._say('请选择本机工程文件。', error=True)
            return
        self._ace_plan = None
        self._ace_open = self._ace_sent = False
        self._receipt = None
        self._inspection = None
        self._selected_tracks = []
        try:
            copy_path = Path(local).resolve()
            spec = _svc.SPECS_BY_ID.get(_svc.detect_format(copy_path))
            self._copy_source = str(copy_path) if spec and spec.can_read and copy_path.is_file() else ''
        except (OSError, ValueError):
            self._copy_source = ''

        def work(stop, send):
            send('正在体检源工程结构与轨道信息…')
            return _svc.inspect_project_file(local, cancel=stop.is_set)

        def finish(result, error):
            if error is not None:
                self._say(error, error=True)
                return
            self._inspection = result
            vocals = [t for t in result.get('tracks', []) if t.get('kind') == 'vocal']
            self._selected_tracks = [
                int(t['vocalIndex']) for t in vocals if t.get('noteCount', 0) > 0
            ] or ([int(vocals[0]['vocalIndex'])] if vocals else [])
            if not self._custom_output_dir or not self._output_dir:
                self._output_dir = strip_extended_prefix(result.get('defaultOutputDir', ''))
            # Pick a sensible default target different from the source format
            src_fmt = result.get('format', '')
            if src_fmt == 'musicxml' and (not result.get('musicxmlBridgeReady')
                                           or not self._catalog.get('runtimeAvailable')):
                self._target_format = 'musicxml'
            elif src_fmt in ('mid', 'ustx') and not self._catalog.get('runtimeAvailable'):
                self._target_format = src_fmt
            elif src_fmt == 'svip3' and self._target_format not in ('mid', 'ustx'):
                self._target_format = 'mid'
            elif src_fmt == self._target_format:
                if src_fmt == 'acep':
                    self._target_format = 'ufdata'
                elif src_fmt == 'ustx':
                    self._target_format = 'svp'
                else:
                    self._target_format = 'ustx'
            elif src_fmt == 'acep':
                self._target_format = 'ufdata'
            if for_ace:
                eligible = bool(
                    self._selected_tracks
                    and src_fmt != 'svip3'
                    and (src_fmt != 'musicxml' or result.get('musicxmlBridgeReady'))
                    and (src_fmt == 'ufdata' or self._catalog.get('runtimeAvailable'))
                )
                if eligible:
                    self._pitch_mode = 'keep'
                    self._ace_open = True
                else:
                    self._say('当前工程暂不支持直接发送到 ACE Studio。', error=True)
                    return
            self._say(f"已载入 {result['fileName']}（{result['formatShort']} · {result['totalNotes']} 个音符）")

        self.worker.start('project-convert-inspect', work, finish, route='project_convert')

    @Slot()
    def clearSource(self):
        if self.worker.kind:
            return
        self._inspection = None
        self._copy_source = ''
        self._selected_tracks = []
        self._ace_plan = None
        self._ace_open = False
        self._ace_sent = False
        if not self._custom_output_dir:
            self._output_dir = ''
        self._receipt = None
        self._notice = ''
        self._error = False
        self.changed.emit()

    @Slot(int)
    def toggleVocalTrack(self, vocal_index: int):
        if self.worker.kind or not self._inspection:
            return
        valid = {
            int(t['vocalIndex']) for t in self._inspection.get('tracks', [])
            if t.get('kind') == 'vocal' and t.get('vocalIndex') is not None
        }
        if vocal_index not in valid:
            return
        if vocal_index in self._selected_tracks:
            self._selected_tracks = [i for i in self._selected_tracks if i != vocal_index]
        else:
            self._selected_tracks = sorted([*self._selected_tracks, vocal_index])
        self._receipt = None
        self.changed.emit()

    @Slot()
    def selectAllVocals(self):
        if self.worker.kind or not self._inspection:
            return
        self._selected_tracks = sorted(
            int(t['vocalIndex']) for t in self._inspection.get('tracks', [])
            if t.get('kind') == 'vocal' and t.get('vocalIndex') is not None
        )
        self._receipt = None
        self.changed.emit()

    @Slot()
    def selectLeadOnly(self):
        if self.worker.kind or not self._inspection:
            return
        vocals = [
            t for t in self._inspection.get('tracks', [])
            if t.get('kind') == 'vocal' and t.get('vocalIndex') is not None
        ]
        if vocals:
            best = max(vocals, key=lambda t: t.get('noteCount', 0))
            self._selected_tracks = [int(best['vocalIndex'])]
            self._receipt = None
            self.changed.emit()

    @Slot(str)
    def setTargetFormat(self, fmt: str):
        if self.worker.kind:
            return
        spec = _svc.SPECS_BY_ID.get(fmt)
        if spec and spec.can_write and fmt != self._target_format:
            self._target_format = fmt
            self._receipt = None
            self.changed.emit()

    @Slot('QVariant')
    def setOutputDir(self, path_or_url):
        if self.worker.kind:
            return
        local = _local_path(path_or_url)
        if local:
            self._output_dir = strip_extended_prefix(Path(local).expanduser().resolve())
            self._custom_output_dir = True
            self._receipt = None
            self.changed.emit()

    @Slot(str)
    def setPitchMode(self, mode: str):
        if self.worker.kind or mode not in ('keep', 'strip'):
            return
        if self._pitch_mode != mode:
            self._pitch_mode = mode
            self._receipt = None
            self.changed.emit()

    @Slot(str)
    def setLyricMode(self, mode: str):
        if self.worker.kind or mode not in ('adapt', 'raw'):
            return
        if self._lyric_mode != mode:
            self._lyric_mode = mode
            self._receipt = None
            self.changed.emit()

    @Slot(bool)
    def setIncludeInstrumental(self, enabled: bool):
        if self.worker.kind:
            return
        value = bool(enabled)
        if self._include_instrumental != value:
            self._include_instrumental = value
            self._receipt = None
            self.changed.emit()

    @Slot(bool)
    def setSplitTracks(self, enabled: bool):
        if self.worker.kind:
            return
        value = bool(enabled)
        if self._split_tracks != value:
            self._split_tracks = value
            self._receipt = None
            self.changed.emit()

    @Slot(bool)
    def setExportLyrics(self, enabled):
        if not self.worker.kind:
            self._export_lyrics = bool(enabled)
            self.changed.emit()

    @Slot()
    def returnToWorkspace(self):
        self.parent().returnFromConversion()

    @Slot()
    def saveOriginalCopy(self):
        if self._closed or self.worker.kind or not self._copy_source:
            return
        path = self._copy_source
        self._receipt = None

        def work(stop, send):
            send('正在核对原样副本…')
            return _svc.save_project_copy(path, cancel=stop.is_set)

        def finish(result, error):
            if error is not None:
                self._say(error, error=True)
                return
            self._receipt = result
            self._say('已在源目录保存原样副本。')

        self.worker.start('project-convert-original-copy', work, finish, route='project_convert')

    @Slot()
    def openAce(self):
        if self.worker.kind or self._closed or not self.view['aceEligible']:
            return
        self._ace_plan = None
        self._ace_open, self._ace_sent = True, False
        self._say('')

    @Slot()
    def closeAce(self):
        if not self.worker.kind:
            self._ace_open = False
            self._ace_plan = None
            self.changed.emit()

    @Slot(bool)
    def checkAce(self, launch):
        if self.worker.kind or self._closed or not self._ace_open or not self._inspection:
            return
        self._ace_plan = None
        path = self._inspection['path']
        options = self._current_options()
        self._say(tr('正在连接 ACE Studio…'))

        def work(stop, send):
            if launch:
                ace_bridge.launch(stop.is_set)
            return ace_bridge.prepare(path, options['selected_tracks'], options['pitch_mode'] == 'keep',
                                      options['lyric_mode'], stop.is_set, send)

        def finish(result, error):
            if error:
                self._say(error, error=True)
                return
            self._ace_plan = result
            tracks = result['doc']['project']['tracks']
            summary = tr('将新增 {0} 条人声轨，共 {1} 个音符，其中 {2} 轨含音高线。',
                         len(tracks), sum(len(t['notes']) for t in tracks), result['voiced'])
            name = result['identity'][-1]
            self._say((str(name) + '\n' if name else '') + summary)

        self.worker.start('ace-check', work, finish, self._say, route='project_convert')

    @Slot(bool, bool, str)
    def sendAce(self, tempo, meter, position):
        if self.worker.kind or self._closed or not self._ace_open or self._ace_plan is None:
            return
        plan, self._ace_plan = self._ace_plan, None
        self._say(tr('正在连接 ACE Studio…'))

        def work(stop, send):
            return ace_bridge.send(plan, tempo=tempo, meter=meter, position=position,
                                   cancelled=stop.is_set, progress=send)

        def finish(result, error):
            if error:
                self._say(error, error=True)
                return
            self._ace_sent = True
            self._say(tr('已导入 {0} 条人声轨，提交 {1} 个音高锚点。请在 ACE Studio 中核对并保存。',
                         len(result['clips']), result['points']))

        self.worker.start('ace-send', work, finish, self._say, route='project_convert')

    @Slot()
    def startConvert(self):
        if self._closed or self.worker.kind or not self._inspection:
            return
        if not self._selected_tracks and not self._inspection.get('format') == self._target_format == 'musicxml':
            self._say('请至少勾选 1 条人声轨再开始转换。', error=True)
            return
        snapshot = dict(self._inspection)
        target = self._target_format
        out_dir = self._output_dir or snapshot.get('defaultOutputDir') or ''
        options = self._current_options()
        extra_lyrics = self._export_lyrics
        self._receipt = None

        def work(stop, send):
            send(f'正在转换为 {_svc.SPECS_BY_ID[target].short_label}…')
            result = _svc.convert_project_file(
                snapshot['path'],
                target,
                out_dir,
                options,
                inspection=snapshot,
                cancel=stop.is_set,
            )

            if extra_lyrics:
                for fmt in ('lrc', 'srt'):
                    if fmt == target or stop.is_set():
                        continue
                    try:
                        lyrics = _svc.convert_project_file(snapshot['path'], fmt, out_dir, options,
                                                           inspection=snapshot, cancel=stop.is_set)
                    except InterruptedError:
                        break
                    except (OSError, ValueError, RuntimeError):
                        result.setdefault('warnings', []).append(f'{fmt.upper()} 歌词没有导出。请检查工程是否含歌词后重试。')
                    else:
                        result['outputs'].extend(lyrics.get('outputs', ()))
            return result

        def finish(result, error):
            if error is not None:
                self._say(error, error=True)
                return
            self._receipt = result
            self._say('已生成转换文件，请查看回读与格式限制。')

        self.worker.start('project-convert-run', work, finish, route='project_convert')

    @Slot()
    def cancel(self):
        self.worker.cancel()

    @Slot(str)
    def openFolder(self, path_str: str):
        clean = strip_extended_prefix(path_str)
        p = Path(clean) if clean else None
        if p is None:
            return
        folder = p if p.is_dir() else p.parent
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(folder)))

    @Slot(str)
    def revealFile(self, path_str):
        import os
        import subprocess
        path = Path(strip_extended_prefix(path_str))
        if path.is_file() and os.name == 'nt':
            try:
                subprocess.Popen(['explorer.exe', '/select,', str(path)])
                return
            except OSError:
                pass
        self.openFolder(path_str)

    @Slot(str)
    def sendToTuning(self, path_str: str):
        clean = strip_extended_prefix(path_str)
        if clean and Path(clean).is_file():
            self.tuningHandoffRequested.emit(clean)

    @Slot(str)
    def sendToChorusScore(self, path_str: str):
        clean = strip_extended_prefix(path_str)
        if clean and Path(clean).is_file():
            self.chorusScoreHandoffRequested.emit(clean)

    @Slot(str, result=bool)
    def linkToCurrentSong(self, path_str: str):
        clean = strip_extended_prefix(path_str)
        if not clean or not Path(clean).is_file():
            return False
        bridge = self.parent()
        songs = getattr(bridge, 'songs', None)
        current = songs.current if songs is not None else {}
        job_id = str(current.get('id') or '')
        if not job_id:
            if hasattr(bridge, 'pushToast'):
                bridge.pushToast('请先在左上角选择一首歌曲，再关联转换产物。', 'warning')
            return False
        resolved = Path(clean).resolve()
        if not songs.linkFiles([QUrl.fromLocalFile(strip_extended_prefix(resolved))]):
            return False
        if hasattr(bridge, 'pushToast'):
            bridge.pushToast(f'已关联到当前歌曲：{resolved.name}', 'success')
        return True

    def close(self, timeout=SHUTDOWN_TIMEOUT):
        if self._closed:
            return
        self._closed = True
        self.worker.close(timeout=max(0.0, float(timeout)))
