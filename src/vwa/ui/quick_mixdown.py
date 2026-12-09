"""Resident Quick mixdown controller.

The QML page is a projection of this object.  One native realtime player lives
for the lifetime of the workspace, source and parameter edits are staged
separately from export, and export registration is an explicit transaction
against an already frozen render request.
"""
from __future__ import annotations

from datetime import datetime
import copy, json, logging, math
from pathlib import Path
import shutil, threading, time, uuid
from typing import Any

_LOG = logging.getLogger(__name__)

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from vwa.state.draft_recovery import apply_mixdown_draft
from vwa.state.project_state import read_project, resolve_paths, song_writes
from vwa.state.undo_stack import UndoStack
from vwa.mixdown import mixdown_export
from vwa.mixdown import mixdown_handoff_service as _handoff_svc
from vwa.mixdown.mixdown_contract import DEFAULT_DEESS_STRENGTH
from vwa.mixdown.mixdown_nodes import PEAK_CEILING_DBFS
from vwa.mixdown.mixdown_request import export_guard_warnings
from vwa.mixdown.mixdown_preview_controller import MixdownPreviewController
from vwa.mixdown.mixdown_runtime import (
    MixdownCancelled,
    activate_pedalboard,
    cached_optional_packages,
    child_python,
    component_manifest,
    file_sha256,
    normal_path_key,
    optional_packages,
    run_component_installer,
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
from vwa.app.common import DATA_ROOT, ROOT
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.ui.quick_list_model import VwaListModel
from vwa.ui.quick_work import WorkerLane, prepared_import_identity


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


class QuickMixdown(QObject):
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
                                      journal=getattr(parent, 'journal', None), needs_scipy=True)
        self._alignment_lane = WorkerLane(self, 'vwa-mixdown-waveform',
                                          journal=getattr(parent, 'journal', None), needs_scipy=True)
        self._reverb_lane = WorkerLane(self, 'vwa-mixdown-room', needs_scipy=True)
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
        self._preset_history = UndoStack(1)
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
        self._registered_mix_id = ''
        self._compose_after_register = False
        self._export_task_artifacts = []
        self._result_fingerprint = ''
        self._last_telemetry_identity = None
        self._source_edit_pending = False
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
        self._support_retry = QTimer(self)
        self._support_retry.setSingleShot(True)
        self._support_retry.setInterval(650)
        self._support_retry.timeout.connect(self._start_support_check)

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
            if self._preview.play_intent:
                self._preview.set_playing(False)
                changed = True
            if self._view.get('loading') or (self._player is not None and getattr(self._player, 'loading', False)):
                self._preview.release()
                self._preview.dirty = True
                changed = True
        self._poll_timer.stop()
        self._freshness_timer.stop()
        if changed:
            self._recompute_and_emit()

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
                guard = min(30000.0, span) if identifier != 'instrumental' else span * .25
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
        return self._studio_reverb_curve if self._studio_id else self._reverb_curve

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
                'startup_timeout': 8.0,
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
        import os
        if (os.environ.get('VWA_MIXDOWN_ENGINE', 'auto').strip().lower() != 'pedalboard'):
            from vwa.mixdown.mixdown_native_core import mixdown_core_available
            if mixdown_core_available():
                self._support_ready = True
                self._support.update(
                    ready=True, busy=False, visible=False, canInstall=False,
                    state='ready', message='混音组件已就绪。', detail='',
                )
                with self._lock:
                    if not self._state.message:
                        self._state.message = self._support['message']
                if (self._state.has_media() and self._player is not None
                        and not self._player.ready and not self._player.loading):
                    self._schedule_preview(0)
                self._recompute_and_emit()
                return
        root, spec, installer, packages = self._refresh_component_paths()
        self._support.update(visible=True, ready=False, busy=True, canInstall=False,
                             state='checking', message='正在本地检查 Pedalboard…',
                             detail='')
        self._recompute_and_emit()
        if root is None or spec is None or packages is None:
            self._apply_support_result(False, '当前版本未包含 Pedalboard 组件清单或离线安装器。',
                                       packages, installed=False)
            return

        def work(stop, _send):
            ready, detail = activate_pedalboard(packages, check=stop.is_set)
            return {'ready': bool(ready), 'detail': str(detail or ''),
                    'packages': str(packages or ''), 'installed': False}

        def finish(value, error):
            try:
                if not self._closed:
                    self._support_finish(value, error, False)
            finally:
                self._recompute_and_emit()

        if not self._support_lane.start('mixdown-support-probe', work, finish):
            self._support_retry.start()

    def _support_finish(self, value, error, installed):
        if isinstance(error, (InterruptedError, MixdownCancelled)):
            self._apply_support_result(False, '混音组件检查已取消。', None, installed=False)
            return
        if error is not None:
            self._apply_support_result(False, str(error), None, installed=False)
            return
        if not isinstance(value, dict):
            self._apply_support_result(False, '混音组件检查返回无效结果。', None, installed)
            return
        self._refresh_component_paths()
        self._apply_support_result(
            bool(value.get('ready')), str(value.get('detail') or ''),
            value.get('packages') or None, installed=bool(installed))

    def _apply_support_result(self, ready, detail, packages, *, installed):
        self._support_ready = True
        self._support.update(
            ready=True, busy=False, visible=not bool(ready),
            canInstall=bool(not ready and self._support.get('installerAvailable')),
            state='ready' if ready else ('installed_unverified' if installed else 'missing'),
            message=('混音组件已就绪。' if ready else
                     ('组件安装完成，但本地验签/导入仍未通过：' + detail if installed
                      else '混音可用。你也可以安装可选效果组件。')),
            detail=str(detail or ''),
        )
        with self._lock:
            self._state.message = self._support['message']
        if ready and installed:
            self._replace_player()
        elif (self._state.has_media() and self._player is not None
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

    def _player_error(self, message):
        was_playing = bool(self._player is not None and self._player.play_intent)
        seeking = self._preview is not None and self._preview.pending_seek is not None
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
            report('mixdown-preview', RuntimeError(str(message)))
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

    def _poll_player(self):
        if self._closed or self._player is None:
            return
        if (self._player.loading and self._preview_open_started_at > 0.0
                and time.monotonic() - self._preview_open_started_at >= 15.0):
            self._preview_open_started_at = 0.0
            if self._preview is not None:
                self._preview.release()
                self._preview.dirty = True
            self._player_error('连续试听准备超时（15 秒），已自动取消；请检查音频文件或点击播放重试。')
            return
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
        return QUrl.fromLocalFile(str(path))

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

    @Slot(result='QVariantMap')
    def exportGuardWarnings(self):
        return export_guard_warnings({
            'vocals': self._state.active_vocals(),
            'instrumental_solo': self._state.instrumental()['solo'],
            'instrumental_path': self._state.instrumental()['path'],
            'bypass_processing': self._state.selection == 'A',
        })

    @Slot()
    def exportMix(self, *, current=False, bits=24):
        if not self._ensure_entered():
            return
        if self._active_kind:
            self._notice('已有混音后台操作正在运行。')
            return
        try:
            with self._lock:
                output = self._state.validate_output()
                request = self._state.request(output, bypass_processing=current and self._state.selection == 'A')
                request['bit_depth'] = bits
                fingerprint = self._state.render_fingerprint()
                source_rows = self._state.source_rows()
                task_artifacts = self._state.task_artifacts()
                source_job = self._state.job or None
            plan = mixdown_export.plan_export(request, source_job=source_job)
            context = plan.receipt_context()
        except Exception as error:
            self._notice('无法开始导出：' + str(error))
            return
        with self._lock:
            self._state.message = '正在后台导出新的 WAV；现有源文件不会被覆盖。'
            self._state.set_export_progress(
                {'fraction': 0.0, 'phase': 'prepare', 'message': '准备导出'})

        def progress(event):
            with self._lock:
                self._state.set_export_progress(event)
            self._recompute_and_emit()

        def work(stop, send):
            with song_writes.writing(plan.destination):
                report = mixdown_export.execute(plan, stop.is_set, progress=send)
            if not report.get('output_sha256'):
                report['output_sha256'] = file_sha256(plan.destination, stop.is_set)
            return report

        def finish(report, error):
            if isinstance(error, (InterruptedError, MixdownCancelled)):
                with self._lock:
                    self._state.set_export_progress(
                        {'fraction': 0.0, 'phase': 'cancelled', 'message': '导出已取消'})
                self._notice('导出已取消；临时 WAV 已清理，目标文件未被写入。')
                return
            if error is not None:
                with self._lock:
                    self._state.set_export_progress(
                        {'fraction': 0.0, 'phase': 'failed', 'message': str(error)})
                self._notice('导出失败：' + str(error))
                return
            try:
                receipt = self._build_export_receipt(report, context, source_rows, task_artifacts)
                with self._lock:
                    fresh = self._state.render_fingerprint() == fingerprint
                    self._export_plan, self._export_receipt, self._export_task_artifacts = plan, receipt, task_artifacts
                    self._registered_mix_id = ''
                    self._result_fingerprint = fingerprint
                    self._state.result = str(Path(report['output_path']).resolve())
                    self._state.result_stale = not fresh or not plan.signatures_unchanged()
                    self._state.set_export_progress(
                        {'fraction': 1.0, 'phase': 'done', 'message': '导出完成'})
                    if self._state.result_stale:
                        self._state.message = '已保留导出 WAV；当前输入或参数已变化，请重新导出后登记。'
                    else:
                        self._state.message = ('WAV 已导出；检查后可人工登记为任务 Mixdown。'
                                               if source_job else
                                               'WAV 已导出；独立文件无需任务登记。')
                    exported_path = self._state.result
                songs = getattr(self.parent(), 'songs', None)
                if exported_path and songs is not None and hasattr(songs, 'record_stage_output'):
                    songs.record_stage_output(
                        'mixdown',
                        {'last_export_path': exported_path},
                        job=source_job,
                        source=exported_path,
                    )
                self._recompute_and_emit()
            except Exception as exc:
                self._notice('导出完成但结果回执无效：' + str(exc))
                raise
        if not self._start_owned('mixdown-export', work, finish, progress=progress):
            with self._lock:
                self._state.clear_export_progress()
            self._notice('工作通道正被其他后台操作占用，未开始导出。')
            return
        self._recompute_and_emit()

    def _registration_token(self):
        with self._lock:
            return (
                self._state.job,
                self._state.render_fingerprint(),
                self._state.task_artifacts(),
                self._state.result,
            )

    @staticmethod
    def _artifact_identities(rows):
        return _handoff_svc.artifact_identities(rows)

    @Slot()
    def registerMix(self):
        if not self._ensure_entered():
            return
        if self._registered_mix_id:
            return
        if self._active_kind:
            self._notice('已有混音后台操作正在运行。')
            return
        with self._lock:
            job = self._state.job
            result = self._state.result
            stale = self._state.result_stale
            receipt = copy.deepcopy(self._export_receipt)
            task_artifacts = copy.deepcopy(self._export_task_artifacts)
        if not job:
            self._notice('当前为独立文件模式；请先从已核验任务载入分轨再登记。')
            return
        if not result or not receipt:
            self._notice('请先安全导出 WAV，再显式登记。')
            return
        if stale or not Path(result).is_file():
            self._notice('导出后输入、参数或文件已变化，旧结果不能登记。')
            return
        try:
            from vwa.state.task_store import locked
            if locked(job):
                raise ValueError('该任务仍被处理占用，请结束后再登记。')
            destination = Path(result).resolve()
            expected_sha = (receipt.get('output') or {}).get('sha256')
            if not expected_sha:
                raise ValueError('导出结果缺少文件 SHA-256，不能人工登记。')
            expected_token = self._registration_token()
            expected_artifacts = self._artifact_identities(task_artifacts)
        except Exception as error:
            self._notice('暂时不能登记：' + str(error))
            return

        def work(stop, _send):
            return _handoff_svc.execute_mix_registration(
                job=job, destination=destination, expected_sha=expected_sha,
                expected_artifacts=expected_artifacts, expected_token=expected_token,
                get_token_fn=self._registration_token, export_plan=self._export_plan,
                receipt=receipt, stop=stop,
            )

        def finish(value, error):
            compose_next = self._compose_after_register
            self._compose_after_register = False
            if isinstance(error, (InterruptedError, MixdownCancelled)):
                self._notice('登记已取消；没有写入任务。')
                return
            if error is not None:
                self._notice('登记失败：' + str(error))
                return
            artifact_id, destination = value
            with self._lock:
                self._registered_mix_id = artifact_id
                self._state.message = '已登记混音，可以继续合成视频。'
                self._state.result_stale = False
            songs = getattr(self.parent(), 'songs', None)
            if songs is not None and hasattr(songs, 'record_stage_output'):
                songs.record_stage_output(
                    'mixdown',
                    {'last_export_path': str(destination)},
                    job=job,
                    source=destination,
                )
            self._recompute_and_emit()
            if compose_next:
                QTimer.singleShot(0, self.composeVideo)

        if not self._start_owned('mixdown-register', work, finish):
            self._compose_after_register = False
            self._notice('工作通道正被其他后台操作占用，未开始登记。')

    @Slot()
    def composeVideo(self):
        if self._closed or not self._view.get('canComposeVideo'):
            return
        output = (self._export_receipt or {}).get('output')
        sha256 = str((output or {}).get('sha256') or '')
        if not sha256:
            return
        if self._state.job:
            self.parent().open_registered_mix(
                self._state.job, self._registered_mix_id, self._state.result, sha256)
        else:
            self.parent().open_independent_mix(self._state.result, sha256)

    @Slot()
    def cancel(self):
        if self._support_lane.kind:
            self._support_lane.cancel()
            self._notice('正在取消本地组件检查…')
            return
        if self._preview is not None and (self._view.get('loading') or (self._player is not None and getattr(self._player, 'loading', False))):
            self._preview_open_started_at = 0.0
            self.cancel_background_preview()
            if not self._active_kind:
                self._notice('已取消混音试听准备。')
                return
        if not self._active_kind:
            return
        if self._active_kind == 'mixdown-register':
            self._notice('正在写入任务登记，需等待文件检查完成。')
            return
        self._worker.cancel()
        labels = {
            'mixdown-export': '正在取消导出并清理临时 WAV…',
            'mixdown-install': '正在取消组件安装…',
        }
        self._notice(labels.get(self._active_kind, '正在取消后台操作…'))

    def _resolve_preset(self, key):
        wanted = str(key or '').strip()
        if not wanted or wanted == 'custom':
            raise ValueError('请选择一个非自定义预设。')
        meta = self._preset_meta.get(wanted)
        if meta is None:
            raise ValueError('预设不在当前统一库快照中。')
        snapshot = self._library.get_snapshot(meta['id'], meta['version'])
        return snapshot['document'], snapshot['entry']

    @Slot()
    def refresh_presets(self):
        if self._closed:
            return False
        if self._preset_lane.kind:
            self._presets_pending = True
            return True

        def work(_stop, _send):
            return _handoff_svc.load_preset_catalog(self._library)

        def finish(result, error):
            if self._closed:
                return
            if self._presets_pending:
                self._presets_pending = False
                self.refresh_presets()
                return
            custom = {'key': 'custom', 'label': '自定义', 'value': 'custom'}
            if error is not None:
                self._presets = [custom]
                self._preset_meta = {}
                self._notice('预设库读取失败：' + str(error))
            elif result is not None:
                self._presets, self._preset_meta = result
            self.presetsChanged.emit()

        self._preset_lane.start('mixdown-presets', work, finish)
        return True

    def _load_presets(self):
        custom = {'key': 'custom', 'label': '自定义', 'value': 'custom'}
        try:
            self._presets, self._preset_meta = _handoff_svc.load_preset_catalog(self._library)
        except Exception as error:
            self._presets = [custom]
            self._preset_meta = {}
            self._notice('预设库读取失败：' + str(error))

    def _preset_stamp(self):
        return (self._state.job, self._state.output, self._state.sample_rate,
                self._state.tracks, self._state.preset_state(), self._state.source_key())

    @Slot(str, bool, bool, result=bool)
    def previewPreset(self, key, include_width=False, include_tracks=False):
        if not self._ensure_entered():
            return False
        if self._active_kind:
            self._notice('后台操作进行中，暂时不能预览预设。')
            return False
        try:
            document, entry = self._resolve_preset(key)
            with self._lock:
                stamp = self._preset_stamp()
                self._preset_plan = _handoff_svc.build_preset_preview(
                    document, entry, key, stamp,
                    include_width=include_width, include_tracks=include_tracks,
                )
            self._recompute_and_emit()
            return True
        except Exception as error:
            self._preset_plan = None
            self._notice('预设预览失败：' + str(error))
            return False

    @Slot()
    def discardPresetPreview(self):
        if self._preset_plan is not None:
            self._preset_plan = None
            self._recompute_and_emit()

    @Slot(result=bool)
    def confirmPreset(self):
        if self._active_kind or not self._preset_plan:
            return False
        try:
            with self._lock:
                pending = self._preset_plan
                current, _entry = self._resolve_preset(pending['view']['key'])
                if self._preset_stamp() != pending['stamp'] or current != pending['plan']['document']:
                    raise ValueError('混音或预设文件已变更，请重新预览。')
                previous, old_name = self._state.preset_state(), self._state.preset_name
                candidate = self._state.copy()
                candidate.write_preset_state(pending['plan']['after'])
                label = pending['view']['name']
                candidate.message = '已应用预设“{0}”。'.format(label)
                self._state = candidate
                self._preset_history.record((self._preset_stamp(), previous, old_name))
                self._preset_plan = None
            self._after_render_change(preset_name=label, keep_preset_undo=True)
            return True
        except Exception as error:
            self._preset_plan = None
            self._notice('预设应用失败：' + str(error))
            return False

    @Slot(result=bool)
    def undoPreset(self):
        if self._active_kind or not self._preset_history.can_undo:
            return False
        def restore(entry):
            stamp, previous, old_name = entry
            if self._preset_stamp() != stamp:
                raise ValueError('混音设置或音轨已变化。')
            candidate = self._state.copy()
            candidate.write_preset_state(previous)
            candidate.message = '已撤销最近一次混音预设。'
            self._state = candidate
            self._after_render_change(preset_name=old_name, keep_preset_undo=True)

        try:
            with self._lock:
                return self._preset_history.undo(None, restore)
        except ValueError as error:
            self._preset_history.clear()
            self._notice(error)
            return False

    @Slot(str, bool, result=bool)
    def savePreset(self, name, include_width=False):
        if not self._ensure_entered():
            return False
        if self._active_kind:
            self._notice('后台操作进行中，暂时不能追加预设。')
            return False
        try:
            with self._lock:
                state = self._state.preset_state()
            document = _handoff_svc.build_saved_preset_document(
                state, name, include_width=include_width,
            )
            revision = self._library.snapshot()['revision']
            result = self._library.put_document(document, expected_revision=revision)
            self._load_presets()
            self.presetsChanged.emit()
            with self._lock:
                self._state.preset_name = result['entry']['name']
                self._state.message = '已追加保存预设“{0}”。'.format(result['entry']['name'])
            self._recompute_and_emit()
            return True
        except Exception as error:
            self._notice('保存预设失败：' + str(error))
            return False

    @Slot(QUrl)
    def importPresets(self, url):
        if not self._ensure_entered():
            return False
        if self._active_kind:
            self._notice('后台操作进行中，暂时不能导入预设。')
            return False
        try:
            path = _local_url(url)
            revision = self._library.snapshot()['revision']
            result = self._library.import_file(path, expected_revision=revision)
            self._load_presets()
            self.presetsChanged.emit()
            self._notice('本机库中已可使用预设“{0}”。'.format(result['entry']['name']))
            return True
        except Exception as error:
            self._notice('导入预设失败：' + str(error))
            return False

    @Slot(QUrl, str)
    def exportPreset(self, url, key):
        if not self._ensure_entered():
            return False
        if self._active_kind:
            self._notice('后台操作进行中，暂时不能导出预设。')
            return False
        try:
            destination = _local_url(url)
            meta = self._preset_meta.get(str(key or ''))
            if meta is None:
                raise ValueError('请选择一个已保存的统一库预设。')
            result = self._library.export_file(meta['id'], meta['version'], destination)
            self._notice('预设已导出：' + str(result))
            return True
        except Exception as error:
            self._notice('导出预设失败：' + str(error))
            return False

    @Slot()
    def installMixdown(self):
        if not self._ensure_entered():
            return False
        if self._active_kind:
            self._notice('已有后台操作正在运行。')
            return False
        root, spec, installer, packages = self._refresh_component_paths()
        if root is None or spec is None or not installer or not Path(installer).is_file():
            self._apply_support_result(False, '当前版本未包含 Pedalboard 离线安装器。',
                                       packages, installed=False)
            return False
        self._support.update(visible=True, busy=True, canInstall=False, state='installing',
                             message='正在使用随包离线 wheel 安装混音组件…')
        with self._lock:
            self._state.message = self._support['message']
        self._recompute_and_emit()

        def work(stop, _send):
            report = run_component_installer(
                'install', root, installer, check=stop.is_set, force=False)
            current = optional_packages(root, spec)
            ready, detail = activate_pedalboard(current, check=stop.is_set)
            return {'ready': bool(ready), 'detail': str(detail or ''),
                    'packages': str(current or ''), 'installer': report}

        def finish(value, error):
            self._support_finish(value, error, True)

        if not self._start_owned('mixdown-install', work, finish):
            self._notice('工作通道正被其他后台操作占用，未开始安装。')
            return False
        return True

    @Slot()
    def openResult(self):
        with self._lock:
            result = self._state.result
        if not result or not Path(result).is_file():
            self._notice('当前没有可打开的导出结果。')
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(_handoff_svc.clean_local_path(Path(result).resolve()))):
            self._notice('系统无法打开导出文件。')

    @Slot()
    def openOutputFolder(self):
        with self._lock:
            path = self._state.result or self._state.output
        try:
            folder = Path(path).expanduser().resolve().parent if path else None
            if folder is None or not folder.is_dir():
                raise ValueError('当前没有可打开的输出目录。')
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(_handoff_svc.clean_local_path(folder))):
                raise ValueError('系统无法打开输出目录。')
        except (OSError, ValueError) as error:
            self._notice(error)

    @staticmethod
    def _discover_song_stems(job, song_project=None, *, origins=None):
        """Return (backing_path, vocal_paths) discovered from a song's project or files."""
        doc = song_project
        if doc is None and job:
            try:
                doc = resolve_paths(job, read_project(job))
            except (OSError, ValueError):
                doc = {}
        doc = doc or {}
        stems = (doc.get('preparation') or {}).get('stems') or {}
        backing = None
        inst = stems.get('instrumental')
        if isinstance(inst, str) and inst and Path(inst).is_file():
            backing = Path(inst).resolve()
            if origins is not None:
                origins[backing] = 'preparation'
        vocals = []
        seen = set()
        chorus_exports = (doc.get('chorus') or {}).get('last_export_paths') or []
        for raw in chorus_exports:
            if isinstance(raw, str) and raw and Path(raw).is_file() and Path(raw).suffix.casefold() == '.wav':
                p = Path(raw).resolve()
                stem_name = p.stem.casefold()
                if 'instrumental' in stem_name or '伴奏' in stem_name:
                    if backing is None:
                        backing = p
                        if origins is not None:
                            origins[p] = 'chorus'
                elif p not in seen:
                    seen.add(p)
                    vocals.append(p)
                    if origins is not None:
                        origins[p] = 'chorus'
        if not vocals:
            for key in ('lead', 'vocals', 'backing'):
                raw = stems.get(key)
                if isinstance(raw, str) and raw and Path(raw).is_file() and Path(raw).suffix.casefold() == '.wav':
                    p = Path(raw).resolve()
                    if p not in seen:
                        seen.add(p)
                        vocals.append(p)
                        if origins is not None:
                            origins[p] = 'preparation'
        return backing, vocals

    def _populate_stems_locked(self, backing, vocals):
        loaded = 0
        if backing is not None:
            try:
                self._state.set_source('instrumental', backing)
                loaded += 1
            except (OSError, ValueError):
                pass
        vocal_slots = [row['id'] for row in self._state.tracks if row['id'] != 'instrumental']
        for idx, path in enumerate(vocals):
            if idx < len(vocal_slots):
                slot_id = vocal_slots[idx]
            else:
                try:
                    slot_id = self._state.add_vocal()
                    vocal_slots.append(slot_id)
                except ValueError:
                    break
            try:
                self._state.set_source(slot_id, path)
                loaded += 1
            except (OSError, ValueError):
                pass
        return loaded

    def _prepared_import(self):
        songs = getattr(self.parent(), 'songs', None)
        current = songs.current if songs is not None else {}
        job = str(current.get('id') or self._state.job or '')
        origins = {}
        backing, vocals = self._discover_song_stems(job, origins=origins) if job else (None, [])
        files = [(str(backing), 'instrumental', origins[backing])] if backing else []
        files.extend((str(path), 'vocal', origins[path]) for path in vocals)
        return (job, tuple(files)), str(current.get('title') or Path(job).name), backing, vocals

    @Slot(result='QVariantMap')
    def previewPreparedSong(self):
        if self._closed or self._active_kind:
            return {}
        signature, title, _backing, _vocals = self._prepared_import()
        job, files = signature
        self._prepared_import_preview = prepared_import_identity(signature)
        if not self._prepared_import_preview:
            self._notice('当前歌曲没有可带入的 WAV 分轨。' if job else '请先选择一首已准备的歌曲。')
            return {}
        return {'title': title, 'job': job, 'files': [
            {'name': Path(path).name, 'path': path, 'role': role, 'stage': stage}
            for path, role, stage in files]}

    @Slot()
    def discardPreparedSongPreview(self):
        self._prepared_import_preview = None

    @Slot()
    def importPreparedSong(self):
        expected = getattr(self, '_prepared_import_preview', None)
        self._prepared_import_preview = None
        if not expected or not self._ensure_entered() or self._active_kind:
            return
        signature, _title, backing, vocals = self._prepared_import()
        if prepared_import_identity(signature) != expected:
            self._notice('来源工程或文件清单已变化，请重新查看。')
            return
        job = signature[0]
        with self._lock:
            old_has_media = self._state.has_media()
            if not self._state.job:
                self._state.job = job
            loaded = self._populate_stems_locked(backing, vocals)
            if loaded:
                self._state.message = f'已带入当前歌曲的 {loaded} 路分轨。'
            else:
                self._state.message = '未能载入当前歌曲的分轨。'
        if old_has_media and self._preview is not None:
            self._preview.release()
        self._invalidate_edited_source()
        self._refresh_alignment()
        self._after_render_change()

    def load_song_project(self, job, document, *, song_project=None):
        if not self._ensure_entered() or self._active_kind:
            return
        if self._preview is not None:
            self._preview.release()
        with self._lock:
            self._state = MixdownWorkspaceState()
            self._state.job = str(job or '')
            apply_mixdown_draft(self._state, document)
            if not self._state.has_media() and job:
                backing, vocals = self._discover_song_stems(job, song_project=song_project)
                if backing is not None or vocals:
                    loaded = self._populate_stems_locked(backing, vocals)
                    if loaded:
                        self._state.message = f'已自动带入当前歌曲的 {loaded} 路分轨。'
            self._state.result = document.get('last_export_path', '')
            self._clear_match()
            self._preset_plan = None
            self._preset_history.clear()
            self._result_fingerprint = ''
            self._export_plan, self._export_receipt, self._export_task_artifacts = None, None, []
            self._registered_mix_id = ''
            self._compose_after_register = False
            self._listen_reduction = ''
        self._clear_hotspots()
        self._schedule_preview(0)
        self._refresh_alignment()
        self._recompute_and_emit()

    def accept_task(self, job, artifacts):
        """Load only verified separation WAVs belonging to this exact task."""
        if not self._ensure_entered():
            return False
        try:
            with self._lock:
                if self._active_kind:
                    raise ValueError('后台操作进行中，不能切换任务。')
            job_path, sources = _handoff_svc.resolve_task_sources(job, artifacts)
            with self._lock:
                old_has_media = self._state.has_media()
                self._state.load_task_sources(job_path, sources)
                saved = resolve_paths(job_path, read_project(job_path)['mixdown'])
                if saved['tracks']:
                    apply_mixdown_draft(self._state, saved)
                self._clear_match()
                self._listen_reduction = ''
                self._state.preset_name = '自定义'
                self._preset_plan = None
                self._preset_history.clear()
                self._result_fingerprint = ''
                self._export_plan, self._export_receipt, self._export_task_artifacts = None, None, []
                self._registered_mix_id = ''
                self._state.clear_export_progress()
                self._state.message = '已载入任务原分轨；它们不是调音后或合成歌声。'
            if old_has_media and self._preview is not None:
                self._preview.release()
            self._clear_hotspots()
            self._schedule_preview(0)
            self._refresh_alignment()
            self._recompute_and_emit()
            return True
        except Exception as error:
            self._notice('载入任务分轨失败：' + str(error))
            return False

    def accept_chorus_handoff(self, payload, *, job=None):
        """Load same-origin vocal stems (and optional backing) handed off from the Pitch & Timing workbench."""
        if not self._ensure_entered():
            return False
        try:
            vocals, backing, output_path, notice = _handoff_svc.resolve_chorus_handoff(payload)
            with self._lock:
                if self._active_kind:
                    raise ValueError('简易混音后台操作进行中，请完成后再送入。')
                old_has_media = self._state.has_media()
                self._state.load_studio_sources(vocals, backing, message=notice, output=output_path)
                self._state.job = str(job or '')
                self._clear_match()
                self._listen_reduction = ''
                self._state.preset_name = '自定义'
                self._preset_plan = None
                self._preset_history.clear()
                self._result_fingerprint = ''
                self._export_plan, self._export_receipt, self._export_task_artifacts = None, None, []
                self._registered_mix_id = ''
                self._state.clear_export_progress()
            if old_has_media and self._preview is not None:
                self._preview.release()
            self._clear_hotspots()
            if self._state.has_media():
                self._schedule_preview(0)
            self._refresh_alignment()
            self._recompute_and_emit()
            return True
        except Exception as error:
            self._notice('接收修音分轨失败：' + str(error))
            return False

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
        self._support_retry.stop()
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
