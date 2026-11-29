"""The style board used by the active tuning workspace."""

from copy import deepcopy
import json
import math
from pathlib import Path

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot

from vwa.app.i18n import tr
from vwa.tuning.preset_documents import read_regular_bytes
from vwa.tuning.tuning_timeline import stop_check


class QuickStyleBoard(QObject):
    boardChanged = Signal()
    boardLibraryChanged = Signal()

    def __init__(self, tuning):
        super().__init__(tuning)
        from vwa.tuning.style_authoring import structure_templates

        self.tuning, self.worker, self.library = tuning, tuning.worker, tuning._library
        self._factory_templates = {row['id']: row for row in structure_templates()}
        self._board_name = self._board_tags = self._board_notice = ''
        self._board_sources, self._board_rows = [], []
        self._board_overrides = {}
        self._board_document, self._board_original_sources = None, []
        self.tuning.changed.connect(self.boardChanged)
        self.worker.changed.connect(self.boardChanged)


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

        started = self.worker.start('style-board-' + kind, work, done, label=notice, route='tuning')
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

            cancel = lambda: stop_check(stop)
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
            stop_check(stop)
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
            self.tuning.parent().setTuningTab(0)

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
            stop_check(stop)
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
            stop_check(stop)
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
