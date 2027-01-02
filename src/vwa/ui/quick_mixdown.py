"""Resident Quick mixdown controller.

The QML page is a projection of this object.  One native realtime player lives
for the lifetime of the workspace, source and parameter edits are staged
separately from export, and export registration is an explicit transaction
against an already frozen render request.
"""
from __future__ import annotations

import logging, math
from pathlib import Path
import shutil, threading, time, uuid
from typing import Any

_LOG = logging.getLogger(__name__)

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot

from vwa.ui.quick_undo import QtUndoHistory
from vwa.mixdown import mixdown_export
from vwa.mixdown import mixdown_handoff_service as _handoff_svc
from vwa.mixdown.mixdown_preview_controller import MixdownPreviewController
from vwa.mixdown.mixdown_runtime import (
    MixdownCancelled,
    cached_optional_packages,
    child_python,
    component_manifest,
    optional_packages,
    worker_environment,
)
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
from vwa.state.preset_store import PresetStore
from vwa.app.common import DATA_ROOT
from vwa.app.i18n import tr
from vwa.ui.quick_list_model import VwaListModel
from vwa.ui.quick_work import WorkerLane


_METER_INTERVAL_SECONDS = .05
_LIVE_READING_TIMEOUT_SECONDS = .30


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


def _artifacts_list(value: Any) -> list[dict[str, Any]]:
    return _handoff_svc.artifacts_list(value)


from vwa.ui.quick_mixdown_controls import QuickMixdownControlsMixin
from vwa.ui.quick_mixdown_presets import QuickMixdownPresetsMixin

class QuickMixdown(QuickMixdownControlsMixin, QuickMixdownPresetsMixin, QObject):
    viewChanged = Signal()
    positionChanged = Signal()
    pendingSeekChanged = Signal()
    tracksChanged = Signal()
    trackIdsChanged = Signal()
    bandsChanged = Signal()
    eqCurveChanged = Signal()
    studioEqChanged = Signal()
    metersChanged = Signal()
    spectrumChanged = Signal()
    reverbCurveChanged = Signal()
    grHistoryChanged = Signal()
    presetsChanged = Signal()
    alignmentChanged = Signal()

    def __init__(self, parent, worker):
        super().__init__(parent)
        self._audio_focus = getattr(parent, 'audio_focus', None)
        self.audio_release_lane = WorkerLane(self, 'vwa-mixdown-audio-release')
        if self._audio_focus is not None:
            self._audio_focus.register('mixdown', self._stop_for_audio_focus)
        self._worker = worker
        self._closed = False
        self._shutdown_thread = None
        self._retiring_threads = []
        self._initialized = False
        self._lock = threading.RLock()
        self._active_kind = ''
        self._support_lane = WorkerLane(self, 'vwa-mixdown-support', journal=getattr(parent, 'journal', None))
        self._match_lane = WorkerLane(self, 'vwa-mixdown-level-match',
                                      journal=getattr(parent, 'journal', None))
        self._alignment_lane = WorkerLane(self, 'vwa-mixdown-waveform',
                                          journal=getattr(parent, 'journal', None))
        self._reverb_lane = WorkerLane(self, 'vwa-mixdown-room')
        self._metrics_lane = WorkerLane(self, 'vwa-mixdown-metrics')
        self._studio_id = ''
        self._studio_eq = {'bands': [], 'curve': []}
        self._studio_eq_rate = 0
        self._studio_reverb_key = None
        self._studio_reverb_curve = []
        self._waveforms = {}
        self._waveform_errors = {}
        self._alignment = {'status': 'empty', 'durations': {}, 'errors': {}}
        self._alignment_keys = {}
        self._alignment_inflight = {}
        self._state = MixdownWorkspaceState()
        self._match = {'status': 'off'}
        self._match_key = None
        self._match_cache = None
        self._listen_reduction = ''
        self._library = PresetStore()
        self._presets = []
        self._preset_meta = {}
        self._preset_plan = None
        self._preset_history = QtUndoHistory(1, parent=self)
        self._view = {}
        self._studio_clips = set()
        self._pending_seek_id = 0
        self._tracks = self._state.tracks
        self._track_model = VwaListModel(lambda row: row['id'], self)
        self._sync_track_model()
        self._bands = self._state.bands
        self._eq_basis = (self._state.eq_enabled, self._state.sample_rate)
        self._eq_curve = []
        self._meters = {
            'lanes': [{'id': row['id'], 'rms': None, 'peak': None} for row in self._tracks],
            'gr': None, 'gr_peak': None,
            'compressor_available': False, 'compressor_enabled': None,
            'limiter': None, 'limiter_peak': None,
            'limiter_available': False, 'limiter_enabled': None,
            'reverb': {
                'available': False, 'enabled': None,
                'send_rms': None, 'send_peak': None,
                'return_rms': None, 'return_peak': None, 'dry_rms': None,
                'wet_fraction': None, 'wet_to_dry': None, 'method': '', 'source': '',
                'edc_available': False, 'edc_measured': False, 'edc_reason': '',
            },
            'tail': None, 'source': '',
        }
        self._meters['lanes'].append({'id': 'master', 'rms': None, 'peak': None})
        self._spectrum = {'before': [], 'after': [], 'freqs': [], 'source': ''}
        self._reverb_curve = []
        self._gr_history = empty_gr_history()
        self._support_ready = False
        self._support = {
            'visible': False, 'ready': False, 'busy': False, 'canInstall': False,
            'state': 'idle', 'message': '进入混音页后将在本地检查混音组件。',
            'detail': '', 'installerAvailable': False, 'playerAvailable': False,
            'installLabel': '安装混音组件',
        }
        self._export_plan = None
        self._export_receipt = None
        self._export_metrics = {}
        self._previous_export_metrics = {}
        self._previous_export_path = ''
        self._export_metrics_diff = {}
        self._registered_mix_id = ''
        self._compose_after_register = False
        self._export_task_artifacts = []
        self._result_fingerprint = ''
        self._last_telemetry_identity = None
        self._source_edit_pending = False
        self._preview_last_activity_at = 0.0
        self._preview_cache_stamp = None
        self._last_telemetry_at = 0.0
        self._preview_open_started_at = 0.0
        self._last_meter_identity = None
        self._last_spectrum_window = None
        self._latest_spectrum = None
        self._last_spectrum_at = 0.0
        self._last_meter_at = 0.0
        self._last_reverb_key = None
        self._last_reverb_at = 0.0
        self._resume_position_ms = None
        self._resume_play_intent = False
        self._cache_dir = None
        self._player = None
        self._preview = None
        self._validated_preview_sources = None
        self._native_dll = None
        self._component_paths = None
        self._reconnect_guard = _handoff_svc.make_reconnect_guard()
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.timeout.connect(self._execute_device_reconnect)
        self._reconnect_callback = None
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(90)
        self._preview_timer.timeout.connect(self._refresh_preview)
        self._track_publish = QTimer(self, singleShot=True, interval=50)
        self._track_publish.timeout.connect(self.tracksChanged)
        self._render_settle = QTimer(self, singleShot=True, interval=150)
        self._render_settle.timeout.connect(self._refresh_freshness)
        self._studio_eq_publish = QTimer(self, singleShot=True)
        self._studio_eq_publish.timeout.connect(self._sync_studio_eq)
        self._eq_timer = QTimer(self)
        self._eq_timer.setSingleShot(True)
        self._eq_timer.setInterval(16)
        self._eq_timer.timeout.connect(self._emit_eq_curve)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(33)
        self._poll_timer.timeout.connect(self._poll_player)
        self._freshness_timer = QTimer(self)
        self._freshness_timer.setInterval(1000)
        self._freshness_timer.timeout.connect(self._refresh_freshness)

        self._worker.changed.connect(self._worker_changed)
        self._support_lane.changed.connect(self._worker_changed)
        self._preset_lane = WorkerLane(self, 'mixdown-presets')
        self._presets_pending = False
        self._refresh_component_paths()
        self._presets = [{'key': 'custom', 'label': '自定义', 'value': 'custom'}]
        self._preset_meta = {}
        QTimer.singleShot(0, self.refresh_presets)
        self._emit_eq_curve()
        with self._lock:
            self._view = self._recompute_view_locked()
            self._tracks = self._state.tracks
            self._bands = self._state.bands

    @Slot()
    def enter(self):
        """Initialize the resident session only on an explicit page/task entry."""
        if self._closed:
            return False
        if self._initialized:
            if not self._poll_timer.isActive():
                self._poll_timer.start()
            if not self._freshness_timer.isActive():
                self._freshness_timer.start()
            if not self._support_ready and not self._support_lane.kind:
                self._start_support_check()
            return True
        self._initialized = True
        cache_root = (DATA_ROOT / 'cache' / 'mixdown-preview').resolve()
        candidate = (cache_root / ('quick-' + uuid.uuid4().hex)).resolve()
        if not candidate.is_relative_to(cache_root):
            raise ValueError('混音缓存路径越界。')
        candidate.mkdir(parents=True, exist_ok=True)
        self._cache_dir = candidate
        self._refresh_component_paths()
        self._create_player()
        self._poll_timer.start()
        self._freshness_timer.start()
        self._recompute_and_emit()
        self._start_support_check()
        return True

    def _stop_for_audio_focus(self):
        self._preview_timer.stop()
        player = self._player
        if player is None:
            return True
        self._preview.release()
        self._player = self._preview = None
        self._resume_play_intent = False
        self._clear_hotspots()
        self._recompute_and_emit()

        def stop(_stop, _send):
            player.close(timeout=2.0)

        def released(_value, error):
            if error is None:
                if not self._closed:
                    self._create_player()
                    self._recompute_and_emit()
                self._audio_focus.release('mixdown')
            else:
                self._notice(error)

        self.audio_release_lane.start('mixdown-audio-release', stop, released)
        return False

    def _start_audio(self):
        if self._closed:
            return
        if self._player is None:
            self._create_player()
        if self._preview is not None:
            self._preview.set_playing(True)
            if self._preview.dirty or not self._player.ready:
                self._schedule_preview(0)
            self._recompute_and_emit()

    def _claim_audio(self):
        if self._audio_focus is None:
            self._start_audio()
        else:
            self._audio_focus.claim('mixdown', self._start_audio)

    @Slot()
    def leave(self):
        """Pause preview playback, cancel stale preview load, and idle 30Hz polling when navigating away."""
        if self._closed or not self._initialized:
            return
        if self._audio_focus is not None:
            self._audio_focus.cancel_request('mixdown')
        self._preview_timer.stop()
        changed = False
        if self._preview is not None:
            should_release = bool(
                self._view.get('loading')
                or (self._player is not None and getattr(self._player, 'loading', False))
            )
            if should_release:
                self._preview.release()
                self._preview.dirty = True
                changed = True
            elif self._preview.play_intent:
                self._preview.set_playing(False)
                changed = True
        self._poll_timer.stop()
        self._freshness_timer.stop()
        if changed:
            self._recompute_and_emit()

    @Slot()
    def clearTracks(self):
        """Release preview handles and clear all loaded mixdown tracks (used when idle jobs are deleted)."""
        if self._closed:
            return
        if self._audio_focus is not None:
            self._audio_focus.cancel_request('mixdown')
        self._preview_timer.stop()
        self._poll_timer.stop()
        self._freshness_timer.stop()
        for lane in (self._alignment_lane, self._match_lane, self._reverb_lane, self._metrics_lane):
            lane.cancel()
        if self._preview is not None:
            self._preview.release()
            self._preview.dirty = True
        with self._lock:
            self._state = MixdownWorkspaceState()
            self._waveforms.clear()
            self._waveform_errors.clear()
            self._alignment_keys.clear()
            self._alignment_inflight = {}
            self._alignment = {'status': 'empty', 'durations': {}, 'errors': {}}
            self._export_receipt = None
            self._export_metrics = {}
            self._previous_export_metrics = {}
            self._previous_export_path = ''
            self._export_metrics_diff = {}
            self._export_task_artifacts = []
            self._registered_mix_id = ''
            self._listen_reduction = ''
            self._result_fingerprint = ''
        self._clear_hotspots()
        self._recompute_and_emit()
        self.alignmentChanged.emit()

    def _ensure_entered(self):
        if not self._initialized:
            return self.enter()
        return not self._closed

    def _discard_cache_dir(self):
        cache = self._cache_dir
        if not cache:
            return
        try:
            candidate = Path(cache).resolve()
            root = (DATA_ROOT / 'cache' / 'mixdown-preview').resolve()
            if candidate.is_relative_to(root) and not candidate.is_symlink():
                shutil.rmtree(candidate, ignore_errors=True)
        except OSError:
            pass

    @Property('QVariantMap', notify=viewChanged)
    def view(self):
        return self._view

    @Property(int, notify=positionChanged)
    def position(self):
        return self._state.position

    @Property(int, notify=pendingSeekChanged)
    def pendingSeekId(self):
        return self._pending_seek_id

    @Property('QVariantList', notify=tracksChanged)
    def tracks(self):
        return self._tracks

    @Property(QObject, constant=True)
    def trackModel(self):
        return self._track_model

    def _sync_track_model(self):
        self._track_model.sync_rows(sorted(self._tracks, key=lambda row: row['id'] != 'instrumental'))

    @Property('QVariantMap', notify=alignmentChanged)
    def alignment(self):
        return self._alignment

    @Slot(float, float, result='QVariantMap')
    def alignmentWindow(self, start_ms, end_ms):
        if not (math.isfinite(start_ms) and math.isfinite(end_ms) and 0 <= start_ms < end_ms):
            return {}
        span = end_ms - start_ms
        segments = {}
        for track in self._tracks:
            identifier = track['id']
            waveform = self._waveforms.get(identifier)
            if waveform is not None:
                # A spare viewport lets the drag preview reveal hidden peaks
                # without Qt/Python calls in the pointer or playback hot path.
                guard = min(600000.0, span) if identifier != 'instrumental' else min(600000.0, span * .5)
                offset = track['offset'] * 1000.0
                segments[identifier] = waveform.window(start_ms, end_ms, offset, guard_ms=guard)
        return segments

    @Slot()
    def retryAlignment(self):
        self._waveform_errors.clear()
        self._refresh_alignment()

    def _refresh_alignment(self):
        if self._closed or self._state.analysis != 'align':
            return
        rows = self._state.source_rows()
        keys = {row['id']: (row['path'], row['bytes'], row['mtime_ns']) for row in rows}
        sources_changed = keys != self._alignment_keys
        if sources_changed:
            for identifier in self._alignment_keys:
                if keys.get(identifier) != self._alignment_keys[identifier]:
                    self._waveforms.pop(identifier, None)
                    self._waveform_errors.pop(identifier, None)
            self._alignment_keys = keys
        missing = [row for row in rows if row['id'] not in self._waveforms
                   and row['id'] not in self._waveform_errors]
        if self._alignment_lane.kind:
            if any(keys.get(identifier) != key for identifier, key in self._alignment_inflight.items()):
                self._alignment_lane.cancel()
        elif missing:
            requested = {row['id']: keys[row['id']] for row in missing}
            self._alignment_inflight = requested

            def finish(value, error):
                self._alignment_inflight = {}
                if self._closed:
                    return
                if not isinstance(error, MixdownCancelled):
                    waves, errors = value if error is None else ({}, dict.fromkeys(requested, str(error)))
                    for identifier, key in requested.items():
                        if key != self._alignment_keys.get(identifier):
                            continue
                        if identifier in waves:
                            self._waveforms[identifier] = waves[identifier]
                        else:
                            self._waveform_errors[identifier] = errors.get(identifier, '无法读取波形。')
                self._refresh_alignment()

            self._alignment_lane.start(
                'mixdown-waveform', lambda stop, _send: mixdown_export.waveforms_once(missing, stop.is_set),
                finish, label='正在读取音频波形…')
        status = ('empty' if not keys else 'loading' if missing else
                  'partial' if self._waveforms and self._waveform_errors else
                  'error' if self._waveform_errors else 'ready')
        view = {'status': status, 'durations': {k: w.duration_ms for k, w in self._waveforms.items()},
                'errors': dict(self._waveform_errors)}
        if view != self._alignment or sources_changed:
            self._alignment = view
            self.alignmentChanged.emit()

    @Property('QStringList', notify=trackIdsChanged)
    def trackIds(self):
        return [row['id'] for row in self._tracks]

    @Property('QVariantList', notify=bandsChanged)
    def bands(self):
        return self._bands

    @Property('QVariantList', notify=eqCurveChanged)
    def eqCurve(self):
        return self._eq_curve

    @Property('QVariantMap', notify=studioEqChanged)
    def studioEq(self):
        return self._studio_eq

    def _sync_studio_eq(self):
        track = next((row for row in self._tracks if row['id'] == self._studio_id), {})
        bands = track.get('fx', {}).get('bands', [])
        rate = self._state.sample_rate
        if bands != self._studio_eq['bands'] or rate != self._studio_eq_rate:
            self._studio_eq = {'bands': bands, 'curve': eq_curve(bands, rate) if bands else []}
            self._studio_eq_rate = rate
            self.studioEqChanged.emit()

    @Property('QVariantMap', notify=metersChanged)
    def meters(self):
        return self._meters

    @Property('QVariantMap', notify=grHistoryChanged)
    def grHistory(self):
        return self._gr_history

    @Property('QVariantMap', notify=spectrumChanged)
    def spectrum(self):
        return self._spectrum

    @Property('QVariantList', notify=reverbCurveChanged)
    def reverbCurve(self):
        return (self._studio_reverb_curve or self._reverb_curve) if self._studio_id else self._reverb_curve

    @Property('QVariantList', notify=presetsChanged)
    def presets(self):
        return self._presets

    @Property('QVariantMap', notify=viewChanged)
    def support(self):
        return self._support

    @Property(bool, notify=viewChanged)
    def supportVisible(self):
        return bool(self._support.get('visible'))

    @staticmethod
    def _monitor_volume(gain_db: Any) -> float:
        gain = max(-60.0, min(0.0, float(gain_db)))
        return 0.0 if gain <= -60.0 else min(100.0, 100.0 * (10.0 ** (gain / 20.0)))

    @Slot(QUrl)
    @Slot(QUrl, bool)
    def exportReaperProject(self, url, copy_stems=False):
        from vwa.mixdown.reaper_rpp import export_reaper_project

        if not url.isLocalFile():
            self._notice(tr('请选择本机文件。'))
            return
        with self._lock:
            params = {'vocals': [dict(row) for row in self._state.active_vocals()],
                      'instrumental': dict(self._state.instrumental())}
            rate = int(self._state.sample_rate)
            job = self._state.job or None
        path = url.toLocalFile()
        stem_mode = 'copy_dry_stems' if bool(copy_stems) else 'dry_relative'

        def work(stop, _send):
            if stop.is_set():
                raise InterruptedError
            bpm = _handoff_svc.resolve_job_bpm(job)
            return export_reaper_project(params, path, stem_mode=stem_mode, bpm=bpm, sample_rate=rate)

        def finish(report, error):
            if error is not None:
                message = tr('导出 REAPER 工程失败，请检查 WAV 分轨、偏移和保存位置。')
            else:
                songs = getattr(self.parent(), 'songs', None)
                if songs is not None:
                    songs.record_stage_output('mixdown', {'last_reaper_path': report['path']},
                                              job=job, source=report['path'])
                if report.get('stem_mode') == 'copy_dry_stems':
                    message = tr('已导出便携 REAPER 工程（含拷贝干声分轨），共 {0} 轨。',
                                 report['track_count'])
                else:
                    message = tr('已导出 REAPER 工程，共 {0} 轨，其中 {1} 轨使用相对路径。',
                                 report['track_count'], report['relative_count'])
            self._notice(message)
            if hasattr(self.parent(), 'pushToast'):
                self.parent().pushToast(message, 'warning' if error else 'info')

        if not self._start_owned('mixdown-reaper', work, finish):
            self._notice(tr('已有混音后台操作正在运行。'))

    def _notice(self, message: Any) -> None:
        with self._lock:
            self._state.message = str(message or '')[:1600]
        self._recompute_and_emit()

    def _refresh_component_paths(self):
        try:
            root, spec, installer = component_manifest()
            packages = optional_packages(root, spec) if root and spec else None
            self._component_paths = (root, spec, installer, packages)
            available = bool(installer and Path(installer).is_file())
            label = '安装混音组件'
            try:
                size = float(spec['wheel']['bytes']) / 1024.0 / 1024.0
                label += '（约 {0:.1f} MiB）'.format(size)
            except (KeyError, TypeError, ValueError):
                pass
            self._support.update(installerAvailable=available, installLabel=label)
            return self._component_paths
        except Exception as error:
            self._component_paths = (None, None, None, None)
            self._support.update(installerAvailable=False,
                                 message='混音组件探测失败：' + str(error))
            return self._component_paths

    def _create_player(self):
        try:
            from vwa.ui.quick_mixdown_player import QuickMixdownPlayer, native_output_path
            self._native_dll = native_output_path()
            if self._cache_dir is None:
                cache_root = (DATA_ROOT / 'cache' / 'mixdown-preview').resolve()
                self._cache_dir = (cache_root / ('quick-' + uuid.uuid4().hex)).resolve()
                self._cache_dir.mkdir(parents=True, exist_ok=True)
            root, spec, installer, packages = self._component_paths or (None, None, None, None)
            selected = packages or cached_optional_packages()
            options = {
                'python_executable': child_python(),
                'extra_paths': [selected] if selected else [],
                'environment': worker_environment(selected),
                'startup_timeout': 20.0,
                'shutdown_timeout': 2.0,
            }
            self._player = QuickMixdownPlayer(
                self._native_dll, cache_dir=self._cache_dir, parent=self,
                service_options=options,
            )
            self._player.available = bool(self._native_dll)
            self._preview = MixdownPreviewController(self._player)
            for name, slot in (('errorOccurred', self._player_error), ('prepared', self._player_prepared),
                               ('seekConfirmed', self._clear_hotspots), ('telemetryChanged', self._telemetry)):
                signal = getattr(self._player, name, None)
                if signal is not None:
                    signal.connect(slot)
            self._player.set_volume(self._monitor_volume(self._state.master_gain))
            self._support['playerAvailable'] = bool(self._native_dll)
            if not self._native_dll:
                self._state.message = '连续试听原生输出组件缺失；仍可检查组件并导出 WAV。'
        except Exception as error:
            self._player = None
            self._preview = None
            self._support['playerAvailable'] = False
            self._state.message = '连续试听初始化失败：' + str(error)

    def _retire_player_async(self, old):
        if old is None:
            return
        self._retiring_threads = [thread for thread in self._retiring_threads if thread.is_alive()]

        def dispose():
            try:
                old.close(timeout=2.0)
            except Exception as exc:
                _LOG.debug("old player close ignored: %s", exc)

        thread = threading.Thread(target=dispose, name='vwa-mixdown-retire', daemon=True)
        self._retiring_threads.append(thread)
        thread.start()

    def _replace_player(self):
        old = self._player
        if self._preview is not None:
            self._resume_position_ms = int(self._preview.position_ms)
            self._resume_play_intent = bool(self._preview.play_intent)
            try:
                self._preview.release()
            except Exception as exc:
                _LOG.debug("preview release before restart ignored: %s", exc)
        self._player = self._preview = None
        self._retire_player_async(old)
        self._create_player()
        if self._player is not None and self._resume_play_intent:
            self._player.set_play_intent(True)
        self._clear_hotspots()
        if self._state.has_media():
            self._schedule_preview(0)
        self._recompute_and_emit()

    def release_audio_output(self):
        """Release any open resident audio output immediately without auto-resuming."""
        if self._closed:
            return
        old = self._player
        if old is None:
            return
        if self._preview is not None:
            self._resume_position_ms = int(self._preview.position_ms)
            self._resume_play_intent = False
            try:
                self._preview.release()
            except Exception as exc:
                _LOG.debug("preview release on audio config change ignored: %s", exc)
        self._player = self._preview = None
        self._retire_player_async(old)
        self._create_player()
        self._clear_hotspots()
        self._recompute_and_emit()

    def _worker_changed(self):
        self._recompute_and_emit()

    def _start_owned(self, kind, work, finish, progress=None):
        with self._lock:
            if self._closed:
                return False
            if self._active_kind:
                return False
            self._active_kind = kind
            self._state.busy = True
        started = self._worker.start(
            kind,
            work,
            lambda value, error, kind=kind, finish=finish: self._finish_owned(
                kind, value, error, finish),
            progress=progress,
        )
        if not started:
            with self._lock:
                self._active_kind = ''
                self._state.busy = False
            self._recompute_and_emit()
            return False
        self._recompute_and_emit()
        return True

    def _finish_owned(self, kind, value, error, finish):
        try:
            if not self._closed:
                finish(value, error)
        finally:
            with self._lock:
                if self._active_kind == kind:
                    self._active_kind = ''
                self._state.busy = bool(self._active_kind)
                self._state.loading = bool(self._player and self._player.loading)
            self._recompute_and_emit()

    @property
    def support_lane(self):
        return self._support_lane

    def _start_support_check(self):
        if not self._initialized or self._closed or self._support_ready:
            return
        if self._support_lane.kind:
            return
        from vwa.mixdown.mixdown_native_core import mixdown_core_available
        native_ready = mixdown_core_available()
        self._support_ready = True
        self._support.update(
            ready=True, busy=False, visible=False, canInstall=False,
            state='ready',
            message='混音组件已就绪。',
            detail='' if native_ready else 'native-fallback-scipy',
        )
        with self._lock:
            if not self._state.message:
                self._state.message = self._support['message']
        if (self._state.has_media() and self._player is not None
                and not self._player.ready and not self._player.loading):
            self._schedule_preview(0)
        self._recompute_and_emit()

    def _clear_hotspots(self):
        with self._lock:
            previous = self._meters, self._spectrum, self._reverb_curve, self._gr_history
            counters = []
            for row in self._tracks:
                counters.append({'id': row['id'], 'rms': None, 'peak': None})
            counters.append({'id': 'master', 'rms': None, 'peak': None})
            self._meters = {
                'lanes': counters, 'gr': None, 'gr_peak': None,
                'compressor_available': False, 'compressor_enabled': None,
                'limiter': None, 'limiter_peak': None,
                'limiter_available': False, 'limiter_enabled': None,
                'reverb': {
                    'available': False, 'enabled': None,
                    'send_rms': None, 'send_peak': None,
                    'return_rms': None, 'return_peak': None, 'dry_rms': None,
                    'wet_fraction': None, 'wet_to_dry': None, 'method': '', 'source': '',
                    'edc_available': False, 'edc_measured': False, 'edc_reason': '',
                },
                'tail': None, 'source': '',
            }
            self._spectrum = {'before': [], 'after': [], 'freqs': [], 'source': ''}
            self._reverb_curve = []
            self._gr_history = empty_gr_history()
            self._last_telemetry_identity = None
            self._last_telemetry_at = 0.0
            self._last_meter_identity = None
            self._last_spectrum_window = None
            self._latest_spectrum = None
            self._last_spectrum_at = self._last_meter_at = 0.0
            self._last_reverb_key = None
        for old, new, signal in zip(previous, (self._meters, self._spectrum, self._reverb_curve, self._gr_history),
                                    (self.metersChanged, self.spectrumChanged, self.reverbCurveChanged, self.grHistoryChanged)):
            if old != new:
                signal.emit()

    def _recompute_view_locked(self):
        return _handoff_svc.recompute_view(
            self._state,
            player=self._player,
            preview=self._preview,
            support=self._support,
            support_ready=self._support_ready,
            support_probe_busy=bool(self._support_lane.kind),
            initialized=self._initialized,
            active_kind=self._active_kind,
            source_edit_pending=self._source_edit_pending,
            match_busy=bool(self._match_lane.kind),
            match_state=self._match,
            listen_reduction=self._listen_reduction,
            export_receipt=self._export_receipt,
            registered_mix_id=self._registered_mix_id,
            preset_plan=self._preset_plan,
            preset_undo=self._preset_history.can_undo,
            export_metrics=self._export_metrics,
            export_metrics_diff=self._export_metrics_diff,
        )

    def _recompute_and_emit(self):
        self._sync_position()
        with self._lock:
            view = self._recompute_view_locked()
            changed = view != self._view
            tracks, bands = self._state.tracks, self._state.bands
            ids_changed = [row['id'] for row in tracks] != self.trackIds
            tracks_changed, bands_changed = tracks != self._tracks, bands != self._bands
            eq_basis = (self._state.eq_enabled, self._state.sample_rate)
            eq_changed = bands_changed or eq_basis != self._eq_basis
            self._view = view
            self._tracks, self._bands, self._eq_basis = tracks, bands, eq_basis
        if tracks_changed:
            self._track_publish.stop()
            self._sync_track_model()
            self.tracksChanged.emit()
        if ids_changed:
            self.trackIdsChanged.emit()
        if bands_changed:
            self.bandsChanged.emit()
        if eq_changed and not self._eq_timer.isActive():
            self._eq_timer.start()
        if changed:
            self.viewChanged.emit()
        self._sync_studio_eq()
        self._refresh_studio_reverb()

    def _studio_reverb_config(self):
        if self._closed or self._state.analysis != 'reverb' or self._state.selection == 'A':
            return None
        track = next((row for row in self._tracks if row['id'] == self._studio_id), {})
        effect = track.get('fx', {})
        if not effect or track['bypass'] or effect['wet'] <= 0:
            return None
        return (*(effect[key] for key in ('room', 'decay', 'predelay', 'lowCut', 'highCut')),
                self._state.sample_rate)

    def _refresh_studio_reverb(self):
        config = self._studio_reverb_config()
        if config == self._studio_reverb_key or self._reverb_lane.kind:
            return
        self._studio_reverb_key = config
        if self._studio_reverb_curve:
            self._studio_reverb_curve = []
            self.reverbCurveChanged.emit()
        if config is None:
            return
        from vwa.mixdown.mixdown_bus import measure_track_reverb
        cache = self._cache_dir or DATA_ROOT / 'cache/mixdown-preview'

        def finish(value, error):
            if not self._closed and config == self._studio_reverb_config() and error is None:
                self._studio_reverb_curve = reverb_curve_from_telemetry({'reverb': {'kernel_edc': value}})
                self.reverbCurveChanged.emit()
            self._refresh_studio_reverb()

        self._reverb_lane.start('mixdown-room', lambda *_: measure_track_reverb(*config, cache), finish)

    def _preview_loop_range_ms(self, duration=None):
        total = (self._player.duration() if duration is None and self._player is not None
                 else self._state.duration if duration is None else duration)
        return self._state.preview_range_ms(total)

    def _invalidate_edited_source(self):
        if (self._preview is not None and self._preview.source_key is not None
                and self._preview.source_key != self._state.source_key()):
            self._source_edit_pending = True
            self._clear_hotspots()

    def _sync_position(self):
        position = self._preview.position_ms if self._preview is not None else 0
        if position != self._state.position:
            self._state.set_position(position)
            self.positionChanged.emit()
        pending = self._preview.pending_seek if self._preview is not None else None
        seek_id = pending['seek_id'] if pending and not self._source_edit_pending else 0
        if seek_id != self._pending_seek_id:
            self._pending_seek_id = seek_id
            self.pendingSeekChanged.emit()

    def _after_render_change(self, *, preset_name=None, keep_preset_undo=False, during_drag=False,
                             live_track=None):
        if not keep_preset_undo:
            self._preset_history.clear()
        if self._preview is not None:
            self._preview.dirty = True
        if live_track is not None:
            self._update_live_track(live_track)
            return
        self._render_settle.stop()
        with self._lock:
            self._invalidate_match()
            if self._reduction_index() is None:
                self._listen_reduction = ''
            self._state.preset_name = '自定义' if preset_name is None else str(preset_name)
            if self._state.result:
                self._state.result_stale = self._state.render_fingerprint() != self._result_fingerprint
        if not during_drag or not self._preview_timer.isActive():
            self._schedule_preview(delay=65 if during_drag else 90)
        self._recompute_and_emit()

    def _update_live_track(self, track):
        row = self._state._public_track(track)
        index = next(i for i, cached in enumerate(self._tracks) if cached['id'] == row['id'])
        self._tracks[index] = row
        self._sync_track_model()
        if row['id'] == self._studio_id and row['fx']['bands'] != self._studio_eq['bands']:
            self._studio_eq_publish.start()
        if not self._track_publish.isActive():
            self._track_publish.start()

        self._state.preset_name = '自定义'
        match_changed = self._invalidate_match()
        if self._state.result and (row['path'] or row['id'] == 'instrumental'):
            if not self._state.result_stale:
                self._state.result_stale = self._state.render_fingerprint() != self._result_fingerprint
            self._render_settle.start()
        if not self._preview_timer.isActive():
            self._schedule_preview(delay=65)

        view = {**self._view, 'message': self._state.message,
                'presetName': self._state.preset_name, 'canUndoPreset': False}
        if match_changed:
            view['loudnessMatch'] = self._match.copy()
        if self._state.result_stale:
            view.update(resultStale=True, canRegister=False, canComposeVideo=False, videoHandoffMode='')
        if view != self._view:
            self._view = view
            self.viewChanged.emit()

    def _refresh_freshness(self):
        with self._lock:
            match_changed = self._invalidate_match()
            if not self._state.result:
                changed = False
            else:
                fresh = self._state.render_fingerprint() == self._result_fingerprint
                output = (self._export_receipt or {}).get('output') or {}
                if fresh and 'mtime_ns' in output and 'bytes' in output:
                    try:
                        info = Path(self._state.result).stat()
                        fresh = (info.st_mtime_ns, info.st_size) == (output['mtime_ns'], output['bytes'])
                    except OSError:
                        fresh = False
                stale = not fresh
                changed = self._state.result_stale != stale
                self._state.result_stale = stale
        if changed or match_changed:
            self._recompute_and_emit()
        self._refresh_alignment()

    def _emit_eq_curve(self):
        try:
            with self._lock:
                curve = eq_curve(self._state.bands if self._state.eq_enabled else (),
                                 self._state.sample_rate)
            if curve != self._eq_curve:
                self._eq_curve = curve
                self.eqCurveChanged.emit()
        except Exception as error:
            self._notice('EQ 曲线计算失败：' + str(error))

    def _schedule_preview(self, delay=90):
        if self._closed:
            return
        self._preview_timer.start(max(0, int(delay)))

    def _refresh_preview(self):
        if self._closed or self._preview is None or self._player is None:
            return False
        focus = self._audio_focus
        if focus is not None and not focus.owns('mixdown'):
            if focus.owner is not None:
                return False
            focus.claim('mixdown')
        if not self._support_ready or not self._player.available:
            self._clear_hotspots()
            return False
        if self._player.failed and not self._preview.play_intent:
            return False
        try:
            with self._lock:
                if not self._state.has_media():
                    raise ValueError('请至少选择一路人声。')
                bypass = self._state.selection == 'A'
                output = Path(self._cache_dir) / 'live-unused.wav'
                sources = self._state.preview_sources()
                source_key = self._preview.source_key
                if source_key and not self._source_edit_pending and sources == self._validated_preview_sources:
                    request = self._state.preview_parameters(output, bypass_processing=bypass)
                else:
                    request = self._state.request(output, bypass_processing=bypass)
                    source_key = self._state.source_key()
                reduction_index = self._reduction_index() if not bypass else None
                if reduction_index is not None:
                    request['monitor_reduction_vocal'] = reduction_index
                elif self._match['status'] == 'ready':
                    request['monitor_trim_db'] = self._match['trim_db'][self._state.selection]
            duration = self._player.duration()
            loop_range = self._preview_loop_range_ms(duration) if self._state.loop else (0, 0)
            opening = (self._preview.source_key != source_key
                       or (not self._player.ready and not self._player.loading))
            start_ms = (self._resume_position_ms if self._resume_position_ms is not None
                        else self._preview.position_ms)
            if opening and self._state.loop:
                start_ms = loop_range[0]
            accepted = self._preview.refresh(
                request, source_key, start_ms=start_ms,
                loop_range=loop_range)
            if not accepted:
                return False
            self._validated_preview_sources = sources
            self._source_edit_pending = False
            self._resume_position_ms = None
            if opening:
                self._clear_hotspots()
            if not self._player.ready and opening:
                self._preview_open_started_at = time.monotonic()
                with self._lock:
                    if not self._active_kind:
                        self._state.message = '正在从常驻进程准备连续试听…'
                self._recompute_and_emit()
            return True
        except (OSError, ValueError, TypeError) as error:
            if not self._state.has_media():
                self._clear_hotspots()
            with self._lock:
                self._state.message = str(error)
            self._recompute_and_emit()
            return False

    def _player_prepared(self):
        self._preview_open_started_at = 0.0
        self._last_preview_problem = ''; self._reconnect_guard.reset()
        with self._lock:
            if self._state.message == '正在从常驻进程准备连续试听…':
                self._state.message = '连续试听已就绪；可切换 A/B 并试听整曲。'
            if self._player is not None:
                self._state.set_duration(self._player.duration())
        self._recompute_and_emit()

    def schedule_device_reconnect(self, message, *, was_playing=False, on_reconnected=None):
        if self._closed:
            return None
        if on_reconnected is not None:
            self._reconnect_callback = on_reconnected
        if self._reconnect_timer.isActive():
            return int(self._reconnect_timer.interval())
        backoff = _handoff_svc.try_schedule_device_reconnect(
            self._reconnect_guard, was_playing=was_playing, message=message,
        )
        if backoff is None:
            return None
        with self._lock:
            self._state.message = '音频设备变化，正在自动重连…'
        self._recompute_and_emit()
        self._reconnect_timer.setInterval(int(backoff))
        self._reconnect_timer.start()
        return int(backoff)

    def _execute_device_reconnect(self):
        if self._closed:
            return
        self._replace_player()
        callback = self._reconnect_callback
        self._reconnect_callback = None
        if callable(callback):
            callback()

    def _player_error(self, message, *, phase=''):
        was_playing = bool(self._player is not None and self._player.play_intent)
        seeking = self._preview is not None and self._preview.pending_seek is not None
        err_info = dict(getattr(self._player, 'last_error_info', None) or {})
        if self._preview is not None:
            self._preview.failed()
        self._clear_hotspots()
        if self.schedule_device_reconnect(message, was_playing=was_playing) is not None:
            return
        with self._lock:
            self._state.message = (('定位未完成：' if seeking else '') + str(message))[:1600]
        report = getattr(self.parent(), 'report_problem', None)
        if report is not None and self._state.message != getattr(self, '_last_preview_problem', ''):
            self._last_preview_problem = self._state.message
            err_type = str(err_info.get('error_type') or '')
            raw_text = str(message)
            if err_type == 'ValueError':
                reported_error: Exception = ValueError(raw_text)
            elif err_type == 'TimeoutError':
                reported_error = TimeoutError(raw_text)
            elif err_type == 'PermissionError':
                reported_error = PermissionError(raw_text)
            elif err_type == 'FileNotFoundError':
                reported_error = FileNotFoundError(raw_text)
            else:
                from vwa.mixdown.mixdown_native_output import NativeOutputError
                from vwa.mixdown.mixdown_transport import ServiceStartError, ServiceUnavailable
                if err_type in ('NativeOutputError', 'NativeDeviceError'):
                    reported_error = NativeOutputError(raw_text)
                elif err_type == 'ServiceStartError':
                    reported_error = ServiceStartError(raw_text)
                elif err_type == 'ServiceUnavailable':
                    reported_error = ServiceUnavailable(raw_text)
                else:
                    reported_error = RuntimeError(raw_text)
            effective_phase = phase or str(err_info.get('phase') or '')
            report_kwargs = {'raw': raw_text}
            if effective_phase:
                report_kwargs['phase'] = effective_phase
            if err_info.get('exit_code') is not None:
                report_kwargs['exit_code'] = err_info['exit_code']
            if err_info.get('stderr_tail'):
                report_kwargs['stderr_tail'] = err_info['stderr_tail']
            try:
                report('mixdown-preview', reported_error, **report_kwargs)
            except TypeError:
                report('mixdown-preview', reported_error)
        self._recompute_and_emit()

    def _apply_reverb_measurement(self, data):
        reverb = data.get('reverb') if isinstance(data.get('reverb'), dict) else {}
        kernel = reverb.get('kernel_edc') if isinstance(reverb.get('kernel_edc'), dict) else {}
        enabled = reverb.get('enabled') is True
        ready = enabled and kernel.get('available') is True and kernel.get('measured') is True
        if not ready:
            if self._reverb_curve or self._last_reverb_key is not None:
                self._reverb_curve = []
                self._last_reverb_key = None
                self.reverbCurveChanged.emit()
            return
        key = (kernel.get('key'), kernel.get('signature'),
               self._player.generation if self._player else None)
        if key == self._last_reverb_key and self._reverb_curve:
            return
        curve = reverb_curve_from_telemetry(data)
        self._last_reverb_key = key
        if curve != self._reverb_curve:
            self._reverb_curve = curve
            self.reverbCurveChanged.emit()

    def _telemetry(self, snapshot):
        if not isinstance(snapshot, dict) or self._closed or self._source_edit_pending:
            return
        data = snapshot.get('telemetry')
        if not isinstance(data, dict):
            return
        # The renderer follows the accompaniment. Updates to the displayed
        # Nyquist limit never become edits or retire a transport generation.
        rate = data.get('sample_rate')
        if isinstance(rate, (int, float)) and 8000 <= rate <= 384000:
            with self._lock:
                rate_changed = self._state.set_sample_rate(rate)
            if rate_changed:
                self._recompute_and_emit()
        now = time.monotonic()
        try:
            identity = telemetry_identity(data, snapshot)
        except (TypeError, ValueError):
            # PCM already queued at the device can keep playing while another
            # edit is pending. Do not blank a real reading for one missing tick.
            if (self._last_telemetry_identity and snapshot.get('state') == 'playing'
                    and now - self._last_telemetry_at >= _LIVE_READING_TIMEOUT_SECONDS):
                self._clear_hotspots()
            return
        previous = self._last_telemetry_identity
        frame, revision, epoch, _ = identity
        if previous and epoch != previous[2]:
            self._clear_hotspots()
        elif previous and frame < previous[0]:
            return  # Out-of-order device snapshots cannot move the meters backwards.
        self._last_telemetry_identity = identity
        self._last_telemetry_at = now
        if self._last_meter_identity != identity and (
                not self._meters.get('source') or now - self._last_meter_at >= _METER_INTERVAL_SECONDS):
            with self._lock:
                vocal_ids = [row['id'] for row in self._state.active_vocals()]
            self._last_meter_at = now
            self._last_meter_identity = identity
            self._meters = meters_from_telemetry(data, vocal_ids)
            self._meters['loudness'] = dict(data.get('loudness') or {})
            for row in self._meters['lanes']:
                if isinstance(row['peak'], (int, float)) and row['peak'] > 0:
                    self._studio_clips.add(row['id'])
                row['clipped'] = row['id'] in self._studio_clips
            self.metersChanged.emit()
        if previous != identity:
            history = update_gr_history(self._gr_history, data)
            if history != self._gr_history:
                old = self._gr_history
                self._gr_history = history
                if (old['epoch'], old['revision'], int(old['positionMs'] // GR_HISTORY_BUCKET_MS), old['source']) != (
                        history['epoch'], history['revision'], int(history['positionMs'] // GR_HISTORY_BUCKET_MS), history['source']):
                    self.grHistoryChanged.emit()
        self._latest_spectrum = (data, rate, frame, epoch, snapshot.get('state'), now)
        if self._state.analysis == 'eq':
            self._publish_spectrum()
        self._apply_reverb_measurement(data)

    def _publish_spectrum(self):
        if self._latest_spectrum is None:
            return
        data, rate, frame, epoch, state, now = self._latest_spectrum
        source = data.get('spectrum') or {}
        window_end = source.get('window_end_frame') if isinstance(source, dict) else None
        window = (epoch, window_end if isinstance(window_end, int) else frame)
        last_window = self._last_spectrum_window
        if window != last_window:
            spectrum = spectrum_from_telemetry(data)
            if spectrum['freqs']:
                if last_window and last_window[0] == epoch and isinstance(rate, (int, float)) and rate > 0:
                    spectrum = ease_spectrum_display(spectrum, self._spectrum, (window[1] - last_window[1]) / rate)
                self._last_spectrum_window = window
                self._last_spectrum_at = now
                if spectrum != self._spectrum:
                    self._spectrum = spectrum
                    self.spectrumChanged.emit()
        if (self._spectrum['freqs'] and state == 'playing'
                and now - self._last_spectrum_at >= _LIVE_READING_TIMEOUT_SECONDS):
            self._spectrum = {'before': [], 'after': [], 'freqs': [], 'source': ''}
            self.spectrumChanged.emit()

    def _preview_cache_progress_stamp(self):
        cache_dir = getattr(self, '_cache_dir', None)
        if not cache_dir:
            return None
        try:
            root = Path(cache_dir)
            if not root.is_dir():
                return None
            total_bytes = 0
            count = 0
            for child in root.rglob('*'):
                if child.is_file():
                    count += 1
                    try:
                        total_bytes += child.stat().st_size
                    except OSError:
                        pass
            return (count, total_bytes)
        except OSError:
            return None

    def _poll_player(self):
        if self._closed or self._player is None:
            return
        if self._player.loading and self._preview_open_started_at > 0.0:
            now = time.monotonic()
            if self._preview_last_activity_at < self._preview_open_started_at:
                self._preview_last_activity_at = self._preview_open_started_at
                self._preview_cache_stamp = self._preview_cache_progress_stamp()
            stamp = self._preview_cache_progress_stamp()
            if stamp != self._preview_cache_stamp:
                self._preview_cache_stamp = stamp
                self._preview_last_activity_at = now
            # Wave U2 (CM-6): inactivity/stall timeout instead of fixed 45s wall-clock kill.
            if now - self._preview_last_activity_at >= 120.0:
                self._preview_open_started_at = 0.0
                self._preview_last_activity_at = 0.0
                self._preview_cache_stamp = None
                if self._preview is not None:
                    self._preview.release()
                    self._preview.dirty = True
                self._player_error(
                    '连续试听准备长时间无进展，已自动取消；请检查音频文件或点击播放重试。',
                    phase='prepare',
                )
                return
        else:
            self._preview_last_activity_at = 0.0
            self._preview_cache_stamp = None
        try:
            self._player.poll()
            if self._preview is not None and self._player.ready:
                self._preview.follow_position()
            self._sync_position()
        except Exception as error:
            self._player_error(str(error))
            return
        if (self._state.duration != self._player.duration()
                or self._state.playing != bool(self._player.play_intent and not self._player.failed)
                or self._state.loading != bool(self._player.loading)):
            self._recompute_and_emit()


    @property
    def has_stragglers(self):
        if self._shutdown_thread is not None and self._shutdown_thread.is_alive():
            return True
        if any(thread.is_alive() for thread in self._retiring_threads):
            return True
        return any(lane.has_straggler for lane in self.findChildren(WorkerLane))

    def begin_close(self):
        if self._closed:
            return
        self._closed = True
        self._preview_timer.stop()
        self._eq_timer.stop()
        self._track_publish.stop()
        self._render_settle.stop()
        self._studio_eq_publish.stop()
        self._poll_timer.stop()
        self._freshness_timer.stop()
        self._reconnect_timer.stop()
        if self._active_kind:
            self._worker.cancel()
        for lane in self.findChildren(WorkerLane):
            lane.begin_close()
        if self._preview is not None:
            try:
                self._preview.release()
            except Exception as exc:
                _LOG.debug("Preview release on close failed: %s", exc)
        player, self._player = self._player, None

        def dispose():
            if player is not None:
                try:
                    player.close(timeout=1.5)
                except Exception as exc:
                    _LOG.debug("Player close on shutdown failed: %s", exc)
                    return
            for thread in list(self._retiring_threads):
                if thread.is_alive():
                    thread.join(timeout=1.0)
            if not any(thread.is_alive() for thread in self._retiring_threads):
                self._discard_cache_dir()
                self._cache_dir = None

        self._shutdown_thread = threading.Thread(target=dispose, name='vwa-mixdown-shutdown', daemon=True)
        self._shutdown_thread.start()

    def wait_closed(self, timeout):
        from vwa.ui.quick_work import wait_for_lanes

        deadline = time.monotonic() + max(0.0, float(timeout))
        wait_for_lanes(self.findChildren(WorkerLane), max(0.0, deadline - time.monotonic()))
        thread = self._shutdown_thread
        if thread is not None:
            thread.join(timeout=max(0, deadline - time.monotonic()))
            if thread.is_alive():
                _LOG.debug('Mixdown player is still closing in the background')
            else:
                self._shutdown_thread = None
        for retiring in list(self._retiring_threads):
            if retiring.is_alive():
                retiring.join(timeout=max(0.0, deadline - time.monotonic()))
        self._retiring_threads = [retiring for retiring in self._retiring_threads if retiring.is_alive()]

    def close(self, timeout=2.5):
        self.begin_close()
        self.wait_closed(timeout)


__all__ = ['QuickMixdown']
