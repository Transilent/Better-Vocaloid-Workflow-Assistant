"""Quick tuning preset catalog refresh, candidate export, and workshop style binding."""

from PySide6.QtCore import QUrl, Slot
from vwa.app.i18n import tr
from vwa.state.project_state import song_writes
from vwa.tuning import style_catalog
from vwa.tuning.style_patch import recipe_has_pitch
from vwa.tuning.tuning_execution import plan_application
from vwa.tuning.tuning_timeline import (
    draft_options,
    stop_check as _stop_check,
    verify_input as _verify_input,
)
from vwa.tuning import tuning_workflow as workflow


class QuickTuningPresetsMixin:
    """Vertical controller slice extracted from quick_tuning.py."""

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

    def _bound(self, document, raw, *, before=None, style_dependency=None):
        indices = self._indices()
        bindings = {'vocal_tracks': indices, 'confirm_candidate_baseline': self._confirmed,
                    'reference_audio': [row for row in self._options['reference_sources'] if row['track_index'] in indices],
                    'retained_project': [row for row in self._options['retained_sources'] if row['track_index'] in indices]}
        if self._options['reference_calibration']:
            bindings['calibration_profile'] = self._options['reference_calibration']
        return plan_application(document, self.project.project, bindings, raw_document=raw, before=before,
                                style_dependency=style_dependency)

    def style_reference_seed(self):
        if not self.project:
            return None
        return (self.project.project['path'], self.project.sha256,
                self.project.tracks.get(self._active, {}).get('index'), (self._start, self._end))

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
