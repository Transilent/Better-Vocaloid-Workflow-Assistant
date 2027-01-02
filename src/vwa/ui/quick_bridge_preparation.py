"""QuickBridge preparation workflow drafts, job roots, presets, lyrics, and execution controls."""

import os
from dataclasses import replace
from pathlib import Path
from uuid import uuid4
from PySide6.QtCore import QUrl, Slot, QTimer
from vwa.app.common import (
    load_config,
    output_directory,
    register_job_folder,
    remember_job,
    reset_output_directory,
    save_output_directory,
    unregister_job_root,
    validate_job_root,
)
from vwa.app.i18n import tr
from vwa.preparation import preparation_commands as preparation
from vwa.ui import quick_results
from vwa.preparation import workflow
def _preparation_style_result(view):
    job = view.get('job')
    done = bool(job and view.get('state') == 'done')
    profile = quick_results.load_prepared_style(job) if done else {}
    diagnostics = quick_results.prepared_diagnostics(job) if done else {}
    return {**view, 'styleProfile': quick_results.prepared_style_view(job, profile), 'diagnostics': diagnostics}
def _run_preparation(draft, existing, retry_cpu, stop, send, *, pause=None, reuse_job='', reprocess=''):
    from vwa.state import task_actions_service as _task_actions
    return _preparation_style_result(_task_actions.run_preparation(
        draft, existing, retry_cpu, stop, send, pause=pause, reuse_job=reuse_job, reprocess=reprocess,
    ))


class QuickBridgePreparationMixin:
    """Vertical controller slice extracted from quick_bridge.py."""

    def _init_audition(self):
        from vwa.tuning.review_audio_preview import ReviewAudioPreview
        self._audition_player = ReviewAudioPreview()
        self._audition_timer = QTimer(self)
        self._audition_timer.setSingleShot(True)
        self._audition_timer.timeout.connect(self.stopSeparationAudition)
        self._audition_identity = None
        self._audition = dict(state='idle', startSec=0., durationSec=15., playingStem='',
                              partitionPolicy='repair', stems={}, timings={}, message='', error='')
        self.draftChanged.connect(self._check_audition)
        self.navigationChanged.connect(self.stopSeparationAudition)

    def _audition_input(self):
        draft = preparation.configured_hardware(self.state.draft, load_config(False))
        source = draft.music_path if draft.fields['input_mode'] == 'local' else ''
        job = self.state.preparation_task.get('job')
        if not source and job:
            source = str(Path(job) / 'audio/source.wav')
        options = {k: draft.fields[k] for k in ('separation_device', 'cpu_threads', 'dml_adapter')}
        options.update(roformer_device=draft.roformer_device,
                       separation_flow=draft.fields['separation_flow'] if draft.separator_model.startswith('roformer')
                       else 'cascade')
        return source, draft.separator_model, options, draft.voice_mode

    def _check_audition(self):
        if self._audition_identity and self._audition_identity != self._audition_input():
            self._audition_identity = None
            self.stopSeparationAudition()
            self._audition.update(state='idle', stems={}, timings={}, message='', error='')
            self.separationAuditionChanged.emit()

    @Slot(float, float)
    def runSeparationAudition(self, start_sec, duration_sec):
        if self._closed or self.workBusy:
            return
        self.stopSeparationAudition()
        identity = self._audition_identity = self._audition_input()
        source, model, options, mode = identity
        policy = self.state.draft.fields['partition_policy']
        auto_locate = start_sec < 0
        self._audition.update(state='running', startSec=max(0.0, start_sec), durationSec=duration_sec, stems={},
                              partitionPolicy=policy, timings={},
                              message=tr('正在自动定位人声段并分离试听…') if auto_locate else tr('正在分离试听片段…'),
                              error='')
        self.separationAuditionChanged.emit()

        def work(stop, _send):
            from vwa.preparation.separation_audition import run_separation_audition, suggest_audition_window
            if not source or mode in ('single', 'import'):
                raise ValueError(tr('请先选择本地音乐。'))
            effective_start = start_sec
            auto_selected = False
            if effective_start < 0:
                suggested = suggest_audition_window(source, duration_sec)
                effective_start = float(suggested['start_sec'])
                auto_selected = True
            result = run_separation_audition(source, effective_start, duration_sec, separator_model=model,
                                             partition_policy=policy, options=options)
            result['auto_selected'] = auto_selected
            return result

        def finish(result, error):
            if identity != self._audition_identity:
                return
            if error:
                self._audition.update(state='error', error=str(error), message='')
            else:
                window = result['window']
                msg = (tr('自动定位人声段 {0}s · 已匹配响度', f"{window['start_sec']:.1f}")
                       if result.get('auto_selected') else tr('已匹配响度'))
                self._audition.update(state='ready', stems=result['stems'], timings=result['timings'],
                                      startSec=window['start_sec'], durationSec=window['duration_sec'],
                                      message=msg)
            self.separationAuditionChanged.emit()

        if not self._work.start('separation-audition', work, finish, route='processing'):
            self._audition_identity = None
            self._audition.update(state='idle', message='', error='')
            self.separationAuditionChanged.emit()

    @Slot(str)
    def switchSeparationAuditionPolicy(self, policy):
        if self.workBusy or policy not in workflow.PARTITION_POLICIES:
            return
        self.setPreparationField('partition_policy', policy)
        if self._audition['state'] == 'ready' and self._audition['partitionPolicy'] != policy:
            self.runSeparationAudition(self._audition['startSec'], self._audition['durationSec'])

    @Slot(str)
    def playSeparationAuditionStem(self, stem_key):
        stem = self._audition['stems'].get(stem_key)
        if self._closed or not stem or self._audition_play.kind:
            return
        self.stopSeparationAudition()
        duration = self._audition['durationSec']
        self._audition.update(playingStem=stem_key, error='')
        self.separationAuditionChanged.emit()

        def play(stop, _send):
            return self._audition_player.play(stem['path'], 0., duration, pad_sec=0.,
                                               key=stem_key, cancelled=stop.is_set)

        def finish(playing, error):
            if self._audition['playingStem'] != stem_key:
                return
            if playing:
                self._audition_timer.start(round(duration * 1000))
            else:
                self._audition.update(playingStem='', error=str(error or ''))
                self.separationAuditionChanged.emit()

        self._audition_play.start('audition-play', play, finish, route='processing')

    @Slot()
    def stopSeparationAudition(self):
        self._audition_timer.stop()
        self._audition_play.cancel()
        self._audition_player.stop()
        if self._audition['playingStem']:
            self._audition['playingStem'] = ''
            self.separationAuditionChanged.emit()

    def _refresh_preparation_presets(self):
        if self._closed:
            return
        self._preparation_presets_requested = True
        if self._preset_read.kind:
            self._preparation_presets_pending = True
            return
        legacy = dict(self._legacy_workflow_presets)

        def work(stop, _send):
            snapshot = None
            if os.environ.get('VWA_TESTING') != '1' or os.environ.get('VWA_FORCE_COMPUTE_WORKER') == '1':
                try:
                    from vwa.app.compute_worker import compute_worker_enabled, get_compute_worker
                    if compute_worker_enabled():
                        snapshot = get_compute_worker().call(
                            'preset_scan',
                            {'directory': str(self._preparation_preset_library.root), 'payload_type': 'preparation'},
                            stop_event=stop,
                        )
                except (OSError, ValueError, RuntimeError, TimeoutError):
                    snapshot = None
            if snapshot is None:
                snapshot = self._preparation_preset_library.snapshot(payload_type='preparation')
            return preparation.preset_catalog(snapshot, legacy), snapshot['payloads']

        def finish(result, error):
            if self._preparation_presets_pending:
                self._preparation_presets_pending = False
                self._refresh_preparation_presets()
                return
            if error is None:
                entries, self._preparation_preset_payloads = result
                self._preparation_preset_failure = ''
            else:
                self._preparation_preset_payloads = {}
                entries = preparation.fallback_preset_catalog(legacy)
                self._preparation_preset_failure = str(error)[:1600] or error.__class__.__name__
            if entries != self._preparation_presets:
                self._preparation_presets = entries
                self._preparation_preset_rows = {row['key']: dict(row) for row in entries}
                self.preparationPresetsChanged.emit()

        self._preset_read.start('preparation-presets', work, finish)

    @Slot(str, str, str, result='QVariantMap')
    def savePreparedStyle(self, job_id, name, tags):
        name = name.strip()
        if not 1 <= len(name) <= 80:
            return {'ok': False, 'error': tr('风格名称应为 1 到 80 个字符。')}
        return self._start_prepared_style_action(job_id, name, tags)

    @Slot(str, result='QVariantMap')
    def openPreparedStyleLibrary(self, job_id):
        return self._start_prepared_style_action(job_id)

    def _start_prepared_style_action(self, job_id, name=None, tags=''):
        from copy import deepcopy
        from vwa.state.task_store import known_job
        from vwa.tuning.tuning_timeline import stop_check

        tuning = self._tuning
        board = tuning.styleBoard
        if board.worker.kind or (name is None and tuning.worker.kind not in ('', 'tuning-loading', 'tuning-load', None)):
            return {'ok': False, 'error': tr('请等待当前操作完成后再试。')}
        route = self.route
        action = 'save' if name is not None else 'workshop'
        self._prepared_style_action = {'jobId': job_id, 'action': action, 'busy': True}

        def work(stop, _send):
            job = known_job(job_id)
            profile = quick_results.load_prepared_style(job)
            if not profile:
                raise ValueError('原唱风格已不可用，请重新导出准备结果。')
            stop_check(stop)
            if name is None:
                return str(job), profile
            document = deepcopy(profile['recipe'])
            document['metadata']['name'] = name
            document['metadata']['tags'] = list(dict.fromkeys(
                value.strip()[:40] for value in tags.replace('，', ',').split(',') if value.strip()
            ))[:16]
            snapshot = board.library.snapshot()
            if not any(row['id'] == document['id'] for row in snapshot['entries']):
                board.library.put_document(document, expected_revision=snapshot['revision'],
                                           style_sources=[quick_results.prepared_style_measurement(profile)])
                snapshot = board.library.snapshot()
            return snapshot

        def finish(value, error):
            if self._exit_when_idle:
                return
            if error is None and name is not None:
                board.refreshBoardLibrary(value)
                self.pushToast('已保存唱腔风格。', 'success')
            elif error is None and self.route == route:
                job, profile = value
                self.navigate('tuning', skip_song_apply=True)
                if not tuning.open_prepared_workshop(job, profile):
                    error = ValueError('请等待当前操作完成后再试。')
            self._prepared_style_action = {
                'jobId': job_id, 'action': action, 'busy': False, 'ok': error is None,
                'error': tr(str(error)) if error else '',
            }
            self.preparedStyleActionChanged.emit()

        started = board.worker.start('style-board-prepared-' + action, work, finish, route='tuning', facts={'job': job_id})
        if not started:
            self._prepared_style_action = {}
            return {'ok': False, 'error': tr('请等待当前操作完成后再试。')}
        self.preparedStyleActionChanged.emit()
        return {'ok': True}

    def _update_draft(self, call, *, persist=False):
        try:
            changed = call()
            if self._notice:
                self._notice = ''
                self.activityChanged.emit()
            if changed:
                if persist:
                    changes = preparation.draft_settings_changes(self.state.draft)
                    if changes and changes != self._saved_preparation_choices:
                        self._saved_preparation_choices = changes
                        self._preparation_writes.schedule(changes)
                self.draftChanged.emit()
        except (OSError, ValueError, TypeError) as exc:
            self._error(exc)

    @Slot(QUrl)
    def chooseMusic(self, url):
        if url.isEmpty() or url.isLocalFile():
            path = url.toLocalFile()
            if path != self.state.draft.music_path:
                self.resetPreparationResult()
            self._update_draft(lambda: self.state.set_music(path))

    @Slot()
    def clearMusic(self):
        self.chooseMusic(QUrl())

    @Slot(QUrl)
    def chooseInjectionScore(self, url):
        if self.workBusy or self.handoffBusy or not url.isLocalFile():
            return
        path = url.toLocalFile()
        self.setPreparationField('score_path', '')

        def work(stop, _send):
            return preparation.inspect_injection_score(path)[1]

        def finish(standard, error):
            if self._closed or not self.state.draft.injecting:
                return
            if error:
                self.pushToast(str(error), 'warning')
                return
            self._update_draft(lambda: self.state.set_draft(
                self.state.draft.edit('score_path', path).edit('injection_standard_vpr', standard)))

        self._handoff_work.start('injection-score', work, finish)

    @Slot(str, QUrl)
    def chooseStem(self, key, url):
        if url.isEmpty() or url.isLocalFile():
            self._update_draft(lambda: self.state.set_draft(self.state.draft.set_stem(key, url.toLocalFile())))

    def _run_job_root_change(self, work, finish):
        def complete(value, error):
            if isinstance(error, ValueError):
                self.pushToast(str(error), 'warning')
            elif error is not None:
                self._error(error)
            else:
                finish(value)

        self._job_roots_work.start('job-root-change', lambda _stop, _send: work(), complete)

    @Slot(QUrl)
    def chooseOutput(self, url):
        if not url.isLocalFile():
            return
        value = url.toLocalFile()

        def choose():
            directory = validate_job_root(value)
            try:
                active = output_directory()
            except ValueError:
                active = None
            return '' if directory == active else str(directory)

        self._run_job_root_change(choose, lambda value: self.setPreparationField('output_directory', value))

    @Slot()
    def resetPreparationOutput(self):
        if self.state.draft.view.get('output_directory'):
            self.setPreparationField('output_directory', '')

    def _default_output_changed(self, path):
        if (support := self.loaded_panel('support')) is not None:
            support.set_output(str(path))
        self.jobFolderChanged.emit()
        self.resetPreparationOutput()
        if not self._exit_when_idle:
            self.refreshTasks()

    def set_default_output_directory(self, url):
        if not url.isLocalFile():
            return
        value = url.toLocalFile()

        def save():
            path = validate_job_root(value)
            if not path.is_dir():
                raise ValueError('请选择存在的任务目录。')
            return save_output_directory(path)

        def finished(path):
            self._default_output_changed(path)
            self.pushToast(tr('默认工程目录已更新，历史目录仍保留在登记列表中。'), 'success')

        self._run_job_root_change(save, finished)

    @Slot()
    def resetDefaultOutputDirectory(self):
        def finished(path):
            self._default_output_changed(path)
            self.pushToast(tr('已恢复默认工程目录；此前自定义目录中的任务仍保留可见。'), 'info')

        self._run_job_root_change(reset_output_directory, finished)

    @Slot(QUrl)
    def registerJobFolder(self, url):
        if not url.isLocalFile():
            return
        value = url.toLocalFile()

        def finished(info):
            if (support := self.loaded_panel('support')) is not None:
                support.job_roots_changed()
            if not self._exit_when_idle:
                self.refreshTasks()
            if info['kind'] == 'job':
                self.pushToast(tr('已登记任务目录，已加入任务列表。'), 'success')
            else:
                self.pushToast(tr('已登记工程目录，发现 {0} 个任务。', info['found']), 'success')

        self._run_job_root_change(lambda: register_job_folder(value), finished)

    @Slot(str)
    def unregisterJobRoot(self, path):
        def remove():
            removed = unregister_job_root(path)
            return output_directory() if removed else None

        def finished(output):
            if output is None:
                return
            support = self.loaded_panel('support')
            if support is not None:
                if support.settings['output_directory'] != str(output):
                    self._default_output_changed(output)
                else:
                    support.job_roots_changed()
                    if not self._exit_when_idle:
                        self.refreshTasks()
            elif not self._exit_when_idle:
                self.refreshTasks()
            self.pushToast(tr('已从登记列表移除（未删除磁盘上的任何文件）。'), 'info')

        self._run_job_root_change(remove, finished)

    @Slot(str, 'QVariant')
    def setPreparationField(self, name, value):
        session_field = name in ('preparation_mode', 'score_path') or name.startswith('injection_')
        source_reset = session_field or name in ('input_mode', 'source')
        if source_reset and not self.preparationBusy and self.state.preparation_task.get('state') != 'idle':
            self.state.preparation_task.update(state='idle', job='', id='', can_retry=False, message='',
                                               completed_draft_revision=-1,
                                               injection_receipt={}, styleProfile={}, diagnostics={})
            self.preparationTaskChanged.emit()
        self._update_draft(lambda: self.state.set_preparation_field(name, value), persist=not session_field)

    @Slot(str, str, bool)
    def setPreparationExportFormat(self, field, format_id, selected):
        self._update_draft(lambda: self.state.set_draft(
            self.state.draft.with_export_format(field, format_id, selected)), persist=True)

    @Slot(str)
    def setPreparationMusicPath(self, path):
        value = str(path).strip().strip('"')
        if (value != self.state.draft.music_path and not self.preparationBusy
                and self.state.preparation_task.get('state') != 'idle'):
            self.state.preparation_task.update(state='idle', job='', id='', can_retry=False, message='',
                                               completed_draft_revision=-1,
                                               injection_receipt={}, styleProfile={}, diagnostics={})
            self.preparationTaskChanged.emit()
        self._update_draft(lambda: self.state.set_music(value))

    @Slot(str)
    def applyPreparationPreset(self, key):
        row = self._preparation_preset_rows.get(str(key))
        if not row:
            return
        try:
            if row['source'] == 'library':
                payload = self._preparation_preset_payloads[row['id'], row['version']]
            elif row['source'] == 'legacy':
                payload = self._legacy_workflow_presets[row['preset_name']]
            else:
                payload = workflow.builtins()[row['preset_name']]
            draft = preparation.apply_preset(self.state.draft, payload)
        except Exception as exc:
            self._error(exc)
            return
        self._update_draft(lambda: self.state.set_draft(draft), persist=True)
        self.pushToast(tr('已应用准备方案：{0}', row['name']), 'success')

    @Slot(str, result=bool)
    def savePreparationPreset(self, name):
        try:
            preparation.append_preset(self._preparation_preset_library, self.state.draft, name)
            self._refresh_preparation_presets()
        except Exception as exc:
            self._error(exc)
            return False
        self.pushToast(tr('已保存准备方案：{0}', name), 'success')
        return True

    @Slot(str, result=bool)
    def removePreparationPreset(self, key):
        row = self._preparation_preset_rows.get(str(key))
        if not row:
            return False
        if not row.get('removable'):
            self._error(ValueError('内置预设不可删除；可以另存为自定义预设。'))
            return False
        try:
            if row['source'] == 'library':
                preparation.remove_preset(
                    self._preparation_preset_library, row['id'], row['version'])
            elif row['source'] == 'legacy':
                presets = dict(self._legacy_workflow_presets)
                presets.pop(row['preset_name'], None)
                selected = self._legacy_workflow.get('preset', '自定义')
                if selected == row['preset_name']:
                    selected = '自定义'
                workflow.save_state(
                    self._legacy_workflow['graph'], self._legacy_workflow['options'],
                    presets, selected)
                self._legacy_workflow_presets = presets
                self._legacy_workflow = {
                    **self._legacy_workflow, 'presets': presets, 'preset': selected}
            else:
                raise ValueError('该预设不可删除。')
            self._refresh_preparation_presets()
        except Exception as exc:
            self._error(exc)
            return False
        self.pushToast(tr('自定义准备预设已移除；本机历史文件仍保留。'), 'success')
        return True

    @Slot(str, QUrl)
    def importLyrics(self, voice, url):
        if voice not in ('lead', 'backing') or not url.isLocalFile():
            return
        from vwa.preparation.lyrics_sources import from_file
        self._fetch_lyrics(voice, lambda: from_file(url.toLocalFile()), 'local' if voice == 'lead' else None)

    def _fetch_lyrics(self, voice, lookup, mode):
        if self.handoffBusy:
            return
        field_key = 'backing_lyrics' if voice == 'backing' else 'lyrics'
        original_text = self.state.draft.fields.get(field_key, '')

        def work(stop, _send):
            reference = lookup() if not stop.is_set() else None
            if stop.is_set():
                raise InterruptedError
            return reference

        def finish(reference, error):
            if isinstance(error, InterruptedError):
                return
            if error is not None:
                self._error(error)
                return
            if self.state.draft.fields.get(field_key, '') != original_text:
                self._error(ValueError('歌词已修改，请重新获取歌词。'))
                return
            def update():
                draft = self.state.draft.apply_lyrics(voice, reference, display_raw=True)
                return self.state.set_draft(draft.edit('reference_mode', mode) if mode else draft)
            self._update_draft(update)

        self._handoff_work.start('lyrics', work, finish)

    @Slot('QVariantList')
    def acceptPreparationFiles(self, urls):
        from vwa.ui.quick_ux_hub import _to_local_path
        allowed = {
            '.wav', '.mp3', '.flac', '.m4a', '.mp4', '.mkv', '.mov', '.aac', '.ogg', '.webm',
            '.opus', '.aiff', '.aif', '.wma', '.avi', '.flv', '.ts',
        }
        paths = list(dict.fromkeys(path for value in urls if (path := _to_local_path(value))
                                  and Path(path).suffix.casefold() in allowed and Path(path).is_file()))
        if not paths:
            return
        if self.workBusy:
            queued = {str(Path(row.get('music_path') or '').resolve()).casefold()
                      for row in self.ux.prepQueue if row.get('music_path')}
            added = 0
            for path in paths:
                key = str(Path(path).resolve()).casefold()
                if key not in queued:
                    self.ux.enqueuePreparation(path)
                    queued.add(key)
                    added += 1
            if added:
                self.pushToast(tr('当前正在处理任务，已将 {0} 首歌曲加入等待队列。', added), 'info')
            return
        if self.state.draft.injecting and len(paths) > 1:
            self.pushToast(tr('选择与工程对应的一首歌曲，或粘贴 B 站链接。'), 'warning')
            return
        self.setPreparationField('input_mode', 'local')
        if self.state.draft.voice_mode == 'import':
            self.setPreparationField('voice_mode', 'dual')
        from vwa.app.vwa_paths import strip_extended_prefix
        self.chooseMusic(QUrl.fromLocalFile(strip_extended_prefix(paths[0])))
        if len(paths) > 1:
            queued = {str(Path(row.get('music_path') or '').resolve()).casefold()
                      for row in self.ux.prepQueue if row.get('music_path')}
            first_key = str(Path(paths[0]).resolve()).casefold()
            for path in paths[1:]:
                key = str(Path(path).resolve()).casefold()
                if key != first_key and key not in queued:
                    self.ux.enqueuePreparation(path)
                    queued.add(key)

    @Slot()
    def resetPreparationResult(self):
        if not self.preparationBusy and self.state.preparation_task.get('state') == 'done':
            self.state.preparation_task.update(state='idle', job='', id='', can_retry=False, message='',
                                               completed_draft_revision=-1,
                                               styleProfile={}, diagnostics={})
            self.preparationTaskChanged.emit()

    @Slot()
    def resetPreparationOptions(self):
        from vwa.preparation.preparation_commands import PreparationDraft, default_separator_model
        defaults = PreparationDraft().with_options(workflow.DEFAULT_OPTIONS, workflow.default_graph())
        self._update_draft(lambda: self.state.set_draft(
            self.state.draft.with_options(defaults.preferences(), workflow.default_graph())
            .edit('separator_model', default_separator_model()).edit('project_formats', ['svp'])), persist=True)

    @Slot(str)
    def installPreparationComponent(self, component):
        if component not in (
            'roformer', 'roformer_onnx', 'duality_kara2', 'dereverb_foxjoy', 'chinese', 'expression',
            'builtin', 'uvr_inst', 'romaji_asr', 'tifa', 'game', 'rmvpe', 'kashi_g2p', 'export_engine', 'ffmpeg',
        ):
            return
        previous = self.state.query
        if previous:
            self.setQuery('')
        self.selectComponent(component)
        if self.state.selected_id == component:
            self.installSelected()
        if previous:
            self.setQuery(previous)

    @Slot(str)
    def installPreparationBundle(self, bundle_id):
        self.installComponentBundle(bundle_id)

    @Slot()
    def openPreparationFolder(self):
        job = self.state.preparation_task.get('job', '')
        if job and Path(job).is_dir():
            folder = Path(job)
            self._open_local(folder / 'exports' if self.state.preparation_task.get('injection_receipt') else folder)

    @Slot(str)
    def openPreparedIn(self, route):
        self._open_prepared(route)

    @Slot()
    def openPreparedReview(self):
        self._open_prepared('tuning', open_review=True)

    def _open_prepared(self, route, *, open_review=False):
        job = self.state.preparation_task.get('job', '')
        task_state = self.state.preparation_task.get('state', '')
        if (route not in ('tuning', 'chorus', 'audio_mixdown', 'ace', 'tunelab') or not job
                or self.handoffBusy or self.preparationBusy
                or task_state in ('', 'idle', 'running') or self._job_is_mutating(job)):
            return
        if route == 'chorus' and self.chorusHasUnsavedChanges:
            self.pushToast('请先保存人声修音，再打开新素材。', 'warning')
            return
        def work(stop, _send):
            if route == 'tuning':
                try:
                    from vwa.preparation.pipeline import ensure_merged_review_ustx
                    ensure_merged_review_ustx(job)
                except (OSError, ValueError):
                    pass
            detail = quick_results.detail(job, stop.is_set)
            available = {row['id']: row for row in detail['artifacts'] if row['available']}
            if route == 'ace':
                order = ('.ufdata', '.svp', '.vsqx', '.ustx', '.acep', '.vpr', '.vprx',
                         '.dspx', '.ccs', '.svip', '.ust', '.ds', '.mid')
                rows = [r for r in available.values()
                        if Path(r['path']).suffix.lower() in order and Path(r['path']).stem == 'voices']
                rows.sort(key=lambda r: order.index(Path(r['path']).suffix.lower()))
            elif route == 'tunelab':
                order = ('.tlpx', '.tlp', '.ustx', '.svp', '.vsqx', '.vpr', '.vprx',
                         '.acep', '.ufdata', '.dspx', '.ccs', '.svip', '.ust', '.ds', '.mid')
                rows = [r for r in available.values()
                        if Path(r['path']).suffix.lower() in order and Path(r['path']).stem == 'voices']
                rows.sort(key=lambda r: order.index(Path(r['path']).suffix.lower()))
                if not rows:
                    raise ValueError('找不到可发送的工程文件。')
                from vwa.formats import tunelab_bridge
                cfg = load_config(False)
                configured = str(cfg.get('tunelab_executable') or '')
                target_path = tunelab_bridge.ensure_tlpx_project(
                    rows[0]['path'],
                    Path(job) / 'exports' / 'voices.tlpx',
                )
                if stop.is_set():
                    raise InterruptedError()
                return [{'tunelab_result': tunelab_bridge.open_project(target_path, configured_path=configured)}]
            elif route == 'chorus':
                vocal = [row for row in available.values() if row.get('role') == 'audio'
                         and Path(row['path']).stem.casefold() in ('lead', 'backing', 'vocals')]
                split = [row for row in vocal if Path(row['path']).stem.casefold() in ('lead', 'backing')]
                rows = split or vocal
            elif route == 'tuning' and open_review:
                review_id = detail['preparationDiagnostics'].get('reviewArtifactId')
                rows = [available[review_id]] if review_id in available else [
                    available[key] for key in detail['studioTargets'].get(route, ()) if key in available
                ]
            else:
                rows = [available[key] for key in detail['studioTargets'].get(route, ()) if key in available]
            if not rows:
                raise ValueError('找不到可打开的文件。')
            return rows
        def finish(rows, error):
            self._clear_handoff_task_lock()
            if self._closed or isinstance(error, InterruptedError):
                return
            if error is not None:
                msg = str(error).strip() if route == 'tunelab' else '没有找到可打开的文件，请检查当前歌曲的产物。'
                self.pushToast(msg or '没有找到可打开的文件，请检查当前歌曲的产物。', 'warning')
                return
            if route == 'tunelab':
                res = rows[0].get('tunelab_result') or {}
                if not res.get('ok'):
                    self.pushToast(str(res.get('message') or '无法打开 TuneLab。'), 'warning')
                elif res.get('mode') == 'cli_attached':
                    self.pushToast(tr('已在运行中的 TuneLab 打开工程。'), 'success')
                else:
                    self.pushToast(tr('已启动 TuneLab 并打开工程。'), 'success')
                return
            if route == 'ace':
                if self.converter.worker.kind:
                    self.pushToast(tr('格式互转正在处理工程，请稍后重试。'), 'warning')
                    return
                self.navigate('project_convert', skip_song_apply=True)
                self.converter.load_for_ace(rows[0]['path'])
                return
            if route == 'tuning' and open_review:
                self.setTuningTab(0)
            self.navigate(route, skip_song_apply=True)
            if route == 'tuning':
                if open_review:
                    self._tuning.accept_task(job, rows[0], openReview=True)
                else:
                    self._tuning.accept_task(job, rows[0])
            elif route == 'chorus':
                self._chorus.openPreparedJob(job)
            else:
                self._mixdown.accept_task(job, rows)
        self._set_handoff_task_lock('任务产物 · 正在核验', job)
        if not self._handoff_work.start('artifact-check', work, finish, route='processing'):
            self._clear_handoff_task_lock()

    @Slot()
    def startPreparation(self):
        self._start_preparation()

    @Slot()
    def redoPreparation(self):
        if self.workBusy or self._closed:
            return
        job = self.state.preparation_task.get('job', '')
        draft = self.state.draft
        previous = getattr(self, '_completed_preparation', None)
        harmony_only = (previous and previous[0] == job
                        and previous[1].fields['auto_harmony_mode'] != draft.fields['auto_harmony_mode']
                        and replace(previous[1].edit('auto_harmony_mode', draft.fields['auto_harmony_mode']),
                                    revision=draft.revision) == draft)
        if job and (harmony_only or (not draft.injecting and draft.voice_mode != 'import')) and Path(job).is_dir():
            self._start_preparation(reprocess=job)
        else:
            self._start_preparation()

    @Slot(bool)
    def retryPreparation(self, use_cpu):
        job = self.state.preparation_task['job']
        if job and self.state.preparation_task.get('can_retry'):
            self._start_preparation(job, use_cpu)

    def _start_preparation(self, existing=None, retry_cpu=False, *, reprocess=''):
        if self.workBusy or self._closed:
            return
        self._preparation_writes.flush()
        draft = self.state.draft
        reuse_job = '' if existing or reprocess else self._sources.reusable_job()
        target = existing or reprocess or reuse_job
        if target and self._handoff_task_lock:
            resolved = Path(target).resolve()
            if any(Path(path).resolve() == resolved for path in self._handoff_task_lock['paths']):
                return
        out_dir = draft.view['output_directory'].strip()
        if not out_dir or (not Path(out_dir).exists() and not Path(out_dir).parent.exists()):
            draft = draft.edit('output_directory', str(output_directory()))
        submitted = draft
        draft = preparation.configured_hardware(draft, load_config(False))
        started_revision = draft.revision
        key = uuid4().hex
        task = self.state.preparation_task
        task.update(id=key, state='running', job=existing or '', message='正在准备任务…',
                    completed=0, total=0, current='', elapsed=0, can_retry=False,
                    completed_draft_revision=-1,
                    stages=[], stage_progress={}, injection_receipt={}, styleProfile={}, diagnostics={}, log_tail='', recovery_title='', recovery_action='',
                    recovery_message='')
        self.state.handoff = {}
        self._notice = ''
        if existing or reprocess:
            self._set_work_task_lock('准备任务 · 正在运行', existing or reprocess)
        self.preparationTaskChanged.emit()
        self.navigate('processing')
        registered = False

        def register_job():
            nonlocal registered
            if registered or not task['job']:
                return
            registered = True
            try:
                remember_job(task['job'])
            except (OSError, ValueError) as exc:
                self._error(exc)

        def progress(value):
            if task['id'] != key:
                return
            if task['state'] in ('cancelling', 'pausing'):
                value = {name: value[name] for name in ('job', 'completed', 'total', 'elapsed') if name in value}
            else:
                value = {**value, 'state': 'running'}
            task.update(value)
            if value.get('job'):
                self._set_work_task_lock('准备任务 · 正在运行', value['job'])
            was_registered = registered
            register_job()
            self.preparationTaskChanged.emit()
            if registered and not was_registered and self.state.route == 'results' and not self._exit_when_idle:
                self.refreshTasks()

        def finish(value, error):
            self._clear_work_task_lock()
            if task['id'] != key:
                return
            if error is not None:
                from vwa.app.vwa_io import PausedError
                state = 'paused' if isinstance(error, PausedError) else ('cancelled' if isinstance(error, InterruptedError) else 'failed')
                raw_msg = str(error)[:1600]
                if state == 'failed':
                    from vwa.app.error_recovery import explain
                    recovery = explain(error)
                    rec_msg = raw_msg if (recovery['title'] == '处理未完成' and raw_msg) else recovery['message']
                    value = {
                        'state': state,
                        'message': raw_msg,
                        'recovery_title': recovery['title'],
                        'recovery_message': rec_msg,
                        'recovery_action': recovery['action'],
                    }
                else:
                    value = {'state': state, 'message': raw_msg}
            task.update(value)
            if task.get('state') == 'done':
                task['completed_draft_revision'] = started_revision
                self._completed_preparation = (task['job'], submitted) if not existing else None
            if task.get('state') == 'done' and task.get('injection_receipt', {}).get('available'):
                self.songs.record_stage_output('preparation', {
                    'mode': 'inject', 'injection_receipt_path': 'injection_receipt.json',
                }, job=task['job'])
            if error is not None and draft.injecting:
                self.pushToast(str(error), 'warning')
            task['can_retry'] = bool(task['job'] and task['state'] in ('failed', 'cancelled', 'paused', 'partial', 'interrupted'))
            register_job()
            self.preparationTaskChanged.emit()
            if not self._exit_when_idle and self.state.route == 'results':
                self.refreshTasks()

        def outcome(value):
            state = value.get('state')
            return ('succeeded' if state == 'done' else state or 'failed', value.get('message', ''))

        started = self._work.start('preparation', lambda stop, send, pause: _run_preparation(
            draft, existing, retry_cpu, stop, send, pause=pause, reuse_job=reuse_job, reprocess=reprocess), finish, progress,
            label='正在准备任务…', outcome=outcome, supports_pause=True)
        if not started:
            self._clear_work_task_lock()

    @Slot()
    def pausePreparation(self):
        if self.preparationBusy and self.state.preparation_task['state'] == 'running':
            self.state.preparation_task.update(state='pausing', message='正在等待安全断点并暂停，已完成的中间步骤会保留。')
            self._work.pause()
            self.preparationTaskChanged.emit()

    @Slot()
    def cancelPreparation(self):
        if self.preparationBusy and self.state.preparation_task['state'] in ('running', 'pausing'):
            self.state.preparation_task.update(state='cancelling', message='正在取消，已完成的阶段会保留。')
            self._work.cancel()
            self.preparationTaskChanged.emit()

    @Slot()
    def viewPreparationResult(self):
        job = self.state.preparation_task['job']
        if not job:
            return
        self.state.focus_task(job)
        self.setTaskQuery('')
        if self.state.route == 'results':
            self._invalidate_task_safety(emit=False)
            self._schedule_task_safety()
            self.refreshTasks()
        else:
            self.navigate('results')
