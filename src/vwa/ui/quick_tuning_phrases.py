"""Phrase selection and orchestration for the tuning workspace."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from vwa.analysis.phrase_segmenter import segment_vocal_phrases, tokenize_with_punctuation_map
from vwa.analysis.vocal_structure import local_score_scale, note_body_median_pitch, scale_aware_target
from vwa.app.i18n import tr
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.preparation import lyrics_sources
from vwa.state.project_state import load_confirmed_phrases, save_confirmed_phrases
from vwa.tuning import style_catalog
from vwa.tuning.preset_documents import freeze_recipe


def load_phrase_data(job):
    if not job:
        return (), {}
    return load_confirmed_phrases(job), {
        voice: lyrics_sources.load_reference_lyrics(job, voice=voice) for voice in ('lead', 'backing')
    }


def _words(text):
    return tokenize_with_punctuation_map(text)[0]


class PhraseDirectory(QObject):
    changed = Signal()
    framed = Signal(int, int)
    songsFound = Signal('QVariantList')
    lyricsFound = Signal(str)

    def __init__(self, tuning):
        super().__init__(tuning)
        self.tuning = tuning
        self.items = ()
        self.fixed, self.references = (), {}
        self.index = self.anchor = 0
        self.selected = set()
        self.track = ''
        self.lookup = None
        self.clipboard = None
        tuning.reviewChanged.connect(self.refresh)
        tuning.regionsChanged.connect(self.changed)
        tuning.selectionChanged.connect(self.follow)
        tuning.changed.connect(self.track_changed)

    def install(self, data):
        self.fixed, self.references = data or ((), {})
        self.track = ''
        self.lookup = self.clipboard = None
        self.refresh()

    def track_changed(self):
        if self.track != self.tuning._active:
            self.refresh()

    @property
    def voice(self):
        return next((voice for voice, track in self.tuning._review_tracks().items()
                     if track == self.track), 'lead')

    @property
    def current(self):
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    def notes(self):
        return sorted((n for n in self.tuning.project.notes.values() if n['trackId'] == self.track),
                      key=lambda n: n['start'])

    def refresh(self):
        owner = self.tuning
        reset = self.track != owner._active or not self.track
        self.track = owner._active
        if not owner.project or not self.track:
            self.items = ()
            self.selected.clear()
            self.changed.emit()
            return
        ref = self.references.get('backing' if self.voice == 'backing' else 'lead')
        notes = self.notes()
        groups = segment_vocal_phrases(notes, track_id=self.track, confirmed_phrases=self.fixed,
                                       cues=ref.cues if ref else None, raw_text=ref.display_text if ref else '')
        # Rebind confirmed intervals after structural edits and reloads.
        self.items = tuple(replace(p, note_ids=tuple(n['id'] for n in notes if p.start <= n['start'] < p.end))
                           if p in self.fixed else p for p in groups)
        if reset:
            self.index = self.anchor = 0
            self.selected = {0} if self.items else set()
        self.index = max(0, min(self.index, len(self.items) - 1))
        self.anchor = min(self.anchor, max(0, len(self.items) - 1))
        self.selected.intersection_update(range(len(self.items)))
        if self.items:
            self.selected.add(self.index)
        self.changed.emit()
        if reset and self.current:
            self.frame()

    @Slot()
    def frame(self):
        p = self.current
        if not p:
            return
        owner = self.tuning
        pitches = [owner.project.notes[k]['pitch'] for k in p.note_ids if k in owner.project.notes]
        owner.setViewport(p.start - 1.5, p.end - p.start + 3.)
        self.framed.emit(min(pitches, default=60), max(pitches, default=60))

    @staticmethod
    def _card(recipe):
        doc = (recipe.get('style_recipe') or {}).get('document')
        return f"{doc['id']}@{doc['version']}" if doc else recipe['preset']

    @Property('QVariantMap', notify=changed)
    def defaults(self):
        if not self.tuning.project:
            return {}
        result = {}
        for voice, track in self.tuning._review_tracks().items():
            recipe = next((r['recipe'] for r in self.tuning._regions
                           if r['track_id'] == track and r['recipe'].get('base')), None)
            if recipe:
                result[voice] = 'soft' if recipe['source'] == 'blend' else self._card(recipe)
            else:
                result[voice] = 'soft' if voice == 'backing' else 'none'
        return result

    @Property('QVariantMap', notify=changed)
    def settings(self):
        if not self.current:
            return {}
        p = self.current
        recipe = next((r['recipe'] for r in self.tuning._regions if r['track_id'] == self.track
                       and r['recipe']['start'] <= p.start < r['recipe']['end']), None)
        if not recipe:
            return {}
        return dict(card=self._card(recipe), source=recipe.get('source', 'style'), strength=recipe['strength'],
                    pitch=recipe.get('pitch_amount', float(recipe['pitch'])), dynamics=recipe.get('dynamics', 1.),
                    adherence=recipe.get('adherence', 1.), transition=recipe.get('transition_ms', 100))

    @Property(int, notify=changed)
    def activeIndex(self):
        return self.index

    @Property('QVariantList', notify=changed)
    def rows(self):
        owner = self.tuning
        if not self.items or not owner.project:
            return []
        by_note = {key: i for i, p in enumerate(self.items) for key in p.note_ids}
        issues = [[] for _ in self.items]
        for item in owner.reviewItems:
            if item['trackId'] != self.track:
                continue
            i = by_note.get(item['note_id'])
            if i is None:
                i = min(range(len(self.items)), key=lambda j: max(0., self.items[j].start - item['start'],
                                                                   item['start'] - self.items[j].end))
            issues[i].append(item)
        results = []
        regions = [r for r in owner.regions if r['enabled'] and r['trackId'] == self.track]
        for i, p in enumerate(self.items):
            lyric = ''.join(owner.project.notes[k]['lyric'] for k in p.note_ids if k in owner.project.notes)
            region = next((r for r in regions if r['start'] < p.end and r['end'] > p.start), None)
            if region and owner._region(region['id'])['recipe'].get('base'):
                region = None
            label = region['label'] if region else tr('继承底色')
            if region and region['style'] == 'none' and owner._region(region['id'])['recipe'].get('source') == 'reference':
                label = tr('紧贴当前原唱')
            results.append(dict(number=i, selected=i in self.selected, start=p.start, end=p.end,
                                time=f'{int(p.start // 60):02d}:{int(p.start % 60):02d}', lyric=p.lyric_display,
                                score=lyric, different=_words(lyric) != _words(p.lyric_display),
                                issues=issues[i], style=label))
        return results

    @Slot(int, bool, bool)
    def select(self, index, extend=False, toggle=False):
        if self.tuning.worker.kind or not 0 <= index < len(self.items):
            return
        self.tuning._review_notice = ''
        self.tuning.reviewFocusChanged.emit()
        if extend:
            self.selected = set(range(min(self.anchor, index), max(self.anchor, index) + 1))
        elif toggle:
            self.selected.symmetric_difference_update({index})
            if not self.selected:
                self.selected.add(index)
            self.anchor = index
        else:
            self.selected = {index}
            self.anchor = index
        self.index = index if index in self.selected else min(self.selected)
        self.tuning.stopReviewAudio()
        self.tuning.clearSelection()
        self.changed.emit()
        self.frame()

    def follow(self):
        self.track_changed()
        keys = self.tuning._selected_notes
        if keys and self.current and keys[-1] not in self.current.note_ids:
            for i, p in enumerate(self.items):
                if keys[-1] in p.note_ids:
                    self.index = self.anchor = i
                    self.selected = {i}
                    self.changed.emit()
                    self.frame()
                    break

    def _save(self, phrases, reference=None):
        owner = self.tuning
        job, track = owner.job, self.track
        fixed = tuple(p for p in self.fixed if p.track_id != track) + tuple(phrases)
        voice = 'backing' if self.voice == 'backing' else 'lead'

        def work(stop, send):
            if reference:
                lyrics_sources.save_reference_lyrics(job, reference, voice=voice)
            save_confirmed_phrases(job, fixed)

        def done(_):
            self.fixed = fixed
            if reference:
                self.references[voice] = reference
            owner.state = 'ready'
            self.refresh()
            if self.current:
                self.frame()

        if not job:
            done(None)
        elif not owner._command('phrases', '正在保存乐句…', work, done):
            owner._review_blocked(tr('请等待任务完成并处理草稿后再修正。'))

    def can_realign(self, batch):
        if not batch['rows'] or batch['scopeMode'] != 'track' or batch.get('batchKind') != 'replace':
            return False
        text = batch.get('rawText', '').strip()
        if not text:
            return False
        ref = self.references.get('backing' if self.voice == 'backing' else 'lead')
        return (self.lookup and self.lookup.display_text == text and self.lookup != ref) or (
            any(c in text for c in '\n。！？!?，,、；;') and (not ref or ref.display_text != text))

    def realign(self, text):
        ref = self.lookup
        if not ref or ref.display_text != text:
            ref = lyrics_sources.LyricReference(text, [], {}, text)
        self._save([], ref)

    @Slot(str, float)
    def boundary(self, action, cursor):
        p = self.current
        if not p:
            return
        rows = list(self.items)
        i = self.index
        if action == 'reset':
            rows = []
        elif action == 'merge' and i + 1 < len(rows):
            other = rows[i+1]
            rows[i:i+2] = [replace(p, end=other.end, note_ids=p.note_ids + other.note_ids,
                                   lyric_display=p.lyric_display + other.lyric_display)]
        elif action == 'split' and len(p.note_ids) >= 2:
            notes = [self.tuning.project.notes[key] for key in p.note_ids]
            goal = cursor if p.start < cursor < p.end else (p.start + p.end) / 2
            j = min(range(1, len(notes)), key=lambda k: abs(notes[k]['start'] - goal))
            cut = notes[j]['start']
            count = len(_words(''.join(n['lyric'] for n in notes[:j])))
            text = p.lyric_display
            pos = next((k for k, char in enumerate(text) if _words(char) and len(_words(text[:k])) >= count), len(text))
            rows[i:i+1] = [replace(p, end=cut, note_ids=p.note_ids[:j], lyric_display=text[:pos]),
                           replace(p, start=cut, phrase_id=f'{p.phrase_id}@{cut}',
                                   note_ids=p.note_ids[j:], lyric_display=text[pos:])]
        else:
            return self.tuning._review_blocked(tr('无法在此处拆分或合并乐句。'))
        self._save(rows)

    @Slot(str)
    def lookupLyrics(self, query):
        query = query.strip()
        if not query:
            return

        def work(stop, send):
            try:
                identity = lyrics_sources.song_id(query)
            except ValueError:
                return lyrics_sources.search(query)
            return lyrics_sources.fetch(identity)

        def done(result):
            self.tuning.state = 'ready'
            if isinstance(result, list):
                if not result:
                    self.tuning._review_blocked(tr('没找到歌曲。可试试「歌名 + 歌手」，或输入歌曲 ID／链接。'))
                self.songsFound.emit(result)
            else:
                self.lookup = result
                self.lyricsFound.emit(result.display_text)

        self.tuning._command('lyrics', '正在查找歌曲版本…', work, done)

    def target_pitch(self, start, end, fallback=None):
        owner = self.tuning
        step = getattr(owner, '_reference_step', None)
        center = None
        if step and owner._reference_points:
            left = max(0, int(start / step))
            samples = [p[1] if p else float('nan')
                       for p in owner._reference_points[left:int(end / step) + 1]]
            center = note_body_median_pitch(samples, step, start - left * step, end - left * step)['median']
        if center is None:
            if fallback is None:
                raise ValueError(tr('当前音符没有可用的原唱音高。'))
            center = fallback
        scale = local_score_scale([SimpleNamespace(**n) for n in self.notes()], start, end)
        return max(0, min(127, scale_aware_target(center, end - start, scale)))

    @Slot(str, result=bool)
    def action(self, name):
        owner = self.tuning
        keys = owner._selected_notes
        if not keys:
            return owner._review_blocked(tr('请先选择音符。'))
        if not owner._review_ready():
            return False
        if reason := owner._score_block():
            return owner._review_blocked(tr(reason))
        try:
            if name == 'merge':
                if len(keys) == 1:
                    notes = self.notes()
                    i = next(i for i, n in enumerate(notes) if n['id'] == keys[0])
                    if i + 1 >= len(notes):
                        raise ValueError(tr('没有下一个音符。'))
                    owner.selectNotes([keys[0], notes[i+1]['id']])
                ok = owner.mergeSelectedNotes()
                if not ok and len(keys) == 1:
                    owner.selectNotes(list(keys))
            elif name == 'snap':
                notes = owner.project.notes
                changes = {k: {'pitch': self.target_pitch(notes[k]['start'], notes[k]['end'])} for k in keys}
                if all(notes[k]['pitch'] == change['pitch'] for k, change in changes.items()):
                    raise ValueError(tr('已对齐原唱音高。'))
                ok = owner._commit_notes(changes, '已对齐原唱音高。')
            else:
                ok = owner.transposeSelectedNotes(int(name))
            if not ok:
                raise ValueError(owner.message if owner.state == 'failed' else tr('工程受保护或修正无法无损写入。'))
            owner._review_notice = ''
            owner.reviewFocusChanged.emit()
            return True
        except (ValueError, KeyError, StopIteration) as error:
            return owner._review_blocked(tr(str(error)) or tr('请先选择音符。'))

    @Slot()
    def distill(self):
        if not self.selected:
            return
        owner = self.tuning
        spans = []
        previous = -2
        for i in sorted(self.selected):
            p = self.items[i]
            if i == previous + 1:
                spans[-1] = spans[-1][0], p.end
            else:
                spans.append((p.start, p.end))
            previous = i
        board = owner.styleBoard
        if board.worker.kind:
            return owner._review_blocked(tr('请等待任务完成并处理草稿后再修正。'))
        board.learn_phrases(spans, f"{Path(owner._display_source).stem} · {self.index + 1}")
        owner.studio.setTuningTab(1)

    @Slot(str, 'QVariantMap')
    def apply(self, scope, settings):
        owner = self.tuning
        if not owner._can_edit_regions() or not self.current:
            return owner._review_blocked(tr('请先选择乐句。'))
        if scope == 'copy':
            source = next((r['recipe'] for r in owner._regions if r['track_id'] == self.track
                           and r['recipe']['start'] <= self.current.start < r['recipe']['end']), None)
            if not source:
                return owner._review_blocked(tr('请先为当前乐句设置风格。'))
            self.clipboard = {k: v for k, v in source.items() if k not in ('track_index', 'start', 'end')}
            self.clipboard['base'] = False
            self.changed.emit()
            return
        if scope == 'paste':
            if self.clipboard:
                self._apply_regions(scope, self.clipboard)
            return
        source = settings['source']
        card = settings['card'] if source != 'reference' else 'none'
        brush = dict(source=source, strength=settings['strength'], pitch_amount=settings['pitch'],
                     dynamics=settings['dynamics'], transition_ms=settings['transition'],
                     adherence=settings['adherence'], base=scope in ('lead', 'backing'))
        if card in style_catalog.VISIBLE_STYLES:
            brush.update(preset=card, pitch=source == 'reference' or style_catalog.style_pitch_default(card))
            self._apply_regions(scope, brush)
        else:
            row = owner._presets.get(card)
            if not row:
                return owner._review_blocked(tr('请选择一种风格。'))

            def work(stop, send):
                return freeze_recipe(owner._library.get_snapshot(row['id'], row['version'])['raw'])

            def finish(recipe):
                from vwa.tuning.style_patch import recipe_has_pitch
                brush.update(preset='none', pitch=recipe_has_pitch(recipe), style_recipe=recipe)
                self._apply_regions(scope, brush)

            owner._command('style', '正在更新唱腔风格库…', work, finish)

    @Property(bool, notify=changed)
    def canPaste(self):
        return bool(self.clipboard)

    def _apply_regions(self, scope, brush):
        owner = self.tuning
        project = owner.project
        base = scope in ('lead', 'backing')
        track = owner._review_tracks().get(scope) if base else self.track
        if not track:
            return owner._review_blocked(tr('找不到对应的工程声部。'))
        spans = [(project.minimum, project.maximum)] if base else [
            (self.items[i].start, self.items[i].end) for i in sorted(self.selected)]
        try:
            additions = [project.region(track, a, b, brush) for a, b in spans]
            if not all(additions):
                raise ValueError(tr('请先选择音符。'))
            if base:
                kept = [r for r in owner._regions if r['track_id'] != track or not r['recipe'].get('base')]
                rows = project.overlay_regions(additions, kept)
            else:
                rows = project.overlay_regions(owner._regions, additions)
            if track not in owner._selected:
                owner.toggleTrack(track)
            if brush.get('source') != 'style' and owner._studio_reference and not owner._studio_reference_reason():
                owner.setStudioModeKey('reference')
            owner._commit_regions(rows, '已更新片段唱腔风格，可撤销。')
            owner._review_notice = ''
            owner.reviewFocusChanged.emit()
        except (ValueError, KeyError, TypeError) as error:
            owner._review_blocked(tr(str(error)))

    @Slot(str)
    def handoff(self, host):
        owner = self.tuning
        if not owner.project or owner.worker.kind:
            return
        if host == 'folder':
            self._open(host, Path(owner.lastExportPath or owner._display_source))
            return
        # Hand off a fresh verified copy, even when an older export exists.
        from uuid import uuid4
        source = Path(owner._display_source)
        path = source.with_name(f'{source.stem}-VWA-{uuid4().hex[:8]}{source.suffix}')
        owner.exportStudioProject(QUrl.fromLocalFile(str(path)), after_export=lambda target: self._open(host, target))

    def _open(self, host, source):
        owner = self.tuning

        def work(stop, send):
            from vwa.formats.project_convert_service import convert_project_file
            if host == 'folder':
                return source.parent
            if host == 'tlpx':
                from vwa.formats import tunelab_bridge
                from uuid import uuid4
                path = tunelab_bridge.ensure_tlpx_project(source, source.with_name(f'{source.stem}-{uuid4().hex[:6]}.tlpx'))
                from vwa.app.common import load_config
                configured = str(load_config(False).get('tunelab_executable') or '')
                result = tunelab_bridge.open_project(path, configured_path=configured)
                if result.get('message'):
                    raise ValueError(result['message'])
                return None
            if source.suffix.lower() == '.' + host:
                return source
            receipt = convert_project_file(source, host, source.parent, cancel=stop.is_set)
            return Path(receipt['outputs'][0]['path'])

        def finish(path):
            owner.state = 'ready'
            if path and not QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(str(path)))):
                owner._review_blocked(tr('系统未能打开工程。请先安装对应的虚拟歌手软件。'))

        owner._command('handoff', '正在导出虚拟歌手工程…', work, finish)

