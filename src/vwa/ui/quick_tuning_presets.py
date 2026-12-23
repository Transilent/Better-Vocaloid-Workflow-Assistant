"""Quick tuning task loading, execution/freeze/export candidates, style trials, and preset library CRUD."""

from copy import deepcopy
from pathlib import Path
from PySide6.QtCore import QFileSystemWatcher, QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication
from vwa.app.common import DATA_ROOT, ROOT, atomic_json, file_hash, native_path, output_directory, validate_job_root, workspace_state
from vwa.app.i18n import tr
from vwa.tuning.preset_documents import PresetError
from vwa.tuning import style_catalog
from vwa.state.project_state import song_directory, song_writes
from vwa.tuning.preset_documents import freeze_recipe
from vwa.tuning.style_patch import recipe_has_pitch
from vwa.tuning.style_presets import DETAIL_DEFAULTS, region_settings, time_range_settings
from vwa.tuning import tuning_engine as engine
from vwa.tuning.tuning_timeline import (ProjectNotes, TuningState, batch_lyric_row, draft_options, freeze_plan,
                             normalize_timeline_draft)
from vwa.tuning.tuning_execution import make_document, plan_application
from vwa.tuning import tuning_timeline as _session_store
from vwa.tuning.tuning_timeline import (
    SourceChanged,
    draft_projection as _draft_projection,
    load_project as _load_project,
    preview_project as _preview,
    read_json_file as _read_json_file,
    session_candidate as _session_candidate,
    stop_check as _stop_check,
    verify_input as _verify_input,
)
from vwa.tuning import tuning_workflow as workflow
_REGION_BRUSH_FIELDS = {
    'preset': 'performance_style', 'strength': 'style_strength', 'pitch': 'style_pitch',
    'detail': 'style_detail', 'technique': 'style_technique', 'technique_strength': 'technique_strength',
    'technique_pitch': 'technique_pitch', 'style_recipe': 'style_recipe',
}
_BRUSH_KEYS = tuple(_REGION_BRUSH_FIELDS.values())
_RECIPE_CHANNELS = {'loudness': '力度', 'tension': '张力', 'breathiness': '气声', 'voicing': '发声强度'}


class QuickTuningPresetsMixin:
    """Vertical controller slice extracted from quick_tuning.py."""

    def _bridge_task_projects(self, detail):
        return _session_store.filter_task_projects(detail)

    def _bridge_tasks_changed(self):
        bridge = self.parent()
        model = getattr(bridge, 'taskModel', None) if bridge is not None else None
        rows = list(getattr(model, 'rows', ()) or ())
        if model is not None:
            self._tuning_tasks = _session_store.format_task_rows(rows)
        if bridge is not None:
            selected = str(getattr(bridge, 'selectedTaskId', '') or '')
            detail = getattr(bridge, 'taskDetail', {}) or {}
            if selected and detail.get('jobId') == selected:
                self._selected_tuning_task = selected
                self._tuning_task_projects = self._bridge_task_projects(detail)
                self._task_picker_message = (tr('共 {count} 个已核验调音工程；载入会复用任务与结果页面的核验。')
                                             .format(count=len(self._tuning_task_projects))
                                             if self._tuning_task_projects else
                                             tr('此任务没有可载入的已核验调音工程。'))
        self.changed.emit()

    @Slot()
    def refreshTuningTasks(self):
        if self.worker.kind:
            return
        self._task_picker_message = tr('正在读取任务与结果…')
        bridge = self.parent()
        refresh = getattr(bridge, 'refreshTasks', None) if bridge is not None else None
        if callable(refresh):
            refresh()
            self._bridge_tasks_changed()
            return
        self.changed.emit()

        def work(stop, _send):
            from vwa.ui import quick_results

            return quick_results.scan(stop.is_set)

        def finish(rows):
            self._tuning_tasks = [
                {'jobId': str(row.get('jobId') or ''), 'title': str(row.get('title') or row.get('jobId') or ''),
                 'statusText': str(row.get('statusText') or '')}
                for row in rows if isinstance(row, dict) and row.get('jobId')
            ]
            known = {row['jobId'] for row in self._tuning_tasks}
            if self._selected_tuning_task not in known:
                self._selected_tuning_task = self._tuning_tasks[0]['jobId'] if self._tuning_tasks else ''
            self._tuning_task_projects = []
            self._task_picker_message = (tr('共 {count} 个任务；请选择任务后再选择已核验的调音工程。')
                                         .format(count=len(self._tuning_tasks)) if self._tuning_tasks
                                         else tr('没有可读取的任务。'))
            if self._selected_tuning_task:
                QTimer.singleShot(0, lambda: self.selectTuningTask(self._selected_tuning_task))

        self._worker_command('task-picker-scan', '正在读取任务列表…', work, finish)

    @Slot(str)
    def selectTuningTask(self, job):
        job = str(job or '')
        if not job:
            return
        self._selected_tuning_task = job
        self._tuning_task_projects = []
        self._task_picker_message = tr('正在核验任务文件清单…')
        bridge = self.parent()
        select = getattr(bridge, 'selectTask', None) if bridge is not None else None
        if callable(select):
            select(job)
            self._bridge_tasks_changed()
            return
        if self.worker.kind:
            return
        self.changed.emit()

        def work(stop, _send):
            from vwa.ui import quick_results

            return quick_results.detail(job, stop.is_set)

        def finish(detail):
            if job != self._selected_tuning_task or detail.get('jobId') != job:
                return
            rows = []
            for row in detail.get('artifacts', []):
                if (row.get('role') in ('editor_project', 'tuned_project') and row.get('available')
                        and row.get('openable') and Path(row.get('path', '')).suffix.casefold() in workflow.TUNING_SUFFIXES):
                    rows.append({
                        'artifactId': str(row.get('id') or ''), 'label': str(row.get('displayPath') or
                        Path(row['path']).name), 'path': str(row.get('path') or ''),
                        'sha256': str(row.get('sha256') or ''), 'role': str(row.get('role') or ''),
                    })
            self._tuning_task_projects = rows
            self._task_picker_message = (tr('共 {count} 个已核验调音工程；载入时会再次核对文件身份。')
                                         .format(count=len(rows)) if rows
                                         else tr('此任务没有可载入的已核验调音工程。'))

        self._worker_command('task-picker-detail', '正在核验任务中的调音工程…', work, finish)

    @Slot(str, str)
    def loadTuningTaskArtifact(self, job, artifact_id):
        job, artifact_id = str(job or ''), str(artifact_id or '')
        if not job or job != self._selected_tuning_task or not artifact_id:
            return
        bridge = self.parent()
        tune_artifact = getattr(bridge, 'tuneArtifact', None) if bridge is not None else None
        selected = str(getattr(bridge, 'selectedTaskId', '') or '') if bridge is not None else ''
        if callable(tune_artifact) and selected == job:
            self._task_picker_message = tr('正在复用任务与结果页面的文件核验…')
            self.changed.emit()
            tune_artifact(artifact_id)
            return
        if self.worker.kind:
            return

        def work(stop, _send):
            from vwa.ui import quick_results

            detail = quick_results.detail(job, stop.is_set)
            row = next((item for item in detail.get('artifacts', ())
                        if item.get('id') == artifact_id and item.get('available') and item.get('openable')
                        and item.get('role') in ('editor_project', 'tuned_project')
                        and Path(item.get('path', '')).suffix.casefold() in workflow.TUNING_SUFFIXES), None)
            if detail.get('jobId') != job or row is None:
                raise ValueError('所选任务工程已变更、不可核验或格式不受支持。')
            return row

        def finish(row):
            self._task_picker_message = tr('已核验任务工程，正在读取…')
            QTimer.singleShot(0, lambda: self.accept_task(job, row))

        self._worker_command('task-picker-load', '正在重新核验所选任务工程…', work, finish)

    def _worker_command(self, kind, label, work, finish):
        if self.worker.kind:
            return False
        self.state, self.message = kind, tr(label)
        self.changed.emit()

        def complete(value, error):
            if isinstance(error, InterruptedError):
                return
            if error is not None:
                self._error(error)
                return
            try:
                finish(value)
            except (OSError, TypeError, ValueError, KeyError) as failure:
                self._error(failure)
            self.changed.emit()

        return self.worker.start('tuning-' + kind, work, complete)

    def _set_catalog(self, snapshot):
        self._presets = {row['id'] + '@' + row['version']: row for row in snapshot['entries']
                         if row['type'] in ('tuning', 'style_recipe')}
        if '_style_board' in self.__dict__:
            self._style_board.update_library_rows(snapshot)
        self.catalogChanged.emit()
        self.preparedStyleProfileChanged.emit()

    def refresh_presets(self):
        if self._closed:
            return
        if self._preset_worker.kind:
            self._presets_pending = True
            return

        def work(_stop, _send):
            return self._library.snapshot()

        def finish(snapshot, error):
            if self._closed:
                return
            if self._presets_pending:
                self._presets_pending = False
                self.refresh_presets()
                return
            if error is not None:
                self._error(error)
                return
            if isinstance(snapshot, dict):
                self._set_catalog(snapshot)

        self._preset_worker.start('tuning-presets', work, finish)

    @Slot()
    def freeze(self):
        if self.worker.kind or not self._flush_draft():
            return
        try:
            options, preset = self._execution()
            project, job, artifact = self.project, self.job, self.artifact
            plan = freeze_plan(project, self._regions, options, preset)
        except (ValueError, OSError) as error:
            self._error(error)
            return

        def work(stop, send):
            _verify_input(project, job, artifact, stop)
            return _preview(project, options, stop, send)

        def finish(value):
            summary, self._parameter_style = value
            self._plan, self._summary = plan, summary
            self.state, self.message = 'frozen', tr('计划已冻结，可生成独立候选。')

        self._command('freezing', '正在核对输入、轨道和参数差异…', work, finish)

    @Slot()
    def run(self):
        if not self._plan or self.worker.kind:
            return
        expected, raw = self._plan
        project, job, artifact, session = self.project, self.job, self.artifact, self.session
        resumed = self._reload_session is not None
        baseline = Path(project.project['path'])
        original_source = self._display_source if resumed else str(baseline)

        def work(stop, send):
            from vwa.state.negotiation_summary import load_receipt
            result = _session_store.execute_frozen_run(
                expected=expected, raw=raw, project=project, job=job, artifact=artifact,
                session=session, resumed=resumed, baseline=baseline,
                original_source=original_source, stop=stop, send=send,
            )
            return result, load_receipt(job, result[0])

        def finish(value):
            (receipt, stale), project.negotiation_receipt = value
            self.candidate, self._candidate_stale = receipt, bool(stale)
            self._saved_copy = ''
            self.state, self.message = _session_store.classify_run_result(
                receipt, stale, project.project['format'],
            )

        self._command('running', '正在生成独立调音候选…', work, finish)

    @Slot()
    def cancel(self):
        if self.worker.kind in ('tuning-loading', 'tuning-freezing', 'tuning-running',
                                'tuning-exporting'):
            self.worker.cancel()
            self.message = tr('正在取消…')
            self.changed.emit()

    def _verify_candidate(self, stop):
        _verify_input(self.project, self.job, self.artifact, stop)
        verified = workflow.verified_result(self.session)
        if not self.candidate or any(verified.get(key) != self.candidate.get(key)
                                     for key in ('signature', 'output', 'output_sha256')):
            raise ValueError('候选身份已变化，请重新生成或载入。')
        return verified

    def _verify_historical_candidate(self, stop):
        """Recheck a preserved output without promoting it to a verified result."""
        _verify_input(self.project, self.job, self.artifact, stop)
        if not self.candidate or self.candidate.get('historical') is not True:
            raise ValueError('当前不是可核对的保留候选。')
        spec = workflow.read_session(self.session)
        if spec['input_sha256'] != self.project.sha256:
            raise ValueError('保留候选的输入快照与当前调音会话不一致。')
        root = Path(self.session).resolve().parent
        output = workflow._owned(root, Path(self.candidate.get('output', '')))
        receipt = workflow._owned(root, Path(self.candidate.get('receipt', ''))) if self.candidate.get('receipt') else None
        if (not output.is_file() or file_hash(output) != self.candidate.get('output_sha256')
                or output.stat().st_size != self.candidate.get('output_bytes')):
            raise ValueError('保留的历史候选已改变或缺失；未打开文件。')
        if receipt is not None and not receipt.is_file():
            raise ValueError('保留候选的原回执已缺失；未把它当作核验结果。')
        return {'output': str(output), 'receipt': str(receipt) if receipt is not None else ''}

    @Slot()
    def registerResult(self):
        if not self.view['canRegister']:
            return

        def work(stop, _send):
            from vwa.state.task_store import known_job

            self._verify_candidate(stop)
            return workflow.register_result(self.session, job=known_job(self.job))

        def finish(_value):
            self.state, self.message = 'registered', tr('已登记到准备任务。合成后的歌声可在简易混音中导入。')

        self._command('registering', '正在验签并登记调音工程…', work, finish)

    @Slot()
    def openCandidate(self):
        if self.project and self.project.project['format'] == 'acep':
            if not self._saved_copy:
                from vwa.formats.acep_adapter import ACE_HOME
                self._error(ValueError(ACE_HOME))
                return
        elif self.project and self.project.project['format'] == 'ufdata':
            self.message = tr('请在 ACE Studio 的原工程中导入另存的 UFData。')
            self.changed.emit()
            return
        self._open_result('output')

    @Slot(result=QUrl)
    def suggestedCandidatePath(self):
        if self.project is None or self.project.project['format'] != 'acep':
            return QUrl()
        from vwa.app.vwa_paths import strip_extended_prefix
        original = Path(self._display_source or self.project.project['path'])
        return QUrl.fromLocalFile(strip_extended_prefix(original.with_name(original.stem + '-VWA.acep')))

    @Slot()
    def openResultReceipt(self):
        self._open_result('receipt')

    def _open_result(self, key):
        if (self.worker.kind or not self.candidate
                or not (self.candidate.get('receipt_verified') or self.candidate.get('historical'))):
            return

        saved = self._saved_copy if key == 'output' and self.project.project['format'] == 'acep' else ''

        def work(stop, _send):
            result = self._verify_historical_candidate(stop) if self.candidate.get('historical') else self._verify_candidate(stop)
            target = saved or result.get(key)
            if saved:
                if file_hash(Path(target)) != result.get('output_sha256'):
                    raise ValueError('另存的 ACEP 已改变，请打开编辑器手动核对。')
            return target

        def finish(target):
            if not target:
                raise ValueError('保留结果没有可打开的回执文件。')
            self.state = 'ready' if self._candidate_stale else 'done'
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(_session_store.local_file_path(target))):
                raise ValueError('系统未能打开文件，请按路径手动打开。')
            historical = self.candidate.get('historical') is True
            if key == 'output':
                self.message = tr('已打开保留的历史候选，请人工核对；它仍未通过当前完整回执核验。'
                                  if historical else '已打开独立候选，请在编辑器中核对。')
            else:
                self.message = tr('已打开保留候选的原回执，供人工核对。'
                                  if historical else '已打开核验回执。')

        self._command('checking', '正在核验候选工程…', work, finish)

    @Slot(QUrl)
    def exportCandidate(self, url):
        if self.worker.kind or not self.candidate or not self.candidate.get('receipt_verified') or not url.isLocalFile():
            return

        def work(stop, _send):
            verified = self._verify_candidate(stop)
            target = url.toLocalFile()
            with song_writes.writing(target):
                return workflow.export_verified_copy(verified, target, cancel=lambda: _stop_check(stop))

        def finish(path):
            self._saved_copy = path
            self.state, self.message = 'done', tr('已另存并核验独立工程：') + path

        self._command('exporting', '正在核验并另存工程…', work, finish)

    @Slot()
    def openMixdown(self):
        self.parent().navigate('audio_mixdown')

    def _bound(self, document, raw, *, before=None, style_dependency=None):
        indices = self._indices()
        bindings = {'vocal_tracks': indices, 'confirm_candidate_baseline': self._confirmed,
                    'reference_audio': [row for row in self._options['reference_sources'] if row['track_index'] in indices],
                    'retained_project': [row for row in self._options['retained_sources'] if row['track_index'] in indices]}
        if self._options['reference_calibration']:
            bindings['calibration_profile'] = self._options['reference_calibration']
        return plan_application(document, self.project.project, bindings, raw_document=raw, before=before,
                                style_dependency=style_dependency)

    def style_trial_identity(self):
        return (self.project, self._active, self._start, self._end, self._regions,
                self._options['expression_mode'], self._preset)

    def style_trial_target(self):
        return {'ready': bool(self.project and self._active in self.project.editable
                              and self._end > self._start and not self._editor_block()),
                'title': Path(self._display_source or self.project.project['path']).stem if self.project else '',
                'track': self.project.tracks.get(self._active, {}).get('name', '') if self.project else '',
                'start': self._start, 'end': self._end, 'reason': tr(self._editor_block())}

    def style_reference_seed(self):
        if not self.project:
            return None
        return (self.project.project['path'], self.project.sha256,
                self.project.tracks.get(self._active, {}).get('index'), (self._start, self._end))

    def plan_style_trial(self, recipe):
        from vwa.tuning.style_authoring import brush_for_recipe

        if reason := self._editor_block():
            raise ValueError(reason)
        time_range_settings((self._start, self._end))
        project = self.project
        row = project.region(self._active, self._start, self._end, brush_for_recipe(recipe))
        if row is None:
            raise ValueError('目标选区没有可试套的音符。')
        regions = project.overlay_regions(self._regions, [row])
        options = self._draft_options()
        for key in _BRUSH_KEYS:
            options[key] = deepcopy(engine.DEFAULTS[key])
        selected = {region['recipe']['track_index'] for region in regions} | project.edit_track_indices()
        options.update(track_indices=sorted(selected), style_regions=project.verify_regions(regions))
        focus = next(index for index, entry in enumerate(regions) if entry['id'] == row['id'])
        return {'target': self.style_trial_identity(), 'project': project, 'regions': regions, 'options': options,
                'focus': focus}

    def run_style_trial(self, plan, stop, send):
        details = {}

        def inspect(report):
            style = report.get('style', {})
            rows = style.get('regions', [])
            chosen = rows[plan['focus']] if plan['focus'] < len(rows) else {}
            pitch = chosen.get('pitch', {})
            actions = [action for track in pitch.get('tracks', []) for action in track.get('gestures', [])]
            protected = sum(len(track.get('skipped_notes', [])) + len(track.get('omitted_gestures', []))
                            for track in pitch.get('tracks', []))
            details.update(hasEffect=bool(chosen.get('applied_controls') and report['curve_changes']),
                           actions=len(actions), guarded=protected)

        label, _ = _preview(plan['project'], plan['options'], stop, send, inspect_report=inspect)
        if details.get('actions') or details.get('guarded'):
            label += ' ' + tr('唱腔动作 {actions} 项，跳过 {guarded} 项。').format(**details)
        if not details.get('hasEffect'):
            label += ' ' + tr('当前配方在该选区未产生可写变化。')
        return {'summary': label, 'hasEffect': details.get('hasEffect', False)}

    def apply_style_trial(self, plan):
        if not self._can_edit_regions() or plan['target'] != self.style_trial_identity():
            raise ValueError('风格或目标选区已变化，请重新试套。')
        return self._commit_regions(plan['regions'], '已应用风格配方，可冻结预览并生成候选。')

    def use_workshop_style(self, recipe, *, default_template=None):
        changes = {'style_recipe': recipe, 'performance_style': 'none',
                   'style_pitch': recipe_has_pitch(recipe), 'style_detail': None,
                   'style_strength': recipe['document']['payload']['default_strength']}
        if default_template == self._options['style_technique']:
            changes.update(style_technique=style_catalog.DEFAULT_TECHNIQUE_ID, technique_pitch=False)
        self._options = draft_options({**self._options, **changes})
        self._preset, self._selected_region = None, ''
        self._dirty_draft()
        self.state = 'ready'
        self.message = tr('已选用本机默认风格。可以调节强度，或应用到时间选区。' if default_template
                          else '已选用外部风格。可以调节强度，或应用到时间选区。')
        self.changed.emit()

    def _check_preset_source(self, document):
        payload = document['payload']
        mode = payload['expression_mode']
        if mode == 'preserve':
            return
        self.project.validate_source({'expression_mode': mode, **{
            'reference_' + name: True for name in payload.get('reference_controls', [])}},
            self._indices(segments=True))
        if self._regions or self.project.has_score_changes:
            raise ValueError('此预设包含参数来源。请在没有逐轨片段的工程上绑定。')

    def _rebind_preset(self):
        if self._preset and self.project:
            self._preset = self._bound(self._preset['document'], self._preset['document_text'],
                                       style_dependency=self._preset.get('style_dependency_text'))

    def _preset_review_stamp(self):
        return (self.project.sha256, self._indices(), self._confirmed,
                deepcopy(self._options), self._edit_state())

    def _load_preset(self, row):
        value = self._library.get_snapshot(row['id'], row['version'])
        if value['entry']['sha256'] != row['sha256']:
            raise ValueError('预设版本已改变，请重新选择。')
        document = value['document']
        if document['type'] == 'style_recipe':
            value['style_recipe'] = freeze_recipe(value['raw'])
        elif isinstance(reference := document['payload']['style']['ref'], dict):
            try:
                value['style_dependency'] = self._library.get_snapshot(reference['id'], reference['version'])['raw']
            except PresetError as error:
                if error.code != 'preset_not_found':
                    raise
                raise ValueError(tr('请先导入依赖的风格配方 {recipe}。')
                                 .format(recipe=reference['id'] + '@' + reference['version'])) from error
        return value

    @Slot(str)
    def previewPreset(self, key):
        if not self.project or key not in self._presets or self.worker.kind or self._legacy:
            return
        row = self._presets[key]
        self._preset_review = None

        def finish(value):
            document = value['document']
            if value.get('style_recipe'):
                payload = document['payload']
                channels = [tr(_RECIPE_CHANNELS[item['channel']]) for item in payload['controls']]
                if payload['pitch']['enabled']:
                    channels.append(tr('音高'))
                summary = {'name': document['metadata']['name'], 'isRecipe': True,
                           'channels': '、'.join(channels),
                           'strength': payload['default_strength']}
            else:
                self._check_preset_source(document)
                plan = self._bound(document, value['raw'], before=self._options,
                                   style_dependency=value.get('style_dependency'))
                brush_only = bool(self._regions or self.project.has_score_changes)
                summary = {'name': plan['preset']['name'], 'changes': plan['changes'],
                           'missing': [] if brush_only else plan['missing'], 'brushOnly': brush_only}
            self._preset_review = {
                'entry': row, 'stamp': self._preset_review_stamp(),
                'summary': summary,
            }
            self.message = tr('预设差异已准备，确认后才会应用。')
            self.state = 'ready'

        self._command('preset', '正在读取预设版本…', lambda _stop, _send: self._load_preset(row), finish)

    @Slot()
    def dismissPresetReview(self):
        if self._preset_review is not None:
            self._preset_review = None
            self.changed.emit()

    @Slot()
    def confirmPreset(self):
        review = self._preset_review
        if not self.project or not review or self._editing_blocked:
            return
        row = review['entry']
        self._preset_review = None

        def finish(value):
            if self._preset_review_stamp() != review['stamp']:
                raise ValueError('工程或预设已变化，请重新预览。')
            if recipe := value.get('style_recipe'):
                self.use_workshop_style(recipe)
                return
            self._check_preset_source(value['document'])
            plan = self._bound(value['document'], value['raw'], style_dependency=value.get('style_dependency'))
            if self._regions or self.project.has_score_changes:
                self._options.update({key: deepcopy(plan['controls'].get(key, engine.DEFAULTS[key])) for key in _BRUSH_KEYS})
                self._dirty_draft(invalidate=False)
                self.message = tr('预设已成为下一片段的风格；现有片段保留。')
            else:
                self._preset = plan
                if plan['options'] is not None:
                    self._options = deepcopy(plan['options'])
                else:
                    self._options.pop('style_recipe', None)
                    self._options.update(deepcopy(plan['controls']))
                    self._options.update(reference_calibration=plan['bindings'].get('calibration_profile'),
                                         reference_sources=plan['bindings'].get('reference_audio', []),
                                         retained_sources=plan['bindings'].get('retained_project', []),
                                         retained_project=None)
                self._dirty_draft()
                self.message = tr('已绑定预设到当前工程。冻结前可查看或补齐所需的本地来源。')
            self.state = 'ready'

        self._command('preset', '正在核验并应用预设…', lambda _stop, _send: self._load_preset(row), finish)

    @Slot()
    def unbindPreset(self):
        if self._preset and not self._editing_blocked:
            self._preset = None
            self._preset_review = None
            self._dirty_draft()
            self.message = tr('已解除工程预设关联；当前设置保留。')
            self.changed.emit()

    @Slot(str)
    def savePreset(self, name):
        if self.worker.kind:
            return
        try:
            document = make_document(self._options, name)
        except ValueError as error:
            self._error(error)
            return

        def work(_stop, _send):
            self._library.put_document(document, expected_revision=self._library.snapshot()['revision'])
            return self._library.snapshot()

        self._preset_task(work, '预设已添加到本机库。')

    @Slot(QUrl)
    def importPresets(self, url):
        if not url.isLocalFile():
            return

        def work(_stop, _send):
            self._library.import_file(url.toLocalFile(), expected_revision=self._library.snapshot()['revision'])
            return self._library.snapshot()

        self._preset_task(work, '预设已附加到本机库；现有预设未覆盖。')

    @Slot(QUrl, str)
    def exportPreset(self, url, key):
        if not url.isLocalFile() or key not in self._presets:
            return
        row = self._presets[key]

        def work(_stop, _send):
            self._library.export_file(row['id'], row['version'], url.toLocalFile())
            return self._library.snapshot()

        self._preset_task(work, '预设已导出。')

    def _preset_task(self, work, label):
        def finish(snapshot):
            self._set_catalog(snapshot)
            self.presetLibraryChanged.emit()
            self.state, self.message = 'ready', tr(label)

        self._command('preset', '正在处理本机预设库…', work, finish)
