"""Phrase selection and orchestration for the tuning workspace."""
from dataclasses import replace
import logging
from pathlib import Path
import re
from types import SimpleNamespace

_LOG = logging.getLogger(__name__)

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from vwa.analysis.phrase_segmenter import format_note_lyrics, segment_vocal_phrases, tokenize_with_punctuation_map
from vwa.analysis.vocal_structure import local_score_scale, note_body_median_pitch, scale_aware_target
from vwa.app.i18n import tr
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.formats.host_capabilities import inspect_project_capabilities
from vwa.preparation import lyrics_sources
from vwa.state.project_state import load_confirmed_phrases, save_confirmed_phrases
from vwa.tuning import style_catalog
from vwa.tuning.preset_documents import freeze_recipe

_LATIN_SYLLABLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9']*['-]?$")
_FEATURE_LABELS = (
    ('pitch', '音高线', 'export_pitch'),
    ('loudness', '响度/力度', 'reference_dynamics'),
    ('breathiness', '气声', 'reference_breathiness'),
    ('tension', '张力', 'reference_tension'),
    ('voicing', '实声比例', 'reference_voicing'),
    ('falsetto', '真假声', 'reference_falsetto'),
)
_STYLE_SUMMARIES = {
    'gentle': '轻柔起音 · 稳态收束 · 适合主歌与抒情段',
    'sad': '长音收敛 · 句尾缓降 · 适合伤感与慢板',
    'bold': '轻快起音 · 清晰衔接 · 适合副歌与明快段',
}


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
    distillRequested = Signal()

    def __init__(self, tuning):
        super().__init__(tuning)
        self.tuning = tuning
        self.items = ()
        self.fixed, self.references = (), {}
        self.index = self.anchor = 0
        self.selected = set()
        self.track = ''
        self.lookup = None
        self._lookup_notice = ''
        self.clipboard = None
        from vwa.ui.quick_render_diff import QuickRenderDiff
        self._render_diff = QuickRenderDiff(self)
        tuning.reviewChanged.connect(self.refresh)
        tuning.reviewAudioChanged.connect(self.changed)
        tuning.regionsChanged.connect(self.changed)
        tuning.studioCurvesChanged.connect(self.changed)
        tuning._curve_worker.changed.connect(self.changed)
        tuning.selectionChanged.connect(self.follow)
        tuning.changed.connect(self.track_changed)
        tuning.changed.connect(self.changed)

    def install(self, data):
        self.fixed, self.references = data or ((), {})
        self.track = ''
        self.lookup = self.clipboard = None
        self._lookup_notice = ''
        self.refresh()

    def track_changed(self):
        if self.track != self.tuning._active:
            self.refresh()

    @property
    def voice(self):
        if not self.tuning.project:
            return 'lead'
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

    @Property(QObject, constant=True)
    def renderDiff(self):
        return self._render_diff

    @Property(int, notify=changed)
    def activeIndex(self):
        return self.index

    @Property(bool, notify=changed)
    def hasReferenceAudio(self):
        return self.tuning._resolve_phrase_audio_path() is not None

    @Property(str, notify=changed)
    def lookupNotice(self):
        return self._lookup_notice

    @Property(bool, notify=changed)
    def hasBackingTrack(self):
        if not self.tuning.project:
            return False
        review_tracks = self.tuning._review_tracks()
        if 'backing' in review_tracks:
            return True
        return len(self.tuning.tracks) >= 2

    @Property(bool, notify=changed)
    def pinyinDominant(self):
        if not self.tuning.project or not self.track:
            return False
        singable = [str(n.get('lyric', '') or '').strip() for n in self.notes()]
        singable = [s for s in singable if s and s not in ('-', '+', '+~', '+*', 'br', 'R')]
        if len(singable) < 4:
            return False
        latin = sum(1 for s in singable if _LATIN_SYLLABLE_RE.match(s))
        return latin / len(singable) >= 0.5

    @Property('QVariantList', notify=changed)
    def styleCards(self):
        cards = []
        for item in self.tuning.styles:
            sid = item.get('id')
            if not sid or sid == 'none':
                continue
            cards.append({
                'id': sid,
                'label': tr(style_catalog.style_region_label(sid)),
                'fullLabel': item.get('label', sid),
                'color': item.get('color') or style_catalog.style_color(sid) or '#7c6cf6',
                'summary': tr(_STYLE_SUMMARIES.get(sid, item.get('description', ''))),
                'isUser': False,
            })
        for item in self.tuning.studioStyles:
            cards.append({
                'id': item.get('id', ''),
                'label': item.get('label', ''),
                'fullLabel': item.get('label', ''),
                'color': '#7c6cf6',
                'summary': tr('个人蒸馏白盒风格卡'),
                'isUser': True,
            })
        return cards

    @Property('QVariantMap', notify=changed)
    def hostCapabilities(self):
        owner = self.tuning
        if not owner.project:
            return {'available': False, 'formatLabel': '', 'direct': [], 'approximated': [], 'unsupported': []}
        fmt = str(owner.project.project.get('format') or '').lower()
        sv2 = bool(owner.project.snapshot.score.geometry[1].sv2) if fmt == 'svp' and getattr(owner.project.snapshot, 'score', None) else None
        caps = inspect_project_capabilities(owner.project.snapshot.data, fmt, sv2_native=sv2)
        direct, approximated, unsupported = [], [], []
        for feat_key, zh_label, _opt_key in _FEATURE_LABELS:
            if feat_key == 'pitch':
                direct.append(tr(zh_label))
                continue
            f = caps.features.get(feat_key)
            if f is None or f.status == 'unsupported':
                unsupported.append(tr(zh_label))
            elif f.status == 'approximated':
                approximated.append(tr(zh_label))
            else:
                direct.append(tr(zh_label))
        fmt_label = fmt.upper() + (' (SV2)' if sv2 else ' (SV1)' if fmt == 'svp' else '')
        return {
            'available': True,
            'formatLabel': fmt_label,
            'direct': direct,
            'approximated': approximated,
            'unsupported': unsupported,
            'writable': bool(caps.writable_container),
        }

    @Property('QVariantList', notify=changed)
    def referenceChannelStates(self):
        owner = self.tuning
        if not owner.project:
            return []
        fmt = str(owner.project.project.get('format') or '').lower()
        sv2 = bool(owner.project.snapshot.score.geometry[1].sv2) if fmt == 'svp' and getattr(owner.project.snapshot, 'score', None) else None
        caps = inspect_project_capabilities(owner.project.snapshot.data, fmt, sv2_native=sv2)
        opts = owner._options
        rows = []
        for feat_key, zh_label, opt_key in _FEATURE_LABELS:
            if feat_key == 'pitch':
                rows.append({
                    'key': opt_key, 'feature': feat_key, 'label': tr(zh_label),
                    'checked': bool(opts.get('style_pitch', True)),
                    'supported': True, 'status': 'direct', 'note': '',
                })
                continue
            f = caps.features.get(feat_key)
            status = f.status if f else 'unsupported'
            supported = status in ('direct', 'approximated')
            note = '' if status == 'direct' else (tr('近似映射') if status == 'approximated' else tr('当前格式不支持'))
            rows.append({
                'key': opt_key, 'feature': feat_key, 'label': tr(zh_label),
                'checked': bool(opts.get(opt_key, feat_key == 'loudness')) and supported,
                'supported': supported, 'status': status, 'note': note,
            })
        return rows

    @Property('QVariantMap', notify=changed)
    def curvePreviewStatus(self):
        owner = self.tuning
        plot = owner._studio_plot or {}
        expr = owner._studio_expression or {}
        return {
            'busy': bool(owner._curve_worker.kind),
            'hasStylePitch': bool(plot.get('style')),
            'hasOriginalPitch': bool(plot.get('original')),
            'hasLoudness': bool(expr.get('loudness')),
            'hasTension': bool(expr.get('tension')),
            'hasBreathiness': bool(expr.get('breathiness')),
        }

    @Property(str, notify=changed)
    def expressionDensity(self):
        return str(self.tuning._options.get('expression_density', 'editable'))

    @Slot(str, bool)
    def setReferenceChannel(self, key, enabled):
        owner = self.tuning
        if not owner.project or owner._editing_blocked:
            return
        if key == 'export_pitch':
            owner.setStylePitch(bool(enabled))
        else:
            owner.setTuningOption(key, bool(enabled))
        owner.refreshCurvePreviewNow()
        self.changed.emit()

    @Slot(str)
    def setExpressionDensity(self, density):
        if density in ('editable', 'dense') and self.tuning.project and not self.tuning._editing_blocked:
            self.tuning.setTuningOption('expression_density', density)
            self.tuning.refreshCurvePreviewNow()
            self.changed.emit()

    @Property('QVariantList', notify=changed)
    def customRegionsSummary(self):
        rows = self.rows
        if not rows:
            return []
        groups = []
        for r in rows:
            if not r['isCustomStyle']:
                continue
            if groups and groups[-1]['label'] == r['style'] and groups[-1]['last'] + 1 == r['number']:
                groups[-1]['last'] = r['number']
                groups[-1]['indices'].append(r['number'])
            else:
                groups.append({
                    'label': r['style'],
                    'color': r['styleColor'],
                    'first': r['number'],
                    'last': r['number'],
                    'indices': [r['number']],
                })
        out = []
        for g in groups:
            span_text = f'第 {g["first"] + 1} 句' if g['first'] == g['last'] else f'第 {g["first"] + 1}–{g["last"] + 1} 句'
            out.append({
                'label': g['label'],
                'color': g['color'],
                'count': len(g['indices']),
                'rangeText': span_text,
                'first': g['first'],
                'last': g['last'],
            })
        return out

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
            score_text = format_note_lyrics(owner.project.notes[k]['lyric'] for k in p.note_ids if k in owner.project.notes)
            display_lyric = p.lyric_display or score_text
            has_ref = bool(p.lyric_display and p.source_tier != 'acoustic_fallback'
                           and _words(score_text) != _words(p.lyric_display))
            region = next((r for r in regions if r['start'] < p.end and r['end'] > p.start), None)
            if region and owner._region(region['id'])['recipe'].get('base'):
                region = None
            is_custom = region is not None
            label = region['label'] if region else tr('继承底色')
            style_color = region.get('color', '#7c6cf6') if region else ''
            if region and region['style'] == 'none' and owner._region(region['id'])['recipe'].get('source') == 'reference':
                label = tr('紧贴当前原唱')
                style_color = '#4f8ef7'
            results.append(dict(number=i, selected=i in self.selected, start=p.start, end=p.end,
                                time=f'{int(p.start // 60):02d}:{int(p.start % 60):02d}', lyric=display_lyric,
                                score=score_text, hasReferenceLyric=has_ref,
                                different=_words(score_text) != _words(display_lyric),
                                issues=issues[i], style=label, isCustomStyle=is_custom, styleColor=style_color))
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

    @Slot(int)
    def toggleSelect(self, index):
        if self.tuning.worker.kind or not 0 <= index < len(self.items):
            return
        self.tuning._review_notice = ''
        self.tuning.reviewFocusChanged.emit()
        if index in self.selected:
            if len(self.selected) > 1:
                self.selected.remove(index)
                if self.index == index:
                    self.index = min(self.selected)
        else:
            self.selected.add(index)
            self.index = index
            self.anchor = index
        self.tuning.stopReviewAudio()
        self.tuning.clearSelection()
        self.changed.emit()

    @Slot(str)
    def selectBatch(self, action):
        if self.tuning.worker.kind or not self.items:
            return
        total = len(self.items)
        if action == 'all':
            self.selected = set(range(total))
        elif action == 'only_active':
            self.selected = {self.index}
        elif action == 'invert':
            flipped = set(range(total)) - self.selected
            self.selected = flipped or {self.index}
            if self.index not in self.selected:
                self.index = min(self.selected)
        elif action == 'same_style':
            rows = self.rows
            if 0 <= self.index < len(rows):
                target_style = rows[self.index]['style']
                matched = {r['number'] for r in rows if r['style'] == target_style}
                if matched:
                    self.selected = matched
        else:
            return
        self.tuning.stopReviewAudio()
        self.tuning.clearSelection()
        self.changed.emit()

    @Slot('QVariantList')
    def selectIndices(self, indices):
        if self.tuning.worker.kind or not self.items:
            return
        valid = {int(i) for i in (indices or ()) if 0 <= int(i) < len(self.items)}
        if not valid:
            return
        self.selected = valid
        self.index = min(valid)
        self.anchor = self.index
        self.tuning.stopReviewAudio()
        self.tuning.clearSelection()
        self.changed.emit()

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
    def selectPhraseScope(self, scope):
        owner = self.tuning
        if not owner.project:
            return
        if scope == 'track':
            owner.clearSelection()
        elif scope == 'phrase' and self.current:
            ids = [k for k in self.current.note_ids if k in owner.project.notes]
            if ids:
                owner.selectNotes(ids)
        elif scope == 'from_note' and self.current:
            if len(owner._selected_notes) != 1:
                ids = [k for k in self.current.note_ids if k in owner.project.notes]
                if ids:
                    owner.selectNote(ids[0])

    @Slot(str, result=bool)
    def attachReferenceLyrics(self, text):
        raw = str(text or '').strip()
        if not raw or not self.tuning.project:
            self.tuning._review_blocked(tr('请先输入或搜索歌词。'))
            return False
        ref = self.lookup if (self.lookup and self.lookup.display_text.strip() == raw) else None
        if ref is None:
            ref = lyrics_sources.LyricReference(raw, [], {'provider': 'local', 'format': 'txt'}, raw)
        self._save([], ref)
        self._lookup_notice = tr('已挂钩汉字歌词对照并重新分句，原工程拼音未改动。')
        self.changed.emit()
        return True

    @Slot()
    def clearSelectedStyles(self):
        owner = self.tuning
        if not owner._can_edit_regions() or not self.selected:
            return
        spans = [(self.items[i].start, self.items[i].end) for i in sorted(self.selected) if 0 <= i < len(self.items)]
        kept = []
        for r in owner._regions:
            if r['track_id'] != self.track or r['recipe'].get('base'):
                kept.append(r)
                continue
            rec = r['recipe']
            if any(rec['start'] < b and rec['end'] > a for a, b in spans):
                continue
            kept.append(r)
        if len(kept) != len(owner._regions):
            owner._commit_regions(kept, '已恢复选中乐句继承底色，可撤销。')
            owner.refreshCurvePreviewNow()

    @Slot(str)
    def lookupLyrics(self, query):
        query = query.strip()
        if not query:
            return
        self._lookup_notice = tr('正在搜索网易云歌词…')
        self.changed.emit()

        def work(stop, send):
            try:
                identity = lyrics_sources.song_id(query)
            except ValueError:
                songs = lyrics_sources.search(query)
                fetched = None
                if songs:
                    try:
                        fetched = lyrics_sources.fetch(songs[0]['id'])
                    except (OSError, ValueError):
                        fetched = None
                return {'songs': songs, 'fetched': fetched}
            return {'songs': None, 'fetched': lyrics_sources.fetch(identity)}

        def done(result):
            self.tuning.state = 'ready'
            songs = result.get('songs')
            fetched = result.get('fetched')
            if songs is not None:
                if not songs:
                    self._lookup_notice = tr('未找到歌曲，可试试「歌名 + 歌手」或直接粘贴歌词。')
                    self.tuning._review_blocked(self._lookup_notice)
                self.songsFound.emit(songs)
            if fetched is not None:
                self.lookup = fetched
                fmt = str(fetched.origin.get('format') or '').upper()
                if fmt == 'YRC':
                    self._lookup_notice = tr('已载入网易云 YRC 歌词（含逐字时间轴）')
                elif fmt == 'LRC':
                    self._lookup_notice = tr('已载入网易云 LRC 歌词（含逐行时间轴）')
                else:
                    self._lookup_notice = tr('已载入参考歌词')
                self.lyricsFound.emit(fetched.display_text)
            elif songs:
                self._lookup_notice = tr('该版本暂无可用原文歌词，请切换下方其他版本。')
            self.changed.emit()

        def on_fail(error):
            self._lookup_notice = ('' if isinstance(error, InterruptedError)
                                   else tr('未能搜索歌词，请检查网络或直接粘贴歌词。'))
            self.changed.emit()

        if not self.tuning._command('lyrics', '正在查找歌曲版本…', work, done, on_error=on_fail):
            self._lookup_notice = tr('当前有其他调音操作正在进行，请稍后再搜词。')
            self.changed.emit()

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

    @staticmethod
    def _format_phrase_ranges(ordered):
        if not ordered:
            return ''
        spans = []
        start = prev = ordered[0] + 1
        for num in (i + 1 for i in ordered[1:]):
            if num == prev + 1:
                prev = num
            else:
                spans.append(str(start) if start == prev else f'{start}–{prev}')
                start = prev = num
        spans.append(str(start) if start == prev else f'{start}–{prev}')
        return '、'.join(spans[:4]) + ('…' if len(spans) > 4 else '')

    def _distill_ordered(self, ordered, custom_name=''):
        if not ordered:
            return
        owner = self.tuning
        spans = []
        previous = -2
        for i in ordered:
            p = self.items[i]
            if i == previous + 1:
                spans[-1] = spans[-1][0], p.end
            else:
                spans.append((p.start, p.end))
            previous = i
        board = owner.styleBoard
        if board.worker.kind:
            return owner._review_blocked(tr('请等待任务完成并处理草稿后再修正。'))
        stem = Path(owner._display_source).stem
        if custom_name:
            name = custom_name
        elif len(ordered) == 1:
            name = f'{stem} · {ordered[0] + 1}'
        else:
            name = f'{stem} · {self._format_phrase_ranges(ordered)}'
        board.learn_phrases(spans, name)
        self.distillRequested.emit()

    @Slot()
    def distill(self):
        ordered = [i for i in sorted(self.selected) if 0 <= i < len(self.items)]
        self._distill_ordered(ordered)

    @Slot('QVariantList', str)
    def distillIndices(self, indices, name=''):
        ordered = sorted({int(i) for i in (indices or ()) if 0 <= int(i) < len(self.items)})
        self._distill_ordered(ordered, str(name or '').strip())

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
            owner.refreshCurvePreviewNow()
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
        source = Path(owner._display_source or owner.project.project['path']).resolve()
        if owner._has_unsaved_local_edits():
            owner.saveStudioProjectInPlace(after_save=lambda target: self._open(host, target))
            return
        self._open(host, source)

    def _open(self, host, source):
        owner = self.tuning

        def work(stop, send):
            from vwa.app.vwa_io import replace_file
            from vwa.formats.project_convert_service import convert_project_file
            from vwa.state.project_state import song_writes
            from vwa.tuning import tuning_workflow as workflow

            source_path = Path(source).resolve()
            if host == 'folder':
                return source_path.parent
            if host == 'tlpx':
                from vwa.formats import tunelab_bridge
                target = source_path.with_name(f'{source_path.stem}.tlpx')
                if target.is_file() and target.resolve() != source_path:
                    workflow._backup_project_inplace(target)
                with song_writes.writing(target):
                    path = tunelab_bridge.ensure_tlpx_project(source_path, target)
                from vwa.app.common import load_config
                configured = str(load_config(False).get('tunelab_executable') or '')
                result = tunelab_bridge.open_project(path, configured_path=configured)
                if result.get('message'):
                    raise ValueError(result['message'])
                return None
            if source_path.suffix.lower() == '.' + host:
                return source_path
            target = source_path.with_name(f'{source_path.stem}.{host}')
            receipt = convert_project_file(source_path, host, source_path.parent, cancel=stop.is_set)
            produced = Path(receipt['outputs'][0]['path']).resolve()
            if produced != target.resolve():
                if target.is_file():
                    workflow._backup_project_inplace(target)
                with song_writes.writing(target):
                    replace_file(produced, target)
                return target
            return produced

        def finish(path):
            owner.state = 'ready'
            if path and not QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(str(path)))):
                owner._review_blocked(tr('系统未能打开工程。请先安装对应的虚拟歌手软件。'))

        owner._command('handoff', '正在导出虚拟歌手工程…', work, finish)

    @Slot('QVariantMap', result='QVariantMap')
    def previewHarmony(self, options):
        from vwa.tuning.harmony_generator import preview_harmony
        from vwa.tuning.harmony_native import HOSTS

        project = self.tuning.project
        if not project or project.snapshot.format not in HOSTS or not self.track:
            return {}
        clock = project.snapshot.score.geometry[1].clock
        notes = [SimpleNamespace(id=n['id'], pitch=n['pitch'], start_sec=n['start'], end_sec=n['end'],
                                 start_tick=clock.to_position(n['start']), end_tick=clock.to_position(n['end']))
                 for n in self.notes()]
        score = SimpleNamespace(tracks=[SimpleNamespace(notes=notes)], geometry=project.snapshot.score.geometry)
        try:
            return preview_harmony(score, phrases=[p.note_ids for p in self.items],
                                   phrase_indices=sorted(self.selected), **options)
        except (TypeError, ValueError):
            return {}

    @Slot('QVariantMap', result=bool)
    def generateHarmony(self, options):
        from uuid import uuid4
        from vwa.app.vwa_io import publish_without_overwrite
        from vwa.formats.project_io import read_source
        from vwa.tuning.harmony_native import write_harmony
        from vwa.tuning.tuning_workflow import export_current_project

        owner = self.tuning
        if not owner._can_edit_regions() or not self.previewHarmony(options).get('note_count'):
            return False
        if not owner._flush_draft():
            _LOG.warning('Draft cache flush failed before generateHarmony; continuing with live in-memory state')
        project, job, artifact = owner.project, owner.job, owner.artifact
        source = Path(owner._display_source or project.snapshot.path)
        path = source.with_name(f'{source.stem}-Harmony-{uuid4().hex[:8]}{source.suffix}')
        index = project.tracks[self.track]['index']
        positions = {n['id']: i for i, n in enumerate(self.notes())}
        groups = [[positions[k] for k in p.note_ids if k in positions] for p in self.items]
        selected = sorted(self.selected)
        try:
            export = owner._studio_options() if project.has_score_changes or owner._regions or owner._expression_gestures else None
        except ValueError as error:
            owner._error(error)
            return False
        amounts, gestures = dict(owner._studio_amounts), owner._expression_gestures

        def work(stop, send):
            staged = path.with_name(f'.vwa-{uuid4().hex}{path.suffix}')
            base = path.with_name(f'.vwa-{uuid4().hex}{path.suffix}')
            try:
                snap = project.snapshot
                if export:
                    export_current_project(source, project.sha256, export, base, amounts,
                                           expression_gestures=gestures, job=job, progress=send,
                                           snapshot_override=project.snapshot)
                    snap = read_source(base)
                notes = sorted(snap.score.tracks[index].notes, key=lambda n: n.start_tick)
                if len(notes) != len(positions):
                    raise ValueError('The edited note inventory changed during export.')
                phrases = [[notes[i].id for i in group] for group in groups]
                summary = write_harmony(snap, staged, track_index=index, phrases=phrases,
                                        phrase_indices=selected, **options)
                if stop.is_set():
                    raise InterruptedError()
                if not publish_without_overwrite(staged, path):
                    raise FileExistsError(path)
                return summary['track_index']
            finally:
                staged.unlink(missing_ok=True)
                base.unlink(missing_ok=True)

        def finish(number):
            songs = getattr(owner.parent(), 'songs', None)

            def record(active):
                if songs and hasattr(songs, 'record_stage_output'):
                    songs.record_stage_output('tuning', dict(active_project_path=str(active), last_export_path=str(path)),
                                              job=job or None, source=str(source))

            def undo():
                owner._load(str(source), job, artifact, after_load=lambda: record(source))

            def loaded():
                owner.focusTrack(next(key for key, row in owner.project.tracks.items() if row['index'] == number))
                owner._history.push_command(tr('生成和声轨'), undo,
                                            lambda: owner._load(str(path), job), skip_initial_redo=True)
                record(path)
                owner.changed.emit()

            owner.state = 'ready'
            owner._load(str(path), job, after_load=loaded)

        return owner._command('harmony', '生成和声轨', work, finish)
