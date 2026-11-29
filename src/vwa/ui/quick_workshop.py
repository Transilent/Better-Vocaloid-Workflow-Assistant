"""Application-owned workbench drafts, trials and style presets."""

import json
import math
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot

from vwa.app.common import ROOT, atomic_json
from vwa.app.i18n import tr
from vwa.tuning.tuning_expression_helpers import STYLE_CONTROL_NAMES
from vwa.tuning.preset_documents import (STYLE_ACTION_BOUNDS, STYLE_STRUCTURE_CONTRACT, STYLE_TIMING_BOUNDS,
                              encode_document, read_regular_bytes)
from vwa.state.preset_store import PresetStore
from vwa.ui.quick_media_handoff import verify_preparation_vocal
from vwa.tuning.preset_documents import freeze_recipe
from vwa.tuning.style_patch import recipe_reference


_STYLE_DEFAULTS = {'mode': 'project', 'track': -1, 'start': '', 'end': '', 'audio': '', 'offset': '0',
                   'measurePitch': False, 'useGain': True, 'usePitch': True, 'name': '', 'strength': .6}
_PANES = ('style', 'presets')
_CONNECTION_ACTIONS = ('connection', 'repeated', 'rising', 'falling')


def _cancel(stop):
    if stop.is_set():
        raise InterruptedError('操作已取消。')


class QuickWorkshop(QObject):
    changed = Signal()
    paneChanged = Signal()
    boardChanged = Signal()
    boardLibraryChanged = Signal()

    def __init__(self, parent, tuning, support, worker, *, root=ROOT):
        super().__init__(parent)
        self.tuning, self.support, self.worker = tuning, support, worker
        self.library = PresetStore(Path(root) / 'user-presets')
        self._pane = 'style'
        self._fields = dict(_STYLE_DEFAULTS)
        self._reference = self._result = self._analysis_key = self._trial = self._recipe = None
        self._comparison = None
        self._comparison_track = -1
        self._audio_binding = None
        self._reference_review = None
        self._reference_panel = 'positions'
        self._chosen_positions = set()
        self._point = 0
        from vwa.tuning.style_authoring import structure_draft, structure_templates

        self._method = 'design'
        self._template = 'none'
        self._factory_templates = {row['id']: row for row in structure_templates()}
        self._designs = {'none': {'name': '', **structure_draft()}}
        self._local_defaults = {}
        self._invalid_defaults = set()
        self._design_channel = 'loudness'
        self._design_panel = 'expression'
        self._connection_action = 'connection'
        self._edited_preset_sha = ''
        self._message = ''
        self._selection = {}
        self._board_name = self._board_tags = self._board_notice = ''
        self._board_sources = []
        self._board_overrides = {}
        self._board_document = None
        self._board_original_sources = []
        self._board_rows = []
        tuning.changed.connect(self.changed)
        tuning.changed.connect(self.boardChanged)
        worker.changed.connect(self.changed)
        worker.changed.connect(self.boardChanged)
        support.presetLibraryChanged.connect(self.changed)

    @Property(str, notify=paneChanged)
    def pane(self):
        return self._pane

    @Slot(str)
    def setPane(self, pane):
        if pane not in _PANES:
            return
        if pane != self._pane:
            self._pane = pane
            self.paneChanged.emit()
        if self.parent().route == 'tuning_workshop':
            self.enter()

    @Slot()
    def enter(self):
        if self._pane == 'style' and self._method == 'reference' and self._reference is None and not self.worker.kind:
            self.useCurrentReference()
        if self._pane == 'presets':
            self.refreshLibrary()

    @Slot()
    def refreshLibrary(self):
        if self._pane == 'presets':
            self.support.refreshPresetLibrary()

    def _analysis_stamp(self):
        fields = self._fields
        dry = fields['mode'] == 'audio'
        comparison = (self._comparison['path'], self._comparison['sha256'], self._comparison_track
                      ) if fields['mode'] == 'compare' and self._comparison else None
        return (self._reference and self._reference['sha256'], fields['track'], fields['start'], fields['end'],
                fields['measurePitch'], fields['mode'], fields['audio'] if dry else '',
                fields['offset'] if dry else 0., comparison)

    def _ready(self):
        return bool(self._result and self._analysis_key == self._analysis_stamp())

    def _trial_is_current(self):
        return bool(self._trial and self._trial['plan']['target'] == self.tuning.style_trial_identity()
                    and (self._method == 'design' or self._ready()))

    def _notice(self, text):
        self._message = tr(str(text)[:1400])
        self.changed.emit()

    @Property('QVariantMap', notify=changed)
    def view(self):
        fields = dict(self._fields)
        try:
            start, end = (float(fields[key]) for key in ('start', 'end'))
            valid_range = math.isfinite(start) and math.isfinite(end) and start < end
        except ValueError:
            valid_range = False
        try:
            valid_offset = fields['mode'] != 'audio' or math.isfinite(float(fields['offset']))
        except ValueError:
            valid_offset = False
        measured = self._result or {}
        ready = self._ready()
        valid_recipe = ready and bool(fields['name'].strip()) and (
            (fields['useGain'] and measured['points']) or (fields['usePitch'] and measured['gestures']))
        design_view = self._design_view() if self._method == 'design' else {}
        if design_view:
            draft = design_view['draft']
            fields.update(name=draft['name'], strength=draft['strength'])
            ready = True
            valid_recipe = bool(draft['name'].strip() and design_view['hasChanges'])
        trial = self._trial if self._trial_is_current() else {}
        review = self._reference_review
        audio = self._audio_binding or {}
        return {'busy': bool(self.worker.kind), 'running': self.worker.kind.startswith('workshop-'),
                'message': self._message, 'pane': self._pane, 'fields': fields,
                'method': self._method, 'design': design_view,
                'reference': self._reference or {}, 'points': measured.get('points', []),
                'comparison': self._comparison or {}, 'comparisonTrack': self._comparison_track,
                'referenceReview': review['view'] if review and review['key'] == self._analysis_stamp() else {},
                'preparedVocal': {'title': audio['title'], 'role': audio['role']} if audio else {},
                'gestures': measured.get('gestures', []), 'report': measured.get('report', {}),
                'referencePanel': self._reference_panel,
                'positions': measured.get('positions', []) if self._ready() else [],
                'chosenPositions': sorted(self._chosen_positions) if self._ready() else [],
                'ready': ready, 'hasAnalysis': bool(measured), 'selectedPoint': self._point,
                'canUseCurrent': bool(self.tuning.style_reference_seed()),
                'canAnalyze': bool(self._reference and fields['track'] >= 0 and valid_range
                                   and (fields['mode'] != 'audio' or (valid_offset and fields['audio']))
                                   and (fields['mode'] != 'compare' or self._comparison)),
                'validRecipe': bool(valid_recipe), 'trial': trial.get('summary', ''),
                'canApplyTrial': bool(trial.get('hasEffect')),
                'target': self.tuning.style_trial_target(), 'selectedPreset': self._selection}

    def _design_view(self):
        from vwa.tuning.style_authoring import structure_contents, structure_preview

        draft = self._designs[self._template]
        saved_default = self._local_defaults.get(self._template)
        rows = [{'id': 'none', 'label': '新风格草稿', 'description': '先决定单音和整句的变化，再选择在哪些位置加唱腔动作。', 'color': ''},
                *self._factory_templates.values()]
        if 'library' in self._designs:
            rows.append({'id': 'library', 'label': '从预设库复制', 'description': '编辑预设的独立副本。',
                         'color': self._designs['library']['color'] or ''})
        controls, actions = structure_contents(draft)
        return {'template': self._template, 'templates': rows, 'draft': draft, 'channel': self._design_channel,
                'panel': self._design_panel, 'connectionAction': self._connection_action,
                'activeActions': list(actions), 'hasChanges': bool(controls or actions),
                'isFactoryTemplate': self._template in self._factory_templates,
                'hasLocalDefault': saved_default is not None,
                'invalidLocalDefault': self._template in self._invalid_defaults,
                'localDefaultEdited': saved_default is not None and draft != saved_default[0],
                'canUseLocalDefault': saved_default is not None and self.tuning._can_edit_regions(),
                'preview': structure_preview(draft, self._design_channel) if self._design_panel == 'expression' else {}}

    @Property('QVariantMap', constant=True)
    def designBounds(self):
        return {section: {key: list(bounds) for key, bounds in fields.items()}
                for section, fields in {'timing': STYLE_TIMING_BOUNDS, **STYLE_ACTION_BOUNDS}.items()}

    @Slot(str)
    def setAuthorMethod(self, method):
        if self.worker.kind or method not in ('reference', 'design') or self._method == method:
            return
        if method == 'design':
            self.selectTemplate(self._template)
            return
        self._method, self._trial = method, None
        self._notice('')
        self.enter()

    @Slot(str)
    def selectTemplate(self, template):
        if self.worker.kind:
            return
        if template not in self._designs:
            if template not in self._factory_templates:
                return
            self._load_default_template(template)
        if self._template != template:
            self._connection_action = 'connection'
        if self._method != 'design' or self._template != template:
            self._method, self._template, self._trial = 'design', template, None
            self._notice('')

    def _factory_draft(self, template):
        from vwa.tuning.style_authoring import structure_draft

        row = self._factory_templates[template]
        return {'name': tr('{name} · 自定义').format(name=tr(row['label'])), **structure_draft(template)}

    def _style_default_path(self, template):
        return self.library.root / 'style-defaults' / (template + '.json')

    def _read_style_default(self, reference):
        if (not isinstance(reference, dict) or set(reference) != {'id', 'version', 'sha256'}
                or not all(isinstance(value, str) for value in reference.values())):
            raise ValueError('本机默认风格关联无效。')
        snapshot = self.library.get_snapshot(reference['id'], reference['version'])
        recipe = freeze_recipe(snapshot['raw'])
        if recipe_reference(recipe) != reference or recipe['document']['requires']['engine_contract'] != STYLE_STRUCTURE_CONTRACT:
            raise ValueError('本机默认风格关联无效。')
        return recipe

    def _load_default_template(self, template):
        from vwa.tuning.style_authoring import structure_draft

        path = self._style_default_path(template)
        self._designs[template] = self._factory_draft(template)
        try:
            if not path.exists():
                return
            recipe = self._read_style_default(json.loads(read_regular_bytes(path, limit=4096)))
        except (OSError, ValueError):
            self._invalid_defaults.add(template)
            return
        document = recipe['document']
        draft = {'name': document['metadata']['name'], **structure_draft(document=document)}
        self._designs[template] = draft
        self._local_defaults[template] = deepcopy(draft), recipe

    @Slot(str)
    def selectDesignPanel(self, panel):
        if panel in ('expression', 'pitch') and self._design_panel != panel:
            self._design_panel = panel
            self.changed.emit()

    @Slot(str)
    def selectConnectionAction(self, action):
        if action in _CONNECTION_ACTIONS and self._connection_action != action:
            self._connection_action = action
            self.changed.emit()

    @Slot(str)
    def selectDesignChannel(self, channel):
        if channel in STYLE_CONTROL_NAMES and self._design_channel != channel:
            self._design_channel = channel
            self.changed.emit()

    @Slot(str, str, 'QVariant')
    def editDesign(self, section, key, value):
        if self.worker.kind or self._method != 'design':
            return
        draft = self._designs[self._template]
        if section == 'timing':
            fields, bounds = draft['timing'], STYLE_TIMING_BOUNDS
        elif section in draft['pitch']:
            fields, bounds = draft['pitch'][section], STYLE_ACTION_BOUNDS[section]
        else:
            channel, _, layer = section.partition('.')
            fields = draft['controls'].get(channel, {}).get(layer, {})
            limit = 12 if channel == 'loudness' else 1
            bounds = {field: (-limit, limit) for field in fields}
        if key not in fields:
            return
        if key in bounds:
            if type(value) not in (int, float) or not math.isfinite(value):
                return
            low, high = bounds[key]
            value = round(max(low, min(high, value)), 4)
        elif key == 'direction' and value not in ('settle', 'follow'):
            return
        elif key == 'anticipate_descent' and type(value) is not bool:
            return
        if fields[key] != value:
            fields[key] = value
            self._trial = None
            self.changed.emit()

    def _command(self, kind, label, work, finish):
        if self.worker.kind:
            return False
        outcome = ['succeeded', '']

        def complete(value, error):
            if error is None:
                try:
                    finish(value)
                except (TypeError, KeyError, OSError, ValueError) as failure:
                    error = failure
            if error is not None:
                outcome[:] = ['cancelled' if isinstance(error, InterruptedError) else 'failed', error]
                self._notice(error)
            self.changed.emit()

        self._message = tr(label)
        return self.worker.start('workshop-' + kind, work, complete, self._notice, label=label, route='tuning_workshop',
                                 outcome=lambda _value: outcome)

    @Slot()
    def cancel(self):
        if self.worker.kind.startswith('workshop-'):
            self.worker.cancel()
            self._notice('正在停止…')

    def _range(self, track, span=None):
        self._fields.update(track=track['index'],
                            start=f"{(span[0] if span else track['start']):.3f}",
                            end=f"{(span[1] if span else track['end']):.3f}")

    @Slot()
    def useCurrentReference(self):
        if seed := self.tuning.style_reference_seed():
            self._load_reference(seed[0], seed)

    @Slot(QUrl)
    def loadReference(self, url):
        if url.isLocalFile():
            self._load_reference(url.toLocalFile())

    @Slot(QUrl)
    def loadComparison(self, url):
        if url.isLocalFile():
            self._load_reference(url.toLocalFile(), comparison=True)

    @Slot(int)
    def selectComparisonTrack(self, index):
        if not self.worker.kind and self._comparison and self._comparison_track != index:
            if any(row['index'] == index for row in self._comparison['tracks']):
                self._comparison_track = index
                self._trial = None
                self.changed.emit()

    def _load_reference(self, path, seed=None, *, comparison=False):
        from vwa.tuning.style_authoring import inspect_reference

        def work(stop, _send):
            _cancel(stop)
            value = inspect_reference(path)
            _cancel(stop)
            return value

        def finish(value):
            track = value['tracks'][0]
            if comparison:
                self._comparison = value
                self._comparison_track = next((row['index'] for row in value['tracks']
                                               if row['index'] == self._fields['track']), track['index'])
                self._trial = None
                self._notice('已读取对照底稿。提取时会核对两份工程的乐谱和时间轴。')
                return
            span = None
            if seed and value['sha256'] == seed[1]:
                match = next((row for row in value['tracks'] if row['index'] == seed[2]), None)
                if match:
                    track = match
                    if seed[3][1] > seed[3][0]:
                        span = seed[3]
            self._reference, self._result, self._analysis_key, self._trial, self._recipe = value, None, None, None, None
            self._point = 0
            self._range(track, span)
            self._notice('已读取参考工程的演唱轨。')

        self._command('reference', '正在读取对照底稿…' if comparison else '正在读取参考工程…', work, finish)

    @Slot(int)
    def selectReferenceTrack(self, index):
        if not self.worker.kind and self._reference:
            track = next((row for row in self._reference['tracks'] if row['index'] == index), None)
            if track and self._fields['track'] != index:
                self._range(track)
                self._trial = None
                self.changed.emit()

    @Slot(QUrl)
    def chooseDryVocal(self, url):
        if not self.worker.kind and (url.isLocalFile() or url.isEmpty()):
            self._fields['audio'] = url.toLocalFile()
            self._audio_binding = self._reference_review = self._analysis_key = None
            self._trial = None
            self.changed.emit()

    def acceptPreparedVocal(self, job, title, artifact, role):
        same_file = self._fields['audio'] and Path(self._fields['audio']) == Path(artifact['path'])
        self._audio_binding = {'job': job, 'title': title or Path(job).name, 'artifact': dict(artifact), 'role': role}
        if not same_file:
            self._fields['offset'] = '0'
        self._fields.update(mode='audio', audio=artifact['path'])
        self._method = 'reference'
        self._reference_review = self._analysis_key = self._trial = None
        self._notice('已承接准备任务的人声。请选择对应乐谱并核对干声时间。')

    @Slot(str, 'QVariant')
    def edit(self, name, value):
        if self.worker.kind or name not in ('mode', 'start', 'end', 'offset', 'measurePitch',
                                            'name', 'strength', 'useGain', 'usePitch'):
            return
        if name == 'mode' and value not in ('project', 'audio', 'compare'):
            return
        if name == 'strength':
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                return
            if not math.isfinite(parsed):
                return
            value = round(parsed, 3)
            if not 0 <= value <= 1:
                return
        if self._method == 'design' and name in ('name', 'strength'):
            draft = self._designs[self._template]
            if draft[name] != value:
                draft[name], self._trial = value, None
                self.changed.emit()
            return
        if value != self._fields[name]:
            self._fields[name] = value
            self._trial = None
            self.changed.emit()

    @Slot()
    def analyze(self):
        self._run_reference(review_only=False)

    @Slot()
    def checkReference(self):
        self._run_reference(review_only=True)

    def _run_reference(self, *, review_only):
        if self.worker.kind or self._method != 'reference' or not self.view['canAnalyze']:
            return
        from vwa.tuning.style_authoring import analyze_reference

        path = self._reference['path']
        stamp = self._analysis_stamp()
        sha, index, start, end, pitch, _mode, wave, offset, comparison = stamp
        before, before_sha, before_track = comparison or (None, None, None)
        binding = self._audio_binding if wave else None
        review = self._reference_review or {}
        expected_audio = review.get('audio_sha256') if review.get('key') == stamp else None
        self._reference_review = None
        if not review_only:
            self._result = self._trial = self._recipe = None
            self._chosen_positions.clear()
            self._point = 0

        def work(stop, send):
            try:
                digest = expected_audio
                if binding:
                    verified, _role = verify_preparation_vocal(binding['job'], binding['artifact'], check=stop.is_set)
                    digest = verified['sha256']
                return analyze_reference(path, index, (float(start), float(end)), audio=wave or None,
                                         audio_zero=float(offset), pitch=pitch, expected_sha256=sha,
                                         before=before, before_track=before_track, expected_before_sha256=before_sha,
                                         expected_audio_sha256=digest, review_only=review_only,
                                         cancel=lambda: _cancel(stop), progress=send)
            except InterruptedError:
                raise
            except (OSError, ValueError, RuntimeError) as error:
                if not review_only:
                    raise
                return {'error': str(error)}

        def finish(result):
            if 'error' in result:
                self._analysis_key = self._trial = None
                self._reference_review = {'key': stamp, 'view': {'error': tr(result['error'])}}
                self._notice('参考暂不可用，请查看核对结果。')
                return
            report = result['report']
            self._reference_review = {'key': stamp, 'audio_sha256': result['audio_sha256'],
                                      'view': {**report, 'review_only': review_only}}
            if review_only:
                if not report['usable']:
                    self._analysis_key = self._trial = None
                self._notice('参考已核对，可继续提取。' if report['usable'] else '参考暂不可用，请查看核对结果。')
                return
            self._result = result
            self._analysis_key = stamp
            self._notice('已提取参考风格，可调整后试套或保存。' if report['usable']
                         else '已识别唱段位置，参考中暂无可用的表达变化。')

        self._command('review' if review_only else 'analysis',
                      '正在核对参考唱段…' if review_only else '正在分析参考唱段…', work, finish)

    @Slot(str)
    def adoptReference(self, part):
        if self.worker.kind or self._method != 'reference' or not self._ready() or part not in ('loudness', 'pitch'):
            return
        from vwa.tuning.style_authoring import adopt_reference_part

        try:
            adopt_reference_part(self._designs['none'], self._result, part)
        except ValueError as error:
            self._notice(error)
            return
        self.selectTemplate('none')
        self.selectDesignPanel('expression' if part == 'loudness' else 'pitch')
        self.selectDesignChannel('loudness')
        self._notice('参考力度已带入草稿的单音包络。' if part == 'loudness' else '参考起收音高已带入句首和句尾动作。')

    @Slot(str)
    def selectReferencePanel(self, panel):
        if panel in ('positions', 'envelope') and self._reference_panel != panel:
            self._reference_panel = panel
            self.changed.emit()

    @Slot(str, bool)
    def chooseReferencePosition(self, position, checked):
        if self.worker.kind or self._method != 'reference' or not self._ready():
            return
        if not any(row['id'] == position and row['adoptable'] for row in self._result['positions']):
            return
        if checked:
            self._chosen_positions.add(position)
        else:
            self._chosen_positions.discard(position)
        self.changed.emit()

    @Slot()
    def adoptReferencePositions(self):
        if self.worker.kind or self._method != 'reference' or not self._ready() or not self._chosen_positions:
            return
        from vwa.tuning.style_authoring import adopt_reference_position

        positions = self._chosen_positions.copy()
        for position in positions:
            adopt_reference_position(self._designs['none'], self._result, position)
        self._chosen_positions.clear()
        self.selectTemplate('none')
        self.selectDesignPanel('expression' if positions == {'sustain'} else 'pitch')
        action = next((kind for kind in _CONNECTION_ACTIONS if kind in positions), None)
        if action:
            self.selectConnectionAction(action)
        self.selectDesignChannel('loudness')
        self._notice('所选唱段位置的变化已带入草稿。')

    @Slot(int)
    def selectPoint(self, index):
        if self._ready() and 0 <= index < len(self._result['points']) and self._point != index:
            self._point = index
            self.changed.emit()

    @Slot(int, float)
    def setPoint(self, index, value):
        if self._ready() and not self.worker.kind and math.isfinite(value) and 0 <= index < len(self._result['points']):
            self._point = index
            self._result['points'][index][1] = round(max(-12, min(12, value)), 2)
            self._trial = None
            self.changed.emit()

    @Slot(str, float)
    def setPitch(self, kind, cents):
        if not self._ready() or self.worker.kind or kind not in ('onset', 'release') or not math.isfinite(cents):
            return
        from vwa.tuning.style_authoring import EDGE_FRACTION
        from vwa.tuning.preset_documents import STYLE_PITCH_MAX_CENTS

        cents = round(max(-STYLE_PITCH_MAX_CENTS, min(STYLE_PITCH_MAX_CENTS, cents)), 1)
        gestures = [row for row in self._result['gestures'] if row['kind'] != kind]
        if cents:
            gestures.append({'kind': kind, 'cents': cents, 'fraction': EDGE_FRACTION})
        self._result['gestures'] = sorted(gestures, key=lambda row: row['kind'])
        self._trial = None
        self.changed.emit()

    def _current_recipe(self):
        from vwa.tuning.style_authoring import make_recipe, make_structure_recipe

        if self._method == 'design':
            draft = self._designs[self._template]
            saved = self._local_defaults.get(self._template)
            if saved and draft == saved[0]:
                return saved[1]
            key = ('structure', draft)
            if self._recipe is None or key != self._recipe[0]:
                document = make_structure_recipe(draft['name'], draft)
                self._recipe = deepcopy(key), freeze_recipe(encode_document(document))
            return self._recipe[1]

        if not self._ready():
            raise ValueError('请先提取参考风格。')
        fields = self._fields
        points = self._result['points'] if fields['useGain'] else []
        gestures = self._result['gestures'] if fields['usePitch'] else []
        parameters = (fields['name'].strip(), fields['strength'], tuple(map(tuple, points)),
                      tuple(tuple(sorted(row.items())) for row in gestures))
        if self._recipe is None or parameters != self._recipe[0]:
            document = make_recipe(parameters[0], points, gestures, strength=fields['strength'])
            self._recipe = parameters, freeze_recipe(encode_document(document))
        return self._recipe[1]

    @Slot()
    def trialStyle(self):
        if self.worker.kind:
            return
        try:
            recipe = self._current_recipe()
            plan = self.tuning.plan_style_trial(recipe)
        except (ValueError, OSError) as error:
            self._notice(error)
            return
        self._trial = None

        def finish(result):
            self._trial = {'plan': plan, **result}
            self._notice('已试套。确认后应用到选区。' if result['hasEffect'] else result['summary'])

        self._command('trial', '正在试算目标选区…',
                      lambda stop, send: self.tuning.run_style_trial(plan, stop, send), finish)

    @Slot()
    def applyStyle(self):
        if self.worker.kind:
            return
        try:
            if not self._trial_is_current():
                raise ValueError('风格或目标选区已变化，请重新试套。')
            if not self._trial['hasEffect']:
                raise ValueError('当前配方在该选区未产生可写变化。')
            if self.tuning.apply_style_trial(self._trial['plan']):
                self._trial = None
                self.parent().navigate('tuning')
        except (ValueError, OSError) as error:
            self._notice(error)

    @Slot()
    def saveStyle(self):
        self._save_style()

    @Slot()
    def saveStyleDefault(self):
        if self._method == 'design' and self._template in self._factory_templates:
            self._save_style(template=self._template)

    def _save_style(self, *, template=None):
        if self.worker.kind:
            return
        try:
            recipe = self._current_recipe()
            draft = deepcopy(self._designs[template]) if template else None
        except (ValueError, OSError) as error:
            self._notice(error)
            return

        def work(stop, _send):
            snapshot = self.library.snapshot()
            _cancel(stop)
            entry = self.library.put_document(recipe['document'], expected_revision=snapshot['revision'])['entry']
            if template:
                atomic_json(self._style_default_path(template), recipe_reference(recipe))
            return entry

        def finish(entry):
            self._select(entry)
            self.refreshLibrary()
            if template:
                self._local_defaults[template] = draft, recipe
                self._invalid_defaults.discard(template)
                self._notice('已保存为本机默认风格。')
            else:
                self._notice('风格配方已添加到本机库，可从预设导出。')

        self._command('save-style', '正在处理本机预设库…', work, finish)

    @Slot()
    def restoreStyleDefault(self):
        template = self._template
        if self.worker.kind or self._method != 'design' or template not in self._factory_templates:
            return
        try:
            self._style_default_path(template).unlink(missing_ok=True)
        except OSError as error:
            self._notice(error)
            return
        self._local_defaults.pop(template, None)
        self._invalid_defaults.discard(template)
        self._designs[template] = self._factory_draft(template)
        self._connection_action = 'connection'
        self._trial = None
        self._notice('已恢复内置风格参数。')

    @Slot()
    def useStyleDefault(self):
        template = self._template
        saved = self._local_defaults.get(template)
        if self.worker.kind or self._method != 'design' or not saved or not self.tuning._can_edit_regions():
            return
        reference = recipe_reference(saved[1])

        def work(stop, _send):
            _cancel(stop)
            return self._read_style_default(reference)

        def finish(recipe):
            self.tuning.use_workshop_style(recipe, default_template=template)
            self.parent().navigate('tuning')

        self._command('use-default-style', '正在核验并应用预设…', work, finish)

    def _select(self, entry):
        self._selection = dict(entry)
        self.changed.emit()

    @Slot(str, str)
    def selectPreset(self, identifier, version):
        row = next((entry for entry in self.support.presetLibrary['entries']
                    if (entry['id'], entry['version']) == (identifier, version)), None)
        if row:
            try:
                self._select(row)
                self.support.inspectPreset(identifier, version)
            except (OSError, ValueError) as error:
                self._notice(error)

    def _selected_document(self, row):
        snapshot = self.library.get_snapshot(row['id'], row['version'])
        if snapshot['entry']['sha256'] != row['sha256']:
            raise ValueError('预设已变化，请重新选择。')
        return snapshot

    @Slot()
    def editSelectedStructure(self):
        row = self._selection
        if self.worker.kind or row.get('type') != 'style_recipe':
            return

        def work(stop, _send):
            _cancel(stop)
            document = self._selected_document(row)['document']
            if document['requires']['engine_contract'] != STYLE_STRUCTURE_CONTRACT:
                raise ValueError('此配方使用参考提取的相位包络。')
            return document

        def finish(document):
            from vwa.tuning.style_authoring import structure_draft

            if self._edited_preset_sha != row['sha256']:
                draft = structure_draft(document=document)
                draft['name'] = tr('{name} · 自定义').format(name=row['name'][:60])
                self._designs['library'] = draft
                self._edited_preset_sha = row['sha256']
            self.selectTemplate('library')
            self.setPane('style')

        self._command('open-recipe', '正在读取风格配方…', work, finish)

    @Slot()
    def useSelectedPreset(self):
        row = self._selection
        if self.worker.kind or row.get('type') != 'style_recipe':
            return
        if not self.tuning.project or not self.tuning._can_edit_regions():
            self._notice(ValueError('请先打开可以编辑的工程。'))
            return

        def work(stop, _send):
            snapshot = self._selected_document(row)
            _cancel(stop)
            return freeze_recipe(snapshot['raw'])

        def finish(recipe):
            self.tuning.use_workshop_style(recipe)
            self.parent().navigate('tuning')

        self._command('bind', '正在应用唱腔风格…', work, finish)

    @Property('QVariantMap', notify=boardChanged)
    def board(self):
        draft = self._board_mix()
        picked = self.tuning.project
        pitch = draft['pitch']
        return {
            'name': self._board_name, 'tags': self._board_tags, 'notice': self._board_notice,
            'sources': [{key: row[key] for key in ('id', 'title', 'weight')} for row in self._board_sources],
            'features': {
                'onset': pitch['onset']['cents'], 'connection': pitch['connection']['cents_per_semitone'],
                'vibrato': pitch['vibrato']['depth'], 'release': pitch['release']['cents'],
                'loudness': draft['controls']['loudness']['note']['release'],
                'onsetMs': round(pitch['onset']['seconds'] * 1000),
                'connectionMs': round(pitch['connection']['seconds'] * 1000),
                'vibratoMs': round(pitch['vibrato']['delay'] * 1000),
                'vibratoRate': pitch['vibrato']['rate'],
                'releaseMs': round(pitch['release']['seconds'] * 1000),
            },
            'canApply': bool(picked and self.tuning._targets),
            'hasProject': bool(picked), 'busy': bool(self.worker.kind),
        }

    @Property('QVariantList', notify=boardLibraryChanged)
    def boardLibrary(self):
        return self._board_rows

    @Property('QVariantList', constant=True)
    def boardTemplates(self):
        return list(self._factory_templates.values())

    @Slot()
    def refreshBoardLibrary(self):
        try:
            snapshot = self.library.snapshot()
            latest = {}
            for row in snapshot['entries']:
                if row['type'] != 'style_recipe' or row['id'].startswith('builtin.'):
                    continue
                previous = latest.get(row['id'])
                if previous and self._board_version(previous['version']) >= self._board_version(row['version']):
                    continue
                latest[row['id']] = row
            self._board_rows = list(latest.values())
            self.tuning._set_catalog(snapshot)
        except (OSError, ValueError, TypeError):
            self._board_notice = tr('未能读取唱腔风格库，请检查文件后再试。')
            self.boardChanged.emit()
        self.boardLibraryChanged.emit()

    @Slot()
    def newBoardStyle(self):
        if self.worker.kind:
            return
        self._board_name = self._board_tags = self._board_notice = ''
        self._board_sources, self._board_overrides = [], {}
        self._board_document, self._board_original_sources = None, []
        self.boardChanged.emit()

    @Slot(str, str)
    def editBoardText(self, field, value):
        if field == 'name':
            self._board_name = value
        elif field == 'tags':
            self._board_tags = value
        self.boardChanged.emit()

    @staticmethod
    def _board_controls(draft):
        pitch = draft['pitch']
        return {
            'onset': (pitch['onset'], 'cents', -240., 240., 1.),
            'connection': (pitch['connection'], 'cents_per_semitone', 0., 25., 1.),
            'vibrato': (pitch['vibrato'], 'depth', 0., 60., 1.),
            'release': (pitch['release'], 'cents', -240., 240., 1.),
            'loudness': (draft['controls']['loudness']['note'], 'release', -12., 12., 1.),
            'onsetMs': (pitch['onset'], 'seconds', 25., 300., .001),
            'connectionMs': (pitch['connection'], 'seconds', 25., 240., .001),
            'vibratoMs': (pitch['vibrato'], 'delay', 100., 800., .001),
            'vibratoRate': (pitch['vibrato'], 'rate', 4., 8., 1.),
            'releaseMs': (pitch['release'], 'seconds', 25., 400., .001),
        }

    def _board_mix(self):
        from vwa.tuning.style_authoring import structure_draft

        sources = [(row['weight'], row['shape']) for row in self._board_sources if row['weight'] > 0]
        total = sum(weight for weight, _ in sources)
        base = structure_draft()
        if total:
            lead = max(sources, key=lambda row: row[0])[1]

            def mix(current, inputs, fallback):
                result = {}
                for key, value in current.items():
                    if isinstance(value, dict):
                        result[key] = mix(value, [(weight, row[key]) for weight, row in inputs], fallback[key])
                    elif type(value) in (int, float):
                        result[key] = sum(weight * row[key] for weight, row in inputs) / total
                    else:
                        result[key] = fallback[key]
                return result

            base['pitch'] = mix(base['pitch'], [(w, row['pitch']) for w, row in sources], lead['pitch'])
            base['controls'] = mix(base['controls'], [(w, row['controls']) for w, row in sources], lead['controls'])
            base['timing'] = mix(base['timing'], [(w, row['timing']) for w, row in sources], lead['timing'])
            base['strength'], base['color'] = lead['strength'], lead['color']
        controls = self._board_controls(base)
        for field, value in self._board_overrides.items():
            row, key, _low, _high, scale = controls[field]
            row[key] = value * scale
        return base

    @Slot(str, float)
    def setBoardFeature(self, field, value):
        row = self._board_controls(self._board_mix()).get(field)
        if row and math.isfinite(value) and row[2] <= value <= row[3]:
            self._board_overrides[field] = value
            self.boardChanged.emit()

    def _add_board_source(self, title, kind, draft):
        from uuid import uuid4

        self._board_sources.append({'id': uuid4().hex, 'title': title, 'kind': kind, 'weight': 1., 'shape': draft})
        self._board_notice = ''
        self.boardChanged.emit()

    @Slot(str, float)
    def weightBoardSource(self, identity, weight):
        if math.isfinite(weight) and 0 <= weight <= 1:
            for row in self._board_sources:
                if row['id'] == identity:
                    row['weight'] = weight
                    self.boardChanged.emit()
                    return

    @Slot(str)
    def removeBoardSource(self, identity):
        self._board_sources = [row for row in self._board_sources if row['id'] != identity]
        self.boardChanged.emit()

    @Slot(str)
    def addBoardTemplate(self, key):
        from vwa.tuning.style_authoring import structure_draft

        if row := self._factory_templates.get(key):
            self._add_board_source(tr(row['label']), 'built_in', structure_draft(key))

    def _board_command(self, kind, notice, failure, work, finish):
        if self.worker.kind:
            return False
        self._board_notice = tr(notice)

        def done(value, error):
            self._board_notice = ''
            if error is None:
                try:
                    finish(value)
                except (OSError, TypeError, ValueError, KeyError):
                    self._board_notice = tr(failure)
            else:
                self._board_notice = tr(failure)
            self.boardChanged.emit()

        started = self.worker.start('workshop-' + kind, work, done, label=notice, route='tuning')
        self.boardChanged.emit()
        return started

    @Slot(QUrl, QUrl)
    def addBoardReference(self, project, audio):
        if not (project.isLocalFile() and audio.isLocalFile()):
            return
        path, wav = Path(project.toLocalFile()), Path(audio.toLocalFile())
        self._measure_board_source(path, wav, Path(wav).stem, None, None, None)

    @Slot()
    def addBoardSelection(self):
        seed = self.tuning.style_reference_seed()
        if not seed:
            return
        path, sha, track, span = seed
        if span[1] <= span[0]:
            span = self.tuning._left, self.tuning._left + self.tuning._span
        try:
            options = self.tuning._studio_options()
        except (ValueError, OSError):
            options = None
        self._measure_board_source(Path(path), None, Path(path).stem + ' · ' + tr('当前唱段'), sha, track, span, options)

    def _measure_board_source(self, path, audio, title, sha, track, span, options=None):
        def work(stop, send):
            from dataclasses import replace
            from vwa.tuning import tuning_workflow
            from vwa.tuning.style_authoring import adopt_reference_part, analyze_reference, structure_draft

            cancel = lambda: _cancel(stop)
            snapshot = tuning_workflow.read_source(path)
            if sha and sha != snapshot.sha256:
                raise ValueError('原工程已改变。')
            if options:
                output, _ = tuning_workflow.apply_snapshot(snapshot, options, cancel=cancel, progress=send)
                snapshot = replace(snapshot, data=output)
            measured = analyze_reference(path, track, span, audio=audio, audio_zero=None,
                                         pitch=True, snapshot=snapshot, cancel=cancel, progress=send)
            draft = structure_draft()
            for key, matches in (('loudness', 'points'), ('pitch', 'gestures')):
                if measured[matches]:
                    adopt_reference_part(draft, measured, key)
            for row in measured['positions']:
                kind = row['id']
                if kind in ('repeated', 'rising', 'falling') and row.get('adoptable'):
                    from vwa.tuning.style_authoring import adopt_reference_position
                    adopt_reference_position(draft, measured, kind)
            return draft

        self._board_command('source', '正在对齐素材和演唱音符…',
                            '未能提取唱腔。请确认干声和工程是同一段演唱，或换一个唱段。',
                            work, lambda draft: self._add_board_source(title, 'recording' if audio else 'project', draft))


    @Slot(bool)
    def saveBoardStyle(self, apply):
        from vwa.tuning.style_authoring import make_structure_recipe

        names = self._board_name.strip()[:80]
        if not names or self.worker.kind or (apply and not self.tuning._targets):
            return
        draft = self._board_mix()
        original = self._board_document
        keep_original = original and not self._board_overrides and any(
            row['kind'] == 'library' for row in self._board_sources
        ) and all(row['kind'] == 'library' and row['weight'] == 1 for row in self._board_sources)
        sources = [*self._board_original_sources, *(
            {'kind': row['kind'], 'name': row['title'][:120], 'weight': row['weight']}
            for row in self._board_sources if row['kind'] != 'library'
        )]
        tags = list(dict.fromkeys(value.strip()[:40] for value in self._board_tags.replace('，', ',').split(',')
                                  if value.strip()))[:16]

        def work(stop, _send):
            _cancel(stop)
            if keep_original:
                document = deepcopy(original)
                document['metadata']['name'] = names
            else:
                document = make_structure_recipe(names, draft, identifier=original['id'] if original else None)
            snapshot = self.library.snapshot()
            if original:
                versions = [self._board_version(row['version']) for row in snapshot['entries']
                            if row['id'] == original['id']]
                major, minor, patch = max(versions, default=self._board_version(original['version']))
                document['version'] = f'{major}.{minor}.{patch + 1}'
            document['metadata']['tags'] = tags
            self.library.put_document(document, expected_revision=snapshot['revision'], style_sources=sources)
            return document

        def finish(document):
            self._board_document = document
            self._board_notice = tr('已保存唱腔风格。')
            self.refreshBoardLibrary()
            if apply:
                self.applyBoardStyle(document['id'], document['version'])

        self._board_command('style-save', '正在保存唱腔风格…',
                            '未能保存风格。请填写名称并调整至少一项唱腔特征，再试一次。', work, finish)

    @staticmethod
    def _board_version(version):
        return tuple(map(int, version.split('-', 1)[0].split('+', 1)[0].split('.')))

    @Slot(str, str)
    def applyBoardStyle(self, identity, version):
        if self.tuning.applyStudioStyle(identity + '@' + version):
            self.parent().setTuningTab(0)

    @Slot(str, str)
    def editBoardStyle(self, identity, version):
        if self.worker.kind:
            return
        from vwa.tuning.style_authoring import adopt_reference_part, structure_draft

        try:
            snapshot = self.library.get_snapshot(identity, version)
            document = snapshot['document']
            payload = document['payload']
            raw = json.loads(snapshot['raw'])
            if 'timing' in payload:
                draft = structure_draft(document=document)
            else:
                draft = structure_draft()
                for row in payload.get('controls', []):
                    if row['channel'] == 'loudness':
                        adopt_reference_part(draft, {'points': row['points'], 'report': {'typical_note_seconds': 1}}, 'loudness')
                if gestures := payload.get('pitch', {}).get('gestures'):
                    adopt_reference_part(draft, {'gestures': gestures, 'report': {'typical_note_seconds': 1}}, 'pitch')
            self.newBoardStyle()
            self._board_document = document
            self._board_original_sources = raw.get('sources', [])
            self._board_name = document['metadata']['name']
            self._board_tags = ', '.join(document['metadata'].get('tags', []))
            self._add_board_source(self._board_name, 'library', draft)
        except (KeyError, OSError, ValueError, TypeError):
            self._board_notice = tr('未能打开这个唱腔风格。请重新选择文件。')
            self.boardChanged.emit()

    @Slot(QUrl)
    def importBoardStyle(self, url):
        if not url.isLocalFile():
            return
        from vwa.tuning.preset_documents import decode_document, document_digest

        def work(stop, _send):
            path = Path(url.toLocalFile())
            raw = read_regular_bytes(path)
            if decode_document(raw, allow_builtin=True)['type'] != 'style_recipe':
                raise ValueError('请选择唱腔风格。')
            _cancel(stop)
            self.library.import_file(path, expected_revision=self.library.snapshot()['revision'],
                                     expected_sha256=document_digest(raw))

        self._board_command('style-import', '正在导入唱腔风格…',
                            '未能导入风格。请重新选择可用的 .vwastyle 文件。', work,
                            lambda _value: self.refreshBoardLibrary())

    @Slot(str, str, str)
    def manageBoardStyle(self, action, identity, version):
        if action not in ('copy', 'delete') or self.worker.kind:
            return

        def work(stop, _send):
            revision = self.library.snapshot()['revision']
            _cancel(stop)
            if action == 'copy':
                name = self.library.get_document(identity, version)['metadata']['name'][:68]
                self.library.copy(identity, version, name=name + ' · ' + tr('副本'), expected_revision=revision)
            else:
                self.library.delete(identity, version, expected_revision=revision)

        self._board_command('style-library', '正在更新唱腔风格库…',
                            '未能更新风格库，请刷新后重试。', work, lambda _value: self.refreshBoardLibrary())

    @Slot(str, str, QUrl)
    def exportBoardStyle(self, identity, version, url):
        if not url.isLocalFile():
            return
        self._board_command('style-share', '正在导出 .vwastyle…',
                            '未能导出风格，请选择可写入的目录和新文件名。',
                            lambda _stop, _send: self.library.export_file(identity, version, url.toLocalFile()),
                            lambda _value: None)
