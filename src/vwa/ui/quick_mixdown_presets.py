"""QuickMixdown export, registration, preset CRUD/undo, component install, stem discovery, and handoffs."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any
from PySide6.QtCore import QTimer, QUrl, Slot
from PySide6.QtGui import QDesktopServices
from vwa.state.draft_recovery import apply_mixdown_draft
from vwa.state.project_state import read_project, resolve_paths, song_writes
from vwa.mixdown import mixdown_export
from vwa.mixdown import mixdown_handoff_service as _handoff_svc
from vwa.mixdown.mixdown_request import export_guard_warnings
from vwa.mixdown.mixdown_runtime import (
    MixdownCancelled,
    file_sha256,
)
from vwa.mixdown.mixdown_workspace_state import (
    MixdownWorkspaceState,
)
from vwa.ui.quick_work import prepared_import_identity

_PRESET_IO_ERRORS = (OSError, ValueError, TypeError, KeyError, RuntimeError)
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


class QuickMixdownPresetsMixin:
    """Vertical controller slice extracted from quick_mixdown.py."""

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
                prev_export_path = self._previous_export_path
                prev_export_metrics = copy.deepcopy(self._export_metrics)
                inst_path = request.get('instrumental_path')
                vocal_paths = [row['path'] for row in request.get('vocals', ()) if row.get('path')]
            plan = mixdown_export.plan_export(request, source_job=source_job)
            context = plan.receipt_context()
        except _PRESET_IO_ERRORS as error:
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
            if not stop.is_set():
                try:
                    qa = _handoff_svc.compute_export_metrics(
                        plan.destination,
                        previous_wav_path=prev_export_path,
                        previous_metrics=prev_export_metrics,
                        instrumental_path=inst_path,
                        vocal_paths=vocal_paths,
                        true_peak_dbtp=(report.get('quality') or {}).get('true_peak_dbtp'),
                    )
                    report['_acoustic_qa'] = qa
                except Exception:
                    report['_acoustic_qa'] = None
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
                acoustic_qa = report.pop('_acoustic_qa', None)
                receipt = self._build_export_receipt(report, context, source_rows, task_artifacts)
                with self._lock:
                    fresh = self._state.render_fingerprint() == fingerprint
                    self._export_plan, self._export_receipt, self._export_task_artifacts = plan, receipt, task_artifacts
                    self._registered_mix_id = ''
                    self._result_fingerprint = fingerprint
                    self._state.result = str(Path(report['output_path']).resolve())
                    self._state.result_stale = not fresh or not plan.signatures_unchanged()
                    if isinstance(acoustic_qa, tuple) and len(acoustic_qa) == 2 and isinstance(acoustic_qa[0], dict):
                        if self._export_metrics:
                            self._previous_export_metrics = copy.deepcopy(self._export_metrics)
                        self._export_metrics, self._export_metrics_diff = acoustic_qa
                        self._previous_export_path = self._state.result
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
                        {'last_export_path': exported_path, 'timeline': receipt.get('timeline'),
                         'output_sha256': receipt.get('output_sha256')},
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

    @Slot()
    def inspectExportMetrics(self):
        if self._closed or self._metrics_lane.kind:
            return False
        with self._lock:
            result_path = str(self._state.result or '')
            if not result_path or not Path(result_path).is_file():
                self._notice('当前没有可体检的导出 WAV 文件。')
                return False
            prev_path = self._previous_export_path
            prev_metrics = copy.deepcopy(self._previous_export_metrics)
            if prev_path and Path(prev_path).resolve() == Path(result_path).resolve():
                prev_path = ''
            inst_path = self._state.instrumental().get('path') or None
            vocal_paths = [row['path'] for row in self._state.active_vocals() if row.get('path')]
            quality = ((self._export_receipt or {}).get('render_result') or {}).get('quality') or {}
            true_peak = quality.get('true_peak_dbtp')

        def work(stop, _send):
            if stop.is_set():
                raise InterruptedError
            return _handoff_svc.compute_export_metrics(
                result_path,
                previous_wav_path=prev_path,
                previous_metrics=prev_metrics,
                instrumental_path=inst_path,
                vocal_paths=vocal_paths,
                true_peak_dbtp=true_peak,
            )

        def finish(value, error):
            if self._closed or isinstance(error, InterruptedError):
                return
            if error is not None or not isinstance(value, tuple):
                self._notice('声学体检计算失败：' + str(error or '无效结果'))
                return
            metrics, diff = value
            with self._lock:
                if self._export_metrics and self._export_metrics.get('path') != metrics.get('path'):
                    self._previous_export_metrics = copy.deepcopy(self._export_metrics)
                self._export_metrics = metrics
                self._export_metrics_diff = diff
                self._previous_export_path = str(metrics.get('path') or result_path)
            self._recompute_and_emit()

        return bool(self._metrics_lane.start('mixdown-metrics', work, finish))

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
            receipt = copy.deepcopy(self._export_receipt)
            task_artifacts = copy.deepcopy(self._export_task_artifacts)
        if not job:
            self._notice('当前为独立文件模式；请先从已核验任务载入分轨再登记。')
            return
        if not result or not receipt:
            self._notice('请先安全导出 WAV，再显式登记。')
            return
        if not Path(result).is_file():
            self._notice('导出 WAV 文件不存在，请重新导出后再登记。')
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
        except _PRESET_IO_ERRORS as error:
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
                    {'last_export_path': str(destination), 'timeline': receipt.get('timeline'),
                     'output_sha256': receipt.get('output_sha256')},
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
        if not sha256 and self._state.result and Path(self._state.result).is_file():
            sha256 = file_sha256(self._state.result)
        if not sha256:
            return
        if self._state.job and self._registered_mix_id:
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
        except _PRESET_IO_ERRORS as error:
            self._presets = [custom]
            self._preset_meta = {}
            self._notice('预设库读取失败：' + str(error))

    def _preset_stamp(self):
        # Wave U2 (CM-7): keep preset confirm/undo resilient to sample-rate updates or mute/gain tweaks.
        return (self._state.job, self._state.source_key())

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
                    before_state=self._state.preset_state(),
                    sample_rate=self._state.sample_rate,
                )
            self._recompute_and_emit()
            return True
        except _PRESET_IO_ERRORS as error:
            self._preset_plan = None
            self._notice('预设预览失败：' + str(error))
            return False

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
        except _PRESET_IO_ERRORS as error:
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
        except _PRESET_IO_ERRORS as error:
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
        except _PRESET_IO_ERRORS as error:
            self._notice('导入预设失败：' + str(error))
            return False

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
            self._export_metrics, self._previous_export_metrics = {}, {}
            self._previous_export_path, self._export_metrics_diff = '', {}
            self._registered_mix_id = ''
            self._compose_after_register = False
            self._listen_reduction = ''
        self._metrics_lane.cancel()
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
                self._export_metrics, self._previous_export_metrics = {}, {}
                self._previous_export_path, self._export_metrics_diff = '', {}
                self._registered_mix_id = ''
                self._state.clear_export_progress()
                self._state.message = '已载入任务原分轨；它们不是调音后或合成歌声。'
            if old_has_media and self._preview is not None:
                self._preview.release()
            self._metrics_lane.cancel()
            self._clear_hotspots()
            self._schedule_preview(0)
            self._refresh_alignment()
            self._recompute_and_emit()
            return True
        except _PRESET_IO_ERRORS as error:
            self._notice('载入任务分轨失败：' + str(error))
            return False

    def accept_chorus_handoff(self, payload, *, job=None):
        """Load same-origin vocal stems (and optional backing) handed off from the Pitch & Timing workbench."""
        if not self._ensure_entered():
            return False
        try:
            vocals, backing, output_path, notice = _handoff_svc.resolve_chorus_handoff(payload)
            with self._lock:
                # Wave U2 (CM-6): supersede non-destructive background tasks; only block on write/install ops.
                if self._active_kind in ('mixdown-export', 'mixdown-register', 'mixdown-install'):
                    raise ValueError('简易混音后台操作进行中，请完成后再送入。')
                if self._active_kind:
                    self._worker.cancel()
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
                self._export_metrics, self._previous_export_metrics = {}, {}
                self._previous_export_path, self._export_metrics_diff = '', {}
                self._registered_mix_id = ''
                self._state.clear_export_progress()
            if old_has_media and self._preview is not None:
                self._preview.release()
            self._metrics_lane.cancel()
            self._alignment_lane.cancel()
            self._clear_hotspots()
            if self._state.has_media():
                self._schedule_preview(0)
            self._refresh_alignment()
            self._recompute_and_emit()
            return True
        except _PRESET_IO_ERRORS as error:
            self._notice('接收修音分轨失败：' + str(error))
            return False
