"""QuickChorus stem export, mixdown handoff, resident audio playback, seeking, and teardown."""

import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import os
import threading
from PySide6.QtCore import QTimer, QUrl, Slot
from PySide6.QtGui import QDesktopServices
from vwa.mixdown.audio_device_recovery import make_wasapi_output, resolve_audio_output_profile
from vwa.app.model_batch import safe_rmtree
from vwa.chorus.chorus_project import (VARIANTS,
                            number)
from vwa.chorus.chorus_review_service import _check, _meter
from vwa.app.common import DATA_ROOT
from vwa.formats.project_convert_compat import strip_extended_prefix
from vwa.ui.quick_work import SHUTDOWN_TIMEOUT, wait_for_lanes
_LOG = logging.getLogger(__name__)
def _path(value):
    if isinstance(value, QUrl):
        if not value.isLocalFile():
            raise ValueError('请选择本机文件。')
        value = value.toLocalFile()
    if not value:
        raise ValueError('请选择文件或目录。')
    return Path(str(value)).expanduser().resolve()


class QuickChorusPlaybackMixin:
    """Vertical controller slice extracted from quick_chorus.py."""

    @Slot(QUrl, bool)
    @Slot(QUrl, bool, bool)
    @Slot(QUrl, bool, bool, str)
    @Slot(QUrl, bool, bool, str, bool)
    @Slot(QUrl, bool, bool, str, bool, bool)
    def exportStems(self, folder, whole, include_mix=False, variant='', send_to_mixdown=False, balance_vocals=False, *, vocal_ids=None):
        try:
            path = _path(folder)
        except (OSError, ValueError) as error:
            self._say(error, error=True)
            return
        project = self.project
        variant = variant or ('processed' if project.edits else self._variant)
        if variant not in VARIANTS:
            self._say('请选择有效的导出版本。', error=True)
            return
        selection = (project.start, project.end) if whole else self._selection
        cache = self._cache_dir()

        def work(stop, send):
            from vwa.chorus.chorus_audio import export_delivery, prepare_mixdown_handoff

            check = lambda: _check(stop)
            destination, receipt = export_delivery(
                project, path, variant, selection, cache, check,
                lambda i, n, name: _meter(send, 'export', i, n, f'渲染分轨 · {name}'),
                include_mix=include_mix, balance_vocals=bool(balance_vocals), vocal_ids=vocal_ids)
            handoff = None
            if send_to_mixdown:
                handoff = prepare_mixdown_handoff(project, destination, receipt, selection, check,
                                                  merged_vocals=bool(include_mix))
            return destination, receipt, handoff

        def done(result):
            self._export, receipt, handoff = result
            exported_paths = [
                str(Path(row['path']).resolve()) for row in (receipt.get('tracks') or ())
                if isinstance(row, dict) and row.get('path') and Path(row['path']).is_file()
            ]
            if isinstance(receipt.get('vocal_mix'), dict) and receipt['vocal_mix'].get('path'):
                mix_path = str(Path(receipt['vocal_mix']['path']).resolve())
                if Path(mix_path).is_file() and mix_path not in exported_paths:
                    exported_paths.append(mix_path)
            songs = getattr(self.parent(), 'songs', None)
            if exported_paths and songs is not None and hasattr(songs, 'record_stage_output'):
                anchor = self._path or (self.project.tracks[0].path if self.project.tracks else exported_paths[0])
                songs.record_stage_output('chorus', {'last_export_paths': exported_paths}, source=anchor)
            suffix = '，含人声合轨' if 'vocal_mix' in receipt else ''
            bal_txt = '（已自动平衡响度）' if receipt.get('balance_vocals') else ''
            self._say(f"已导出 {len(receipt['tracks'])} 路同起点 WAV{suffix}{bal_txt}")
            if handoff is not None:
                if self._intent:
                    self._intent = False
                    if self._session:
                        self._session.pause()
                    self.changed.emit()
                self.mixdownHandoffReady.emit(handoff)

        self._start('export', '正在导出分轨', work, done)

    @Slot(bool, str, bool)
    @Slot(bool, str, bool, bool)
    def sendToMixdown(self, whole=True, variant='', merged_vocals=False, balance_vocals=True, *, vocal_ids=None):
        project = self.project
        if not any(track.role == 'vocal' for track in project.tracks):
            self._say('请先导入至少一条待处理人声轨。', error=True)
            return
        variant = variant or ('processed' if project.edits else self._variant)
        if variant not in VARIANTS:
            self._say('请选择有效的渲染版本。', error=True)
            return
        selection = (project.start, project.end) if whole else self._selection
        handoff_root = DATA_ROOT / 'cache' / 'chorus-mixdown'
        cache = self._cache_dir()

        def work(stop, send):
            from vwa.chorus.chorus_audio import export_mixdown_handoff

            return export_mixdown_handoff(
                project, handoff_root, variant, selection, cache, lambda: _check(stop),
                lambda i, n, name: _meter(send, 'export', i, n, f'准备送入混音 · {name}'),
                merged_vocals=bool(merged_vocals), balance_vocals=bool(balance_vocals), vocal_ids=vocal_ids)

        def done(payload):
            if self._intent:
                self._intent = False
                if self._session:
                    self._session.pause()
                self.changed.emit()
            self._export = Path(payload['folder'])
            self._say(f"已送入 {len(payload['vocals'])} 路人声到混音")
            self.mixdownHandoffReady.emit(payload)

        self._start('mixdown-handoff', '正在准备送入混音', work, done)

    @Slot()
    def openExport(self):
        if self._export:
            QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(str(self._export))))

    @Slot()
    def cancel(self):
        self.worker.cancel()
        if self.monitor_worker.kind:
            self._requested = None
            self._intent = False
            self.monitor_worker.cancel()
            self.changed.emit()

    def _cache_dir(self):
        if self._scratch is None:
            directory = DATA_ROOT / 'work'
            directory.mkdir(parents=True, exist_ok=True)
            self._scratch = TemporaryDirectory(dir=directory, prefix='chorus-', ignore_cleanup_errors=True)
        return Path(self._scratch.name)

    @Slot(str)
    def setVariant(self, variant):
        if variant in VARIANTS:
            self._variant, self._gain_audition = variant, ''
            self.changed.emit()
            if self._session or self._intent:
                self._request_audio()

    @Slot(bool)
    def setLoop(self, enabled):
        self._loop = bool(enabled)
        self.changed.emit()

    def _stop_for_audio_focus(self):
        self._requested = None
        self.monitor_worker.cancel()
        self.leave()

    def _claim_audio(self):
        def start():
            self._intent = True
            if self._session and not self._timer.isActive():
                self._timer.start()
            self._request_audio()
            self.changed.emit()

        if self._audio_focus is None:
            start()
        else:
            self._audio_focus.claim('chorus', start)

    @Slot()
    def leave(self):
        """Pause chorus playback and release WASAPI device when navigating away so audio pages never collide."""
        if self._closed:
            return
        if self._audio_focus is not None:
            self._audio_focus.cancel_request('chorus')
        saved_pos = self._position
        had_session = self._session is not None or self._intent
        self._stop_session()
        self._position = saved_pos
        if had_session:
            self.changed.emit()

    @Slot()
    def togglePlay(self):
        if self._intent:
            self._intent = False
            if self._session:
                self._session.pause()
            self.changed.emit()
            return
        if self.project.frames <= 0:
            return
        first, last = self._selection
        if self._loop and first < last and not (first - .25 <= self._position < last):
            self.seek(first)
        elif self._position >= self.project.end - 1 / self.project.rate:
            self.seek(self.project.start)
        self._last_nav_action = 'playhead'
        self._follow_position(self._position, lead_ratio=.18, edge_ratio=.92)
        self._claim_audio()

    def _set_position(self, position):
        if position != self._position:
            self._position = position
            self.positionChanged.emit()

    @Slot(float)
    def seek(self, seconds):
        target = max(self.project.start, min(number(seconds), self.project.end))
        self._last_nav_action = 'playhead'
        self._set_position(target)
        if self._follow_position(target, lead_ratio=.25, edge_ratio=1.0):
            self._publish_viewport()
        if self._session and self._session_geometry == self._geometry():
            self._seek_serial = self._session.seek(self._frame(target))

    def _frame(self, value):
        return max(0, min(self.project.frames, round(value * self.project.rate) - self.project.first_frame))

    def _geometry(self):
        project = self.project
        return project.first_frame, project.frames, project.rate

    def _request_audio(self):
        from vwa.chorus.chorus_audio import monitor_sources, render_key

        if self._closed or not self.project.frames:
            self._requested = None
            self._stop_session()
            return
        # Wave U2 (CM-1): transparently refresh externally modified sources before cache lookup/render.
        refresh = getattr(self, '_refresh_changed_sources', None)
        if callable(refresh):
            refresh(announce=True)
        project, variant, solo = self.project, self._variant, self._solo
        if self._gain_audition:
            solo = self._selected
            if self._gain_audition == 'suggested':
                from vwa.chorus.chorus_gain import apply_syllables

                project = apply_syllables(project, solo, self._syllables)
        midi_guide_track = None
        midi_guide_key = None
        if self._midi_audition and project.score and project.score.lanes:
            midi_guide_track = project.track(self._selected)
            if midi_guide_track is None or not midi_guide_track.score_lane:
                midi_guide_track = next((t for t in project.tracks if t.role == 'vocal' and t.score_lane), None)
            midi_guide_key = (
                'midi-guide', project.score.sha, project.score.offset,
                midi_guide_track.score_lane if midi_guide_track else project.score.lanes[0].id,
                midi_guide_track.score_octave if midi_guide_track else 0,
            )
        key = (render_key(project, variant, solo), midi_guide_key)
        self._requested = key
        if key in self._cache:
            try:
                for track in monitor_sources(project, solo):
                    track.check_source()
                self._cache.move_to_end(key)
                self._load_buffer(project, variant, key, self._cache[key])
            except (OSError, ValueError, RuntimeError) as error:
                self._audio_error(error)
            return
        if self._gain_audition and self._intent and self._session:
            # Hold the playhead during a cold A/B switch. The older buffer
            # could otherwise reach the phrase end before the new one arrives.
            self._session.pause()
        if self.monitor_worker.kind:
            # Cancel obsolete render immediately so the latest edit/A-B switch does not wait 5-15 s.
            self.monitor_worker.cancel()
            return

        def work(stop, send):
            import numpy as np
            from vwa.chorus.chorus_audio import MonitorBuffer, render_monitor, render_score_guide

            mix = render_monitor(project, variant, solo, DATA_ROOT / 'work', lambda: _check(stop),
                                 lambda i, n, name: _meter(send, 'render', i, n, f'准备试听 · {name}'))
            if midi_guide_key is not None:
                guide_pcm = render_score_guide(project, midi_guide_track)
                combined = mix.astype(np.float32, copy=True) + guide_pcm
                peak = float(np.max(np.abs(combined), initial=0.))
                if peak > .98:
                    combined *= .98 / peak
                combined.setflags(write=False)
                mix = combined
            return MonitorBuffer(mix)

        def finish(buffer, error):
            if self._closed:
                return
            if self._requested != key:
                if self._requested is not None:
                    self._request_audio()
                return
            if isinstance(error, InterruptedError):
                if self._intent and self._requested == key:
                    self._request_audio()
                else:
                    self._intent = False
                    self._say('已取消。')
                return
            if error is not None:
                self._audio_error(error)
                return
            self._cache[key] = buffer
            while len(self._cache) > 1 and (len(self._cache) > 4 or
                                            sum(item.audio.nbytes for item in self._cache.values()) > 190 * 1024**2):
                self._cache.popitem(last=False)
            try:
                self._load_buffer(project, variant, key, buffer)
            except (OSError, RuntimeError, ValueError) as error:
                self._audio_error(error)

        self.monitor_worker.start('chorus-monitor', work, finish, label='正在准备试听音频', route='chorus')

    def _load_buffer(self, project, variant, key, buffer):
        from vwa.chorus.chorus_audio import AuditionPCM
        from vwa.mixdown.mixdown_realtime_core import native_output_path
        from vwa.mixdown.mixdown_realtime_session import RealtimeAuditionSession

        if self._session and self._session_geometry != self._geometry():
            intent = self._intent
            self._stop_session()
            self._intent = intent
        if self._audio_focus is not None and not self._audio_focus.owns('chorus'):
            return
        if not self._session and self._intent:
            dll = native_output_path()
            if not dll:
                raise RuntimeError('缺少原生音频输出组件。')
            snapshot = AuditionPCM(project.rate, buffer.audio, self._frame(self._position))
            profile = resolve_audio_output_profile()
            self._session = RealtimeAuditionSession(
                snapshot, lambda: make_wasapi_output(dll, project.rate),
                block_frames=profile['block_frames'],
                silent=os.environ.get('VWA_REALTIME_SILENT_PROBE') == '1').start()
            self._session.set_volume(self._studio_amounts['volume'])
            self._session_geometry = self._geometry()
            self._timer.start()
        elif self._session and key != self._current_key:
            self._session.set_parameters({'pcm': buffer})
        if self._session and self._intent:
            self._session.play()
        self._active_variant, self._current_key = variant, key
        if self._error:
            self._notice, self._error = '', False
        self.changed.emit()

    def _audio_error(self, error):
        if self._session is None or self._active_variant == self._variant:
            self._stop_session()
        else:
            self._variant = self._active_variant
        self._say(error, error=True)

    def _clock(self):
        session = self._session
        if session is None:
            return
        snapshot = session.snapshot()
        if snapshot.get('error'):
            err = snapshot['error']
            if self._intent and self._reconnect_guard.should_attempt(err):
                self._reconnect_guard.mark_attempt()
                self._stop_session()
                self._intent = True
                self._say('音频设备变化，正在自动重连…')
                QTimer.singleShot(self._reconnect_guard.backoff_ms, self._request_audio)
                return
            self._stop_session()
            self._say(err, error=True)
            return
        if self._session_geometry != self._geometry():
            return
        native = snapshot.get('native')
        if not native:
            return
        if self._seek_serial is not None:
            seek = snapshot.get('last_seek') or {}
            if seek.get('seek_id') != self._seek_serial or seek.get('phase') == 'prepared':
                return
            self._seek_serial = None
        origin, frames, rate = self._session_geometry
        frame = min(frames, int(native.get('media_frame', 0)))
        self._set_position((origin + frame) / rate)
        if self._intent and self._follow_position(self._position, lead_ratio=.15, edge_ratio=.90):
            self._publish_viewport()
        if self._gain_audition and self._current_key != self._requested:
            return
        first, last = self._selection
        if self._intent and first < last and self._position >= last and (self._loop or self._gain_audition):
            if self._loop:
                self.seek(first)
            else:
                self.togglePlay()
        elif self._intent and snapshot['state'] == 'ended':
            self._intent = False
            self.changed.emit()

    def _stop_session(self, *, timeout=None):
        self._timer.stop()
        session, self._session = self._session, None
        self._intent = False
        self._seek_serial = None
        self._session_geometry = self._current_key = None
        self._active_variant = ''
        self._closing_sessions = [thread for thread in self._closing_sessions if thread.is_alive()]
        if session is not None:
            def close_old():
                try:
                    if timeout is not None:
                        session.close(timeout=max(0.0, float(timeout)))
                    else:
                        session.close()
                except TypeError:
                    session.close()
                except Exception as exc:
                    _LOG.debug('Chorus audio close ignored: %s', exc)

            thread = threading.Thread(target=close_old, name='vwa-chorus-session-close', daemon=True)
            self._closing_sessions.append(thread)
            thread.start()
        if timeout is not None and self._closing_sessions:
            deadline = monotonic() + max(0.0, float(timeout))
            for thread in list(self._closing_sessions):
                if thread.is_alive():
                    thread.join(timeout=max(0.0, deadline - monotonic()))
            self._closing_sessions = [thread for thread in self._closing_sessions if thread.is_alive()]

    def close(self, timeout=SHUTDOWN_TIMEOUT):
        if self._closed:
            return
        self._closed = True
        deadline = monotonic() + max(0.0, float(timeout))
        self._edit_publish.stop()
        self._viewport_publish.stop()
        self._viewport_settle.stop()
        lanes = (self.worker, self.monitor_worker)
        for lane in lanes:
            if not lane.is_closed:
                lane.begin_close()
        wait_for_lanes(lanes, max(0.0, deadline - monotonic()))
        self._stop_session(timeout=max(0.0, deadline - monotonic()))
        if self._scratch and not self._closing_sessions:
            safe_rmtree(self._scratch.name)
