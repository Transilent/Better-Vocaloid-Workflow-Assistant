"""QuickMixdown track, EQ, loudness match, seek/loop playback, studio controls, and waveform alignment."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from vwa.mixdown import mixdown_export
from vwa.mixdown import mixdown_handoff_service as _handoff_svc
from vwa.mixdown.mixdown_nodes import PEAK_CEILING_DBFS
from vwa.mixdown.mixdown_workspace_state import (
    GR_HISTORY_BUCKET_MS,
    MixdownWorkspaceState,
    ease_spectrum_display,
    empty_gr_history,
    eq_curve,
    meters_from_telemetry,
    reverb_curve_from_telemetry,
    spectrum_from_telemetry,
    telemetry_identity,
    update_gr_history,
)
from vwa.app.vwa_paths import strip_extended_prefix
def _local_url(value: Any) -> Path:
    if isinstance(value, QUrl):
        if not value.isLocalFile():
            raise ValueError('请选择本机文件。')
        text = value.toLocalFile()
    else:
        text = str(value or '')
    if not text.strip():
        raise ValueError('文件路径为空。')
    return Path(text).expanduser().resolve()


class QuickMixdownControlsMixin:
    """Vertical controller slice extracted from quick_mixdown.py."""

    @Slot(str, QUrl)
    def chooseSource(self, track_id, url):
        if not self._ensure_entered():
            return
        try:
            path = _local_url(url)
            with self._lock:
                if self._active_kind in ('mixdown-register',):
                    raise ValueError('正在写入任务登记，暂时不能更换输入。')
                self._state.set_source(track_id, path)
                self._state.message = '已选择本地音轨；文件保持原位且只读。'
            self._invalidate_edited_source()
            self._refresh_alignment()
            self._after_render_change()
        except Exception as error:
            self._notice(error)

    @Slot(str)
    def clearSource(self, track_id):
        if not self._ensure_entered():
            return
        try:
            with self._lock:
                self._state.clear_source(track_id)
                self._state.message = '已移除该路音轨，不会删除原文件。'
            if self._preview is not None:
                self._preview.release()
            self._clear_hotspots()
            self._refresh_alignment()
            self._after_render_change()
        except Exception as error:
            self._notice(error)

    @Slot()
    def addTrack(self):
        if not self._ensure_entered():
            return
        try:
            with self._lock:
                identifier = self._state.add_vocal()
                self._state.message = '已增加一路空歌声轨；选择 WAV 后才参与混音。'
            self._recompute_and_emit()
            return identifier
        except Exception as error:
            self._notice(error)
            return ''

    @Slot(str)
    def removeTrack(self, track_id):
        if not self._ensure_entered():
            return
        try:
            with self._lock:
                old_has_media = self._state.has_media()
                self._state.remove_vocal(track_id)
                self._state.message = '已移除该歌声通道。'
            if self._preview is not None and old_has_media and not self._state.has_media():
                self._preview.release()
                self._clear_hotspots()
            else:
                self._invalidate_edited_source()
            self._refresh_alignment()
            self._after_render_change()
        except Exception as error:
            self._notice(error)

    @Slot(str, str, 'QVariant')
    def setTrack(self, track_id, key, value):
        if not self._ensure_entered():
            return
        try:
            live = key in ('gain', 'pan', 'offset', 'deess_strength')
            with self._lock:
                track = self._state._find_track(track_id)
                previous = track.get(key)
                self._state.set_track(track_id, key, value)
                if track.get(key) == previous:
                    return
                if not (live and self._state.loading):
                    self._state.message = '通道参数已更新。'
            self._after_render_change(live_track=track if live else None)
        except Exception as error:
            self._notice(error)

    def _reduction_index(self, track_id=None):
        target = self._listen_reduction if track_id is None else track_id
        if not target:
            return None
        vocals = self._state.active_vocals()
        backing = self._state.instrumental()
        solo = (backing['path'] and backing['solo']) or any(row['solo'] for row in vocals)
        return next((index for index, row in enumerate(vocals)
                     if row['id'] == target and row['deess_enabled'] and row['deess_strength'] > 0.0
                     and not row['muted'] and (not solo or row['solo'])), None)

    @Slot(str, bool)
    def setReductionListen(self, track_id, enabled):
        if not self._ensure_entered() or self._preview is None:
            return
        with self._lock:
            if enabled:
                if (not self._view.get('canPlay') or self._reduction_index(track_id) is None):
                    self._notice('请先启用并试听这路歌声的柔化齿音。')
                    return
                self._listen_reduction = track_id
                self._state.set_selection('B')
                self._preview.select('after')
            elif track_id == self._listen_reduction:
                self._listen_reduction = ''
            else:
                return
            self._preview.dirty = True

        if enabled:
            self._claim_audio()
        self._schedule_preview(0)
        self._recompute_and_emit()

    def _match_signature(self):
        return self._state.render_fingerprint(), self._state.preview_range_ms(duration_ms=0)

    def _clear_match(self, status='off'):
        active = self._match['status'] == 'ready'
        self._match = {'status': status}
        self._match_key = None
        self._match_lane.cancel()
        if active:
            self._schedule_preview(0)

    def _invalidate_match(self):
        if self._match_key is not None and self._match_signature() != self._match_key:
            self._clear_match('stale')
            return True
        return False

    @Slot()
    def toggleLoudnessMatch(self):
        if not self._ensure_entered():
            return
        try:
            with self._lock:
                if self._match['status'] in ('ready', 'measuring'):
                    self._clear_match()
                elif self._view.get('canMatchLoudness'):
                    self._start_loudness_match()
            self._recompute_and_emit()
        except (OSError, ValueError, TypeError) as error:
            self._notice(error)

    def _start_loudness_match(self):
        key = self._match_signature()
        if self._match_cache and self._match_cache[0] == key:
            self._match_key, self._match = self._match_cache
            self._schedule_preview(0)
            return
        cache_dir, dll = self._cache_dir, self._native_dll
        output = Path(cache_dir) / 'level-match-unused.wav'
        a = self._state.request(output, bypass_processing=True)
        b = self._state.request(output)
        self._match_key = key
        self._match = {'status': 'measuring'}

        def work(stop, _send):
            return mixdown_export.compare_once(a, b, key[1], cache_dir, stop.is_set)

        def finish(result, error):
            if self._closed:
                return
            with self._lock:
                if self._match_key == key:
                    if self._match_signature() != key:
                        self._match = {'status': 'stale'}
                        self._match_key = None
                    elif error is not None:
                        self._match = {'status': 'unavailable', 'reason': str(error)[-1200:]}
                    else:
                        self._match = result
                        if result['status'] == 'ready':
                            self._match_cache = key, result
                            self._schedule_preview(0)
            self._recompute_and_emit()

        if not self._match_lane.start('mixdown-level-match', work, finish, label='正在测量当前选段的 A/B 响度…'):
            self._match = {'status': 'off'}
            self._match_key = None

    @Slot(float)
    def setTargetLoudness(self, target):
        if target not in (-14., -16.) or not self._ensure_entered():
            return
        self._state.target_lufs = target
        self._recompute_and_emit()

    @Slot(str, 'QVariant')
    def setOption(self, name, value):
        if not self._ensure_entered():
            return
        try:
            folded_name = str(name).replace('_', '').replace('-', '').casefold()
            with self._lock:
                changed, label = self._state.set_option(name, value)
                if folded_name in ('mastergain', 'volume'):
                    if self._player is not None:
                        self._player.set_volume(self._monitor_volume(self._state.master_gain))
                    self._state.message = '{0}已更新为 {1:g} dB；该值用于试听输出。'.format(
                        label, self._state.master_gain)
                    self._recompute_and_emit()
                    return
                if folded_name in ('limiterenabled', 'limiterceiling'):
                    self._state.message = '最终安全限制器固定为 {0:g} dBFS。'.format(
                        float(PEAK_CEILING_DBFS))
                    self._recompute_and_emit()
                    return
                self._state.message = '{0}已更新。'.format(label)
            if changed:
                self._after_render_change()
            else:
                self._recompute_and_emit()
        except Exception as error:
            self._notice(error)

    @Slot(int, str, 'QVariant')
    def setBand(self, index, key, value):
        if not self._ensure_entered():
            return
        try:
            with self._lock:
                self._state.set_band(index, key, value)
                self._state.message = 'EQ 参数已更新。'
            self._after_render_change()
        except Exception as error:
            self._notice(error)

    @Slot(int, float, float)
    def moveBand(self, index, frequency_hz, gain_db):
        if not self._ensure_entered():
            return
        try:
            with self._lock:
                self._state.move_band(index, frequency_hz, gain_db)
                self._state.message = 'EQ 控制点已移动。'
            self._after_render_change(during_drag=True)
        except Exception as error:
            self._notice(error)

    @Slot(int)
    def resetBand(self, index):
        if not self._ensure_entered():
            return
        try:
            with self._lock:
                self._state.reset_band(index)
                self._state.message = '此 EQ 频段已恢复默认。'
            self._after_render_change()
        except Exception as error:
            self._notice(error)

    @Slot(str)
    def setAnalysis(self, value):
        try:
            with self._lock:
                self._state.set_analysis(value)
            if self._state.analysis == 'eq':
                self._publish_spectrum()
            self._refresh_alignment()
            self._recompute_and_emit()
        except Exception as error:
            self._notice(error)

    @Slot(bool)
    def setExpanded(self, value):
        with self._lock:
            self._state.set_expanded(value)
        self._recompute_and_emit()

    @Slot(int)
    def selectEqBand(self, index):
        with self._lock:
            changed = self._state.select_eq_band(index)
        if changed:
            self._recompute_and_emit()

    @Slot(str)
    def selectMix(self, value):
        if not self._ensure_entered():
            return
        try:
            with self._lock:
                self._state.set_selection(value)
                selection = self._state.selection
                can_audition = bool(self._support_ready and self._player is not None
                                    and self._player.available and self._state.has_media())
            if self._preview is not None:
                if self._listen_reduction:
                    self._listen_reduction = ''
                    self._preview.dirty = True
                self._preview.select('before' if selection == 'A' else 'after')
            if can_audition:
                self._claim_audio()
            self._recompute_and_emit()
        except Exception as error:
            self._notice(error)

    @Slot()
    def togglePlay(self):
        if not self._ensure_entered():
            return
        if not self._support_ready:
            self._notice('连续试听组件尚未就绪。')
            return
        if self._player is not None and not self._player.available:
            self._notice('连续试听原生输出组件缺失。')
            return
        try:
            with self._lock:
                valid = self._state.has_media()
            if not valid:
                raise ValueError('请先选择歌声和伴奏。')
            if self._preview is not None and self._preview.play_intent:
                self._preview.set_playing(False)
                self._recompute_and_emit()
            else:
                self._claim_audio()
        except Exception as error:
            self._notice(error)

    def cancel_background_preview(self):
        if self._preview is not None:
            self._preview_timer.stop()
            self._preview.release()
            self._recompute_and_emit()

    @Slot()
    def beginSeek(self):
        if not self._ensure_entered():
            return
        if self._preview is not None:
            self._preview.begin_seek()

    @Slot(float)
    def commitSeek(self, position):
        if not self._ensure_entered():
            return
        try:
            if self._preview is None or self._player is None or not self._player.ready or self._source_edit_pending:
                raise ValueError('连续试听尚未就绪。')
            if self._preview.commit_seek(position):
                self._recompute_and_emit()
            else:
                self._notice('定位未完成，请重试。')
        except Exception as error:
            if self._preview is not None:
                self._preview.dragging = False
            self._notice(error)

    @Slot()
    def cancelSeek(self):
        """Drop a local drag gesture without pausing or releasing the session."""
        if self._preview is None:
            return
        self._preview.dragging = False
        self._recompute_and_emit()

    @Slot(float, float)
    def setPreviewRange(self, start, duration):
        if not self._ensure_entered():
            return False
        with self._lock:
            changed = self._state.set_preview_range(start, duration)
            self._invalidate_match()
            loop_range = self._preview_loop_range_ms()
        if self._player is not None:
            self._player.set_loop_range(*loop_range)
        if changed and self._preview is not None and self._player is not None and self._player.ready:
            self._preview.commit_seek(loop_range[0])
        self._recompute_and_emit()
        return changed

    @Slot(bool)
    def setLoop(self, enabled):
        if not self._ensure_entered():
            return
        with self._lock:
            self._state.set_loop(enabled)
            loop_range = self._preview_loop_range_ms()
        if self._player is not None:
            self._player.set_loop(bool(enabled))
            if enabled:
                self._player.set_loop_range(*loop_range)
                position = self._player.position()
                if self._preview is not None and self._player.ready and not (
                        loop_range[0] <= position < loop_range[1]):
                    self._preview.commit_seek(loop_range[0])
            else:
                self._player.set_loop_range(0, 0)
        self._recompute_and_emit()

    @Slot(QUrl)
    def chooseOutput(self, url):
        if not self._ensure_entered():
            return
        try:
            path = _local_url(url)
            with self._lock:
                self._state.set_output(path)
                self._state.message = ('导出目标：' + str(path))
            self._recompute_and_emit()
        except Exception as error:
            self._notice(error)

    @staticmethod
    def _build_export_receipt(report, context, source_rows, task_artifacts):
        return _handoff_svc.build_export_receipt(report, context, source_rows, task_artifacts)

    @Slot(str)
    def selectStudioTrack(self, identifier):
        if identifier != self._studio_id:
            self._studio_id = identifier
            self._sync_studio_eq()
            self._refresh_studio_reverb()
            self.reverbCurveChanged.emit()

    @Slot(str)
    def resetStudioClip(self, identifier):
        self._studio_clips.discard(identifier)
        for row in self._meters.get('lanes', []):
            if row['id'] == identifier:
                row['clipped'] = False
        self.metersChanged.emit()

    @Slot(str, str, 'QVariant')
    def setStudioTrack(self, identity, key, value):
        try:
            self._state.set_track_effect(identity, key, value)
            self._after_render_change(during_drag=key not in ('bypass', 'compression', 'room'))
        except (OSError, ValueError, TypeError):
            self._notice('无法调整这条音轨的效果。')

    @Slot(str)
    def resetStudioTrack(self, identity):
        try:
            self._state.reset_track_mix(identity)
            self._after_render_change()
        except (OSError, ValueError, TypeError):
            self._notice('未能重置，请重新选择轨道。')

    @Slot('QVariantList', result='QVariantList')
    def studioEqCurve(self, bands):
        return eq_curve(bands, self._state.sample_rate) if bands else []

    @Slot(str, int, str, 'QVariant')
    def setStudioBand(self, identity, index, key, value):
        self._adjust_studio_band(identity, index, {key: value})

    @Slot(str, int, float, float)
    def moveStudioBand(self, identity, index, frequency, gain):
        self._adjust_studio_band(identity, index, {'freq_hz': frequency, 'gain_db': gain})

    @Slot(str, int)
    def resetStudioBand(self, identity, index):
        from vwa.mixdown.mixdown_workspace_state import default_bands
        if 0 <= index < 4:
            self._adjust_studio_band(identity, index, default_bands()[index])

    def _adjust_studio_band(self, identity, index, fields):
        try:
            track = self._state._find_track(identity)
            previous = track.get('fx', {}).get('bands')
            self._state.set_track_band(identity, index, fields)
            if previous != track['fx']['bands']:
                self._after_render_change(live_track=track)
        except (OSError, ValueError, TypeError):
            self._notice('未能调整此 EQ 频段。')

    @Slot(str, int)
    def startStudioEq(self, identity, choice):
        from vwa.mixdown.mixdown_workspace_state import default_bands
        choices = (
            [(70., 0.), (260., -2.5), (2800., 1.5), (8500., 2.)],
            [(70., 0.), (320., -1.), (2250., 2.5), (8500., .5)],
            [(50., 0.), (230., 1.6), (2200., -.7), (8200., -2.)],
        )
        if 0 <= choice < len(choices):
            try:
                for index, (hz, gain) in enumerate(choices[choice]):
                    self._state.set_track_band(identity, index, {**default_bands()[index], 'enabled': True,
                                                                'freq_hz': hz, 'gain_db': gain})
                self._after_render_change()
            except (OSError, ValueError, TypeError):
                self._notice('请选择一个可编辑的音轨。')

    @Slot()
    def toggleStudioBypass(self):
        selection = 'B' if self._state.selection == 'A' else 'A'
        self._state.set_selection(selection)
        if self._preview is not None:
            self._preview.select('before' if selection == 'A' else 'after')
            self._schedule_preview(0)
        self._recompute_and_emit()

    @Slot(result=QUrl)
    def suggestedStudioOutput(self):
        path = Path(self._state.output)
        if path.exists():
            number = 2
            while path.with_stem(f'{path.stem}-{number}').exists():
                number += 1
            path = path.with_stem(f'{path.stem}-{number}')
        return QUrl.fromLocalFile(strip_extended_prefix(path))

    @Slot(QUrl, int, bool)
    def exportStudioMix(self, url, bits, keep):
        if bits not in (16, 24) or self._active_kind:
            return
        try:
            self._state.set_output(_local_url(url))
        except (TypeError, ValueError, OSError):
            self._notice('请选择可以写入的新 WAV 路径。')
            return
        if not keep:
            for row in self._state.tracks:
                if row['solo']:
                    self._state.set_track(row['id'], 'solo', False)
            if self._state.selection == 'A':
                self.toggleStudioBypass()
            self._after_render_change()
        self.exportMix(current=keep, bits=bits)

    @Slot()
    def openStudioDelivery(self):
        if self._view.get('canRegister') and not self._view.get('canComposeVideo'):
            self._compose_after_register = True
            self.registerMix()
        else:
            self._compose_after_register = False
            self.composeVideo()

    @Slot(str)
    def applyStudioPreset(self, key):
        if key == 'custom' or not self._ensure_entered():
            return
        try:
            document, _ = self._resolve_preset(key)
        except ValueError as error:
            self._notice(error)
            return
        payload = document['payload']
        tracks = any(field in payload for field in ('track_template', 'vocal_deess', 'track_fx'))
        if self.previewPreset(key, 'width' in payload, tracks):
            self.confirmPreset()

    @Slot()
    def openStudioPresetFolder(self):
        path = self._library.root
        try:
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(path)))
        except OSError:
            self._notice('无法打开混音预设目录。')

    @Slot(str)
    def alignStudioTrack(self, identifier):
        reference, source = (self._waveforms.get(key) for key in ('instrumental', identifier))
        if identifier == 'instrumental' or reference is None or source is None:
            self._notice('请先载入伴奏和人声，等波形显示后再对齐。')
            return
        initial = self._state.source_key()

        def work(stop, _send):
            import numpy as np
            from scipy.signal import correlate, correlation_lags

            def onset(wave):
                stride = max(1, round(12. / wave.step_ms))
                data = np.abs(np.asarray(wave.levels[0], dtype=np.float32).reshape(-1, 2)).max(axis=1)
                levels = data[::stride]
                motion = np.maximum(0., np.diff(levels, prepend=levels[0]))
                return motion[:7500], wave.step_ms * stride

            guide, step = onset(reference)
            track, other_step = onset(source)
            track = np.interp(np.arange(0, len(track) * other_step, step),
                              np.arange(len(track)) * other_step, track)
            if min(len(guide), len(track)) < 10 or stop.is_set():
                return None
            count = min(len(guide), len(track))
            left, right = guide[:count], track[:count]
            size = float(np.linalg.norm(left) * np.linalg.norm(right))
            if size <= 1e-7:
                return None
            scores = correlate(left, right, method='fft') / size
            offsets = correlation_lags(count, count) * step
            valid = np.abs(offsets) <= 500
            candidates = np.flatnonzero(valid)
            hit = candidates[np.argmax(scores[valid])]
            if scores[hit] < .20:
                return None
            return float(offsets[hit] / 1000.)

        def finish(value, error):
            if error is not None or value is None or self._state.source_key() != initial:
                self._notice('没有找到可靠的对齐位置，可以在波形上微调。')
            else:
                self.setTrack(identifier, 'offset', value)

        self._start_owned('mixdown-offset', work, finish)
