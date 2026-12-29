"""Quick tuning lyric batch assistant, review panel, review audio preview, and reference transport."""

import math
from pathlib import Path
import re
from time import monotonic
from PySide6.QtCore import QUrl, Slot
from vwa.app.i18n import tr
from vwa.tuning import tuning_engine as engine
from vwa.tuning.tuning_score_edits import normalize_edits, plan_merge_notes
from vwa.tuning.tuning_timeline import (ProjectNotes, batch_lyric_row)
_REVIEW_CATEGORIES = {
    'score_anomaly': ('pitch', '音高偏差'),
    'octave_or_pitch': ('pitch', '音高偏差'), 'mild_pitch_offset': ('pitch', '轻微音高偏差'),
    'falsetto_flip': ('pitch', '真假声转换'), 'ghost_note': ('split_ghost', '幽灵碎音'),
    'over_segmented': ('split_ghost', '可能多切'), 'under_segmented': ('split_ghost', '可能少切'),
    'short_ornament': ('split_ghost', '短装饰音'), 'missed_syllable': ('lyric_gap', '可能漏音'),
    'lyric_suspect': ('lyric_gap', '歌词待核对'),
    'tone3_high_peak': ('tone_clash', '上声顶高倒字'),
    'tone4_steep_rise': ('tone_clash', '去声逆升倒字'),
    'tone2_steep_drop': ('tone_clash', '阳平逆坠倒字'),
    'cantonese_tone_clash': ('tone_clash', '粤语倒字冲突'),
    'cantonese_tone_mild': ('tone_clash', '粤语轻度协音'),
    'checked_tone_too_long': ('tone_clash', '入声过长'),
}
_REVIEW_FIXES = frozenset(('rescue_tone_pitch', 'set_pitch', 'delete_note', 'merge_next', 'split_note', 'insert_note'))


def _tone_review_reason(issue):
    cat = issue.get('category', '')
    if cat == 'checked_tone_too_long':
        ms = round(float(issue.get('duration') or 0) * 1000)
        return tr('入声时长过长（{0} ms），可适当收短音符。').format(ms)
    delta = int(issue.get('delta_pitch') or 0)
    sign = f'+{delta}' if delta > 0 else str(delta)
    cands = '/'.join(str(t) for t in (issue.get('candidate_tones') or ()))
    hint = tr(issue['rescue_hint']) if issue.get('rescue_hint') else ''
    parts = [tr('音程 {0} 半音').format(sign)]
    if cands:
        parts.append(tr('可换 {0} 声').format(cands))
    if hint:
        parts.append(hint)
    return ' · '.join(parts)


class QuickTuningReviewMixin:
    """Vertical controller slice extracted from quick_tuning.py."""

    _review_receipt = False

    def request_negotiation(self):
        self._review_receipt = True
        self.setReviewPanelOpen(False)
        self.showNegotiation.emit()

    @Slot(result=bool)
    def takeNegotiationRequest(self):
        requested = self._review_receipt
        self._review_receipt = False
        return requested

    def _batch_scope(self):
        return self.project, self._active, self._start, self._end, self._selected_notes

    def _invalidate_lyric_batch(self):
        if self._lyric_batch is not None:
            self._lyric_batch['scope'] = None

    def _lyric_batch_request(self):
        scope = self._batch_scope()
        track = self.project.tracks.get(self._active, {}).get('name', '') if self.project else ''
        _, _, start, end, selected = scope
        if selected:
            scope_mode = 'from_note' if len(selected) == 1 else 'selected'
        elif end > start:
            scope_mode = 'range'
        else:
            scope_mode = 'track'
        return {'scope': scope, 'scopeMode': scope_mode, 'track': track, 'rows': [], 'extra': [],
                'reason': self._score_block()}

    @staticmethod
    def _lyric_batch_rows(scope, text, mode, job=None, *, repeat=False, split_by_char=True,
                          batch_kind='replace', overflow='truncate', tail='keep'):
        project, track, start, end, selected = scope
        language = ''
        if job and text and mode == 'auto':
            from vwa.preparation.preparation_languages import load_preparation_request
            try:
                language = load_preparation_request(job).get('language', '')
            except (OSError, ValueError, TypeError):
                pass
        try:
            if batch_kind == 'compare':
                rows, stats = project.lyric_compare(
                    track, start, end, text, selected=selected, mode=mode, language=language)
                return {'rows': rows, 'extra': [], 'batchKind': 'compare', 'compareStats': stats, 'reason': ''}
            rows, extra = project.lyric_batch(
                track, start, end, text, selected=selected, mode=mode, language=language,
                repeat=bool(repeat), split_by_char=bool(split_by_char),
                overflow=overflow, tail=tail)
            return {'rows': rows, 'extra': extra, 'batchKind': 'replace', 'compareStats': {}, 'reason': ''}
        except ValueError as error:
            return {'reason': str(error), 'batchKind': batch_kind, 'compareStats': {}}

    @Slot(str, result='QVariantMap')
    @Slot(str, str, bool, bool, result='QVariantMap')
    @Slot(str, str, bool, bool, str, str, str, result='QVariantMap')
    def previewLyricBatch(self, text, mode='auto', repeat=False, split_by_char=True,
                          batch_kind='replace', overflow='truncate', tail='keep'):
        review = self._lyric_batch_request()
        review['rawText'] = text
        review['batchKind'] = batch_kind
        review['compareStats'] = {}
        if not review['reason'] and not self._editing_blocked:
            review.update(self._lyric_batch_rows(
                review['scope'], text, mode, self.job, repeat=repeat, split_by_char=split_by_char,
                batch_kind=batch_kind, overflow=overflow, tail=tail))
        self._lyric_batch = review
        self.changed.emit()
        return self.lyricBatch

    @Slot(str, str, result=bool)
    @Slot(str, str, bool, bool, result=bool)
    @Slot(str, str, bool, bool, str, str, str, result=bool)
    def requestLyricBatch(self, text, mode, repeat=False, split_by_char=True,
                          batch_kind='replace', overflow='truncate', tail='keep'):
        if self._editing_blocked:
            return False
        review = self._lyric_batch_request()
        review['rawText'] = text
        review['batchKind'] = batch_kind
        review['compareStats'] = {}
        self._lyric_batch = review
        if review['reason']:
            self.changed.emit()
            return True

        scope, job = review['scope'], self.job

        def work(stop, _send):
            if stop.is_set():
                raise InterruptedError()
            result = self._lyric_batch_rows(
                scope, text, mode, job, repeat=repeat, split_by_char=split_by_char,
                batch_kind=batch_kind, overflow=overflow, tail=tail)
            if stop.is_set():
                raise InterruptedError()
            return result

        def finish(value, error):
            if self._lyric_batch is not review:
                return
            review['pending'] = False
            if error is None:
                review.update(value)
            elif isinstance(error, InterruptedError):
                review['reason'] = '已取消歌词配对。'
            else:
                review['reason'] = '歌词配对失败，请重试。'
            self.changed.emit()

        review['pending'] = True
        started = self.worker.start('tuning-lyrics', work, finish, label=tr('正在配对歌词…'))
        if not started:
            review['pending'] = False
        self.changed.emit()
        return started

    @Slot(QUrl, result=bool)
    def exportLyricBatchCsv(self, url):
        review = self._lyric_batch
        if not review or not review.get('rows') or not url.isLocalFile():
            return False
        from vwa.tuning.lyric_alignment_diff import export_lyric_diff_csv
        try:
            target = export_lyric_diff_csv(review['rows'], url.toLocalFile())
        except OSError as error:
            self._notice(f'导出歌词对照表失败：{error}', 'warning')
            return False
        self._notice(f'已导出歌词对照表：{target.name}', 'success')
        return True

    @Slot(str, str)
    def reviseLyricBatch(self, identity, text):
        review = self._lyric_batch
        if review and review['scope'] == self._batch_scope() and not self._editing_blocked:
            for index, row in enumerate(review['rows']):
                if row['id'] == identity and not row['preserved']:
                    note = self.project.notes[identity]
                    review['rows'][index] = {**batch_lyric_row(self.project, note, text[:300]),
                                             'overlap': row['overlap']}
                    self.changed.emit()
                    break

    @Slot(result=bool)
    def applyLyricBatch(self):
        status = self.lyricBatch
        if not status.get('canApply'):
            return False
        if not status['changes']:
            self._phrases.realign(self._lyric_batch['rawText'])
            self.dismissLyricBatch()
            return True
        try:
            edits = self.project.score_editor.update_many(self.project.note_edits, {
                row['id']: {'lyric': row['after'].strip()} for row in self._lyric_batch['rows'] if row['changed']})
            project = self.project.with_note_edits(edits)
        except ValueError as error:
            self._lyric_batch['reason'] = str(error)
            self.changed.emit()
            return False
        self._record_edit()
        batch = self._lyric_batch
        self._lyric_batch = None
        self._edit_issue = None
        self._replace_edits(project, self._regions, '整句歌词已更新，可一次撤销。')
        self._review_resolved |= self._review_draft_resolutions()
        if batch['scopeMode'] == 'track' and batch['batchKind'] == 'replace':
            self._phrases.realign(batch['rawText'])
        self.reviewChanged.emit()
        return True

    @Slot()
    def dismissLyricBatch(self):
        if self._lyric_batch is not None:
            self._lyric_batch = None
            self.changed.emit()

    def _remember_edit_issue(self, identity, error):
        if self.project and identity in self.project.notes:
            self._edit_issue = self.project, identity, str(error)
            self.editingIssuesChanged.emit()

    def _review_tracks(self):
        if not self.project:
            return {}
        from vwa.analysis.voice_roles import EXTRA_VOICE_RE
        tracks = sorted(self.project.tracks.values(), key=lambda row: row['index'])
        voices = {}
        for track in tracks:
            binding = self._prepared_reference.get('sources', {}).get(track['index'], {})
            name = track['name'].casefold()
            bound_voice = binding.get('voice') if isinstance(binding, dict) else ''
            extra_match = re.search(r'\bvocal[_\s]+([3-9]|[1-9]\d+)\b', name)
            inferred_extra = f'vocal_{extra_match.group(1)}' if extra_match else ''
            voice = (bound_voice if isinstance(bound_voice, str) and (
                bound_voice in ('lead', 'backing', 'vocals') or EXTRA_VOICE_RE.fullmatch(bound_voice)
            ) else '') or next((key for key, labels in (
                ('backing', ('backing', 'harmony', '和声', 'コーラス')),
                ('lead', ('lead', '主唱', 'メイン')),
                ('vocals', ('vocals', '人声')),
            ) if any(label in name for label in labels)), '') or inferred_extra
            if voice:
                voices.setdefault(voice, track['id'])
        unassigned = [track['id'] for track in tracks if track['id'] not in voices.values()]
        for voice in ('lead', 'backing'):
            if voice not in voices and unassigned:
                voices[voice] = unassigned.pop(0)
        for index, track_id in enumerate(unassigned, start=3):
            voices.setdefault(f'vocal_{index}', track_id)
        if len(tracks) == 1:
            voices.setdefault('vocals', tracks[0]['id'])
            if 'vocals' in voices and 'backing' not in voices:
                voices.setdefault('lead', tracks[0]['id'])
        return voices

    @staticmethod
    def _match_review_note(notes, start, pitch=None, *, exclude=''):
        eligible = (note for note in notes if note['id'] != exclude and abs(note['start'] - start) <= .08
                    and (pitch is None or abs(note['pitch'] - pitch) <= 1))
        return min(eligible, key=lambda note: (abs(note['start'] - start),
                   abs(note['pitch'] - pitch) if pitch is not None else 0, note['id']), default={}).get('id', '')

    def _install_review(self, report, sources, phrase_data=None):
        self.stopReviewAudio()
        self._review_sources, self._review_items = sources, {}
        self._review_panel_open = False
        self._review_filter, self._review_active, self._review_notice = 'all', '', ''
        self._review_item_errors = {}
        self._review_audio_mode = 'dry'
        summary = report.get('review_summary')
        self._review_summary = summary if isinstance(summary, dict) else {}
        raw = report.get('review_items')
        if self.project and isinstance(raw, list) and raw:
            voices = self._review_tracks()
            editor = self.project.score_editor
            originals, live = {}, {}
            for note in self.project.notes.values():
                live.setdefault(note['trackId'], []).append(note)
            if editor is not None:
                for identity, row in editor.rows.items():
                    originals.setdefault(row['track_id'], []).append(
                        {'id': identity, 'start': row['start_seconds'], 'pitch': row['pitch']})
            ordered = sorted((row for row in raw if isinstance(row, dict)),
                             key=lambda row: row.get('tier') == 'secondary')
            for index, row in enumerate(ordered):
                try:
                    start, end, pitch = float(row['start']), float(row['end']), int(row['pitch'])
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
                if not (0 <= start < end < math.inf and 0 <= pitch <= 127):
                    continue
                from vwa.analysis.voice_roles import EXTRA_VOICE_RE
                voice = row.get('voice')
                if not isinstance(voice, str) or (
                        voice not in ('lead', 'backing', 'vocals') and not EXTRA_VOICE_RE.fullmatch(voice)):
                    voice = 'lead'
                track_id = voices.get(voice, '')
                category = str(row.get('category') or 'legacy')
                action = row.get('suggested_action')
                action = action if isinstance(action, dict) else {}
                gap = category == 'missed_syllable'
                candidates = originals.get(track_id) or live.get(track_id, ())
                note_id = '' if gap else (self._match_review_note(candidates, start, pitch)
                                           or self._match_review_note(live.get(track_id, ()), start, pitch))
                partner_start = action.get('partner_start')
                partner = (self._match_review_note(candidates, partner_start, exclude=note_id)
                           if type(partner_start) in (int, float) else '')
                item_id = str(row.get('id') or f'{voice}:review:{index}')
                if item_id in self._review_items:
                    item_id = f'{item_id}:{index}'
                insert_id = 'ins_' + engine.digest([item_id])[:20]
                tags = row.get('secondary_tags')
                group, label = _REVIEW_CATEGORIES.get(category, ('all', '音符待核对'))
                self._review_items[item_id] = {
                    'id': item_id, 'phrase_id': row.get('phrase_id', ''), 'start': start, 'end': end, 'pitch': pitch, 'voice': voice,
                    'trackId': track_id, 'category': category, 'group': group, 'label': label,
                    'tier': 'secondary' if row.get('tier') == 'secondary' else 'high',
                    'severity': str(row.get('severity') or 'medium'), 'note_id': note_id, 'partner': partner,
                    'lyric': str(row.get('lyric') or ''), 'reason': str(row.get('reason') or ''),
                    'tags': [label for key, (_, label) in _REVIEW_CATEGORIES.items() if isinstance(tags, list) and key in tags],
                    'action': action, 'insert_id': insert_id,
                }
        self._review_end = max((row['end'] + .15 for row in self._review_items.values()
                                if row['category'] == 'missed_syllable' and row['trackId']), default=0.)
        self._review_resolved = self._review_draft_resolutions()
        self._phrases.install(phrase_data)
        self._append_tone_review_items()
        self.reviewChanged.emit()
        self.reviewFocusChanged.emit()
        self.reviewAudioChanged.emit()

    def _append_tone_review_items(self):
        if not self.project:
            return
        from vwa.analysis.tone_alignment import analyze_tone_alignment
        from vwa.tuning.harmony_native import HOSTS
        from vwa.tuning.tuning_native_pitch import editor_tone_sampler

        lang = 'auto'
        if self.job:
            req_path = Path(self.job) / 'request.json'
            if req_path.is_file():
                from vwa.preparation.preparation_languages import load_preparation_request
                try:
                    hint = str(load_preparation_request(self.job).get('language') or '').strip().lower()
                    if hint in ('zh', 'yue'):
                        lang = hint
                    elif hint and hint != 'auto':
                        return
                except (OSError, ValueError, TypeError):
                    pass
        voices = self._review_tracks()
        track_to_voice = {tid: voice for voice, tid in voices.items()}
        fmt = (self.project.project or {}).get('format', '')
        sampler = editor_tone_sampler(self.project) if fmt in HOSTS else None
        refs = getattr(self._phrases, 'references', {}) or {}
        by_track = {}
        for note in self.project.notes.values():
            by_track.setdefault(note['trackId'], []).append(note)
        for tid, raw_notes in by_track.items():
            notes = sorted(raw_notes, key=lambda n: n['start'])
            if len(notes) < 2:
                continue
            voice = track_to_voice.get(tid, 'lead')
            ref = refs.get('backing' if voice == 'backing' else 'lead') or refs.get('lead')
            ref_text = ref.display_text if ref else None
            try:
                res = analyze_tone_alignment(
                    notes, language=lang, reference_text=ref_text,
                    pitch_sampler=sampler, include_rescued=False,
                )
            except (OSError, ValueError, TypeError):
                continue
            if res.get('status') != 'ok':
                continue
            detected = res.get('language')
            for idx, issue in enumerate(res.get('issues') or ()):
                sev = issue.get('severity', 'medium')
                if detected == 'zh' and sev != 'high':
                    continue
                cat = issue.get('category', 'tone3_high_peak')
                group, label = _REVIEW_CATEGORIES.get(cat, ('tone_clash', '倒字协音'))
                item_id = f'tone:{tid}:{issue["note_id"]}:{cat}:{idx}'
                if item_id in self._review_items:
                    continue
                action = {}
                if fmt in HOSTS and cat != 'checked_tone_too_long':
                    action = dict(type='rescue_tone_pitch', tone=issue['tone'], language=detected,
                                  delta_pitch=issue.get('delta_pitch', 0), intensity='standard')
                self._review_items[item_id] = {
                    'id': item_id, 'phrase_id': '', 'start': float(issue['start']), 'end': float(issue['end']),
                    'pitch': int(issue['pitch']), 'voice': voice, 'trackId': tid,
                    'category': cat, 'group': group, 'label': label,
                    'tier': 'high' if sev == 'high' else 'secondary', 'severity': sev,
                    'note_id': issue['note_id'], 'partner': issue.get('prev_note_id', ''),
                    'lyric': str(issue.get('lyric') or ''), 'reason': _tone_review_reason(issue),
                    'tags': [], 'action': action, 'insert_id': '',
                }

    def _review_draft_resolutions(self):
        resolved = set()
        for row in self._review_items.values():
            action = row['action']
            kind = action.get('type')
            note = self.project.notes.get(row['note_id'], {})
            patch = self.project.note_patches.get(row['note_id'], {})
            if ((kind == 'insert_note' and row['insert_id'] in self.project.notes)
                    or (kind == 'set_pitch' and note and note['pitch'] == action.get('pitch') != row['pitch'])
                    or (kind == 'delete_note' and patch.get('deleted'))
                    or (kind == 'merge_next' and 'duration' in patch
                        and self.project.note_patches.get(row['partner'], {}).get('deleted'))
                    or (kind == 'split_note' and patch.get('split'))
                    or (kind == 'edit_lyric' and 'lyric' in patch)):
                resolved.add(row['id'])
        return frozenset(resolved)

    def _refresh_review_from_draft(self):
        self.stopReviewAudio()
        self._review_resolved = self._review_draft_resolutions()
        self._restore_review_focus(())

    def _pending_reviews(self, *, filtered=False):
        return [row for key, row in self._review_items.items() if key not in self._review_resolved
                and (not filtered or self._review_filter in ('all', row['group']))]

    @staticmethod
    def _review_fix_label(action, note_pitch):
        kind = action.get('type')
        if kind == 'rescue_tone_pitch':
            return tr('曲线救字')
        if kind == 'set_pitch':
            target = action.get('pitch')
            if type(target) is int and 0 <= target <= 127:
                delta = target - note_pitch if type(note_pitch) is int else action.get('delta')
                if delta == -12:
                    return tr('降八度') + ' (-12)'
                if delta == 12:
                    return tr('升八度') + ' (+12)'
                names = ('C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B')
                note_name = f'{names[target % 12]}{target // 12 - 1}'
                return tr('改为 {0}').format(note_name)
        return tr({
            'delete_note': '删除碎音',
            'merge_next': '合并为单音符',
            'split_note': '在变音处拆分',
            'insert_note': '补回音符',
        }.get(kind, '一键修正'))

    @Slot()
    def toggleReviewPanel(self):
        self.setReviewPanelOpen(not self._review_panel_open)

    @Slot(bool)
    def setReviewPanelOpen(self, opened):
        if opened == self._review_panel_open or (opened and not self.project):
            return
        self._review_panel_open = opened
        self.reviewChanged.emit()
        if opened:
            if not self._review_active:
                self.stepReviewItem(1)
        else:
            self.stopReviewAudio()
            self._review_active = ''
            self.reviewFocusChanged.emit()

    @Slot(str)
    def setReviewCategoryFilter(self, category):
        if category in ('all', 'pitch', 'split_ghost', 'lyric_gap', 'tone_clash') and category != self._review_filter:
            self._review_filter = category
            self.reviewChanged.emit()
            if not any(row['id'] == self._review_active for row in self._pending_reviews(filtered=True)):
                self._review_active = ''
                self.stepReviewItem(1)

    def _review_blocked(self, text, *, item_id=''):
        self._review_notice = text
        if item_id:
            errors = getattr(self, '_review_item_errors', None)
            if errors is None:
                errors = self._review_item_errors = {}
            errors[item_id] = text
            self.reviewChanged.emit()
        self.reviewFocusChanged.emit()
        if text and hasattr(self.parent(), 'pushToast'):
            self.parent().pushToast(text, 'warning')
        return False

    def _review_fix_block_reason(self, row):
        if not self.project:
            return '请先载入调音工程。'
        kind = row['action'].get('type')
        if kind not in _REVIEW_FIXES:
            return '核对建议缺少有效的修正数据。'
        track = self.project.tracks.get(row['trackId'], {})
        if not track:
            return '找不到对应的工程声部。'
        editor = self.project.score_editor
        if editor is None:
            return '此工程格式暂不支持改词或改音符。'
        if kind == 'insert_note':
            return ''
        note = self.project.notes.get(row['note_id'])
        if not note:
            return '找不到对应的工程音符。'
        target = editor.targets.get(row['note_id'])
        if target is None:
            return note.get('pitchReason') or note.get('timingReason') or '此音符不能修改。'
        if kind == 'rescue_tone_pitch':
            layer = self.project.pitch_layer
            return (note.get('pitchReason') or note.get('drawReason')
                    or (layer.reason(row['note_id'], note) if layer else '此音符不能修改。'))
        if kind == 'set_pitch':
            if row['note_id'] in editor.locked_ids or 'pitch' in editor.field_locks.get(row['note_id'], ()):
                return target.pitch_reason or target.timing_reason or '此音符已锁定，无法修改音高。'
            blocked = note.get('pitchReason') or ''
            if blocked and editor.policy.legacy_protection:
                blocked = ''
            return blocked
        if kind == 'merge_next':
            partner = row.get('partner') or ''
            if not partner or partner not in self.project.notes:
                return '找不到可合并的相邻音符。'
            for nid in (row['note_id'], partner):
                try:
                    editor._structural_target(nid)
                except ValueError as err:
                    return str(err)
            return ''
        if kind == 'delete_note':
            try:
                editor._structural_target(row['note_id'], deleting=True)
            except ValueError as err:
                return str(err)
            return ''
        if kind == 'split_note':
            if self.project.note_patches.get(row['note_id'], {}).get('split'):
                return '请先撤销已有的音符拆分。'
            try:
                editor._structural_target(row['note_id'])
            except ValueError as err:
                return str(err)
            return ''
        return ''

    def _review_item_row(self, row):
        note = self.project.notes.get(row['note_id'], {})
        kind = row['action'].get('type')
        track = self.project.tracks.get(row['trackId'], {})
        minutes, tenths = divmod(round(row['start'] * 10), 600)
        block_reason = self._review_fix_block_reason(row) if kind in _REVIEW_FIXES else ''
        can_fix = kind in _REVIEW_FIXES and not block_reason
        last_error = getattr(self, '_review_item_errors', {}).get(row['id'], '')
        return {
            **row,
            'note_id': note.get('id', ''),
            'reason': tr(row['reason'] or block_reason),
            'label': tr(row['label']),
            'tags': [tr(label) for label in row['tags']],
            'trackName': track.get('name') or tr('声部未匹配'),
            'timeText': f'{minutes:02d}:{tenths / 10:04.1f}',
            'lyric': note.get('lyric', row['lyric']),
            'canLocate': bool(track),
            'canFix': can_fix,
            'fixBlockReason': tr(block_reason) if block_reason else '',
            'lastError': last_error,
            'fixLabel': self._review_fix_label(row['action'], note.get('pitch', row['pitch'])),
            'hasDry': bool(self._review_sources.get(row['voice'], {}).get('dry')),
            'editLyric': kind == 'edit_lyric' and bool(note),
        }

    def _flush_pending_review_focus(self):
        if self._pending_review_focus and not self.worker.kind:
            identity, self._pending_review_focus = self._pending_review_focus, ''
            self._review_notice = ''
            self.focusReviewItem(identity)

    def _review_base(self):
        from dataclasses import replace
        from vwa.formats.svp_curve_codec import DEFAULT_REGISTRY

        project = self.project
        if reason := self._editor_block():
            raise ValueError(reason)
        if project.project.get('format') not in DEFAULT_REGISTRY.list():
            if reason := self._score_block():
                raise ValueError(reason)
            return project
        editor = project.score_editor
        if editor is None or editor.policy.legacy_protection:
            policy = replace(editor.policy, legacy_protection=False) if editor else None
            writable = ProjectNotes.load(project.snapshot.path, snapshot=project.snapshot,
                                         allow_curve_edits=True, policy=policy)
            return writable.with_edits(project.note_edits, project.pitch_strokes)
        return project

    def _review_project(self, project, edits, *, strokes=None):
        strokes = project.pitch_strokes if strokes is None else strokes
        from vwa.formats.svp_curve_codec import DEFAULT_REGISTRY
        from vwa.tuning.desktop_score import apply_native
        from vwa.tuning.edit_policy import HardBoundaryError

        fmt = project.project.get('format')
        if fmt in DEFAULT_REGISTRY.list():
            try:
                native = apply_native(project.score_editor, project.snapshot.data, edits, review=True)
            except HardBoundaryError as error:
                raise ValueError(tr('工程受保护或修正无法无损写入。')) from error
            projected = project.with_edits(edits, strokes)
            if projected is not project:
                projected.native_preview = native
            return projected
        return project.with_edits(edits, strokes)

    def _review_ready(self):
        if self._editing_blocked or not self.project:
            return self._review_blocked(tr('请等待任务完成并处理草稿后再修正。'))
        if self.project.project.get('format') in ('acep', 'acep2'):
            from vwa.formats.host_capabilities import inspect_project_capabilities
            caps = inspect_project_capabilities(self.project.snapshot.data, self.project.project['format'])
            if caps.writable_container is False:
                return self._review_blocked(tr('此 ACE 工程容器只读，无法写入修正。'))
        return True

    @Slot(str)
    def focusReviewItem(self, item_id):
        row = self._review_items.get(item_id)
        if not row or item_id in self._review_resolved:
            return self._review_blocked(tr('核对项不存在或已处理。'))
        if self.worker.kind:
            self._pending_review_focus = item_id
            return self._review_blocked(tr('任务完成后将定位到所选核对项。'))
        self._pending_review_focus = ''
        if not self.project or not row['trackId']:
            return self._review_blocked(tr('找不到对应的工程声部。'))
        if self._review_active != item_id:
            self.stopReviewAudio()
            self._review_notice = ''
        self._review_active = item_id
        if row['trackId']:
            self.focusTrack(row['trackId'])
            note = self.project.notes.get(row['note_id'])
            if note:
                self.selectNote(note['id'])
            else:
                self.selectSpan(row['start'], row['end'])
            track = note or row
            self.setViewport(track['start'] - self._span * .20, self._span)
            self.noteLocated.emit(track['pitch'], row['trackId'], note['id'] if note else '')
        self.reviewFocusChanged.emit()

    @Slot(int)
    def stepReviewItem(self, delta):
        keys = [row['id'] for row in self._pending_reviews(filtered=True)]
        if not keys:
            self.stopReviewAudio()
            self._review_active = ''
            self.reviewFocusChanged.emit()
        else:
            index = keys.index(self._review_active) if self._review_active in keys else (-1 if delta >= 0 else 0)
            self.focusReviewItem(keys[(index + (1 if delta >= 0 else -1)) % len(keys)])

    @Slot(str)
    def setReviewAudioMode(self, mode):
        if mode != self._review_audio_mode and (mode == 'dry' or mode == 'mix' and self.reviewMixAvailable):
            self.stopReviewAudio()
            self._review_audio_mode = mode
            self.reviewAudioChanged.emit()

    @Slot(str)
    def toggleReviewAudio(self, item_id):
        row = self._review_items.get(item_id)
        if not row or item_id in self._review_resolved:
            return
        previous = self._review_audio_request
        self.stopReviewAudio()
        if previous is not None and previous[0] == item_id:
            return
        path = self._review_sources.get(row['voice'], {}).get(self._review_audio_mode)
        if path is None:
            self._review_notice = tr('该声部没有可试听的音频。')
            self.reviewFocusChanged.emit()
            return
        self._review_audio_request = (item_id, path)
        if self._review_notice:
            self._review_notice = ''
            self.reviewFocusChanged.emit()
        self._start_review_audio()

    def _resolve_phrase_audio_path(self):
        if not self.project:
            return None
        phrases = getattr(self, '_phrases', None)
        voice = phrases.voice if phrases is not None else 'lead'
        path = self._review_sources.get(voice, {}).get(self._review_audio_mode)
        if self._review_audio_mode == 'dry':
            path = self._studio_reference or path
        if path and Path(path).is_file():
            return path
        if self._studio_reference and Path(self._studio_reference).is_file():
            return self._studio_reference
        return None

    @Slot(str, float, bool)
    def auditionPhrase(self, mode='both', balance=.25, loop=False):
        previous = self._review_audio_request
        self.stopReviewAudio()
        if previous and previous[0] == '__phrase__':
            return
        phrases = getattr(self, '_phrases', None)
        phrase = phrases.current if phrases is not None else None
        if not phrase:
            return self._review_blocked(tr('请先选择乐句。'))
        path = self._resolve_phrase_audio_path()
        notes = [self.project.notes[key] for key in phrase.note_ids if key in self.project.notes]
        notice = ''
        if not path and mode != 'piano':
            if not notes:
                return self._review_blocked(tr('当前乐句没有可试听的音符或原唱音频。'))
            mode = 'piano'
            notice = tr('当前工程未绑定原唱音频，已自动切换为轻钢琴试听。')
        elif mode == 'piano' and not notes:
            return self._review_blocked(tr('当前乐句没有可试听的音符。'))
        self._review_audio_request = ('__phrase__', path, dict(start=phrase.start, end=phrase.end),
                                      dict(mode=mode, notes=notes, balance=balance, loop=loop, pad_sec=0.))
        self._review_notice = notice
        self.reviewFocusChanged.emit()
        self._start_review_audio()

    def _start_review_audio(self):
        request = self._review_audio_request
        if request is None or self._review_audio_worker.kind:
            return
        identity, path = request[:2]
        if identity == '__transport__':
            return
        row, options = request[2:] if len(request) > 2 else (self._review_items[identity], {})
        preview = self._review_preview

        def finish(played, error):
            if self._review_audio_request is not request:
                self._start_review_audio()
            elif error is not None:
                self._review_audio_request = None
                self._review_notice = tr('无法试听该音频片段。')
                self.reviewFocusChanged.emit()
            elif played and preview.playing:
                if identity == '__phrase__':
                    self._transport_start = row['start']
                    self._transport_end = row['end']
                    self._transport_wall = monotonic()
                    self._transport_active = True
                    self.referenceTransportChanged.emit()
                self._review_audio_timer.start()
            else:
                self._review_audio_request = None
            if self._review_audio_request is None and self._audio_focus is not None:
                self._audio_focus.release('tuning_review')
            self.reviewAudioChanged.emit()

        def start():
            if self._review_audio_request is request:
                self._review_audio_worker.start('audition', lambda stop, _send: preview.play(
                    path, row['start'], row['end'], key=identity, cancelled=stop.is_set, **options), finish)

        if self._audio_focus is None:
            start()
        else:
            self._audio_focus.claim('tuning_review', start)

    def _poll_review_audio(self):
        if not self._review_preview.playing:
            was_transport = self._transport_active
            self._transport_active = False
            if self._audio_focus is not None:
                self._audio_focus.release('tuning_review')
            self._review_audio_timer.stop()
            self._review_audio_request = None
            self.reviewAudioChanged.emit()
            if was_transport:
                self.referenceTransportChanged.emit()
        elif self._transport_active:
            request = self._review_audio_request
            if request and request[0] == '__phrase__' and request[-1]['loop']:
                duration = self._review_preview.last_slice_info['duration']
                self._transport_wall += int((monotonic() - self._transport_wall) / duration) * duration
            self.referenceTransportChanged.emit()

    @Slot()
    def stopReviewAudio(self):
        had_request = bool(self._review_audio_request)
        was_transport = self._transport_active
        self._review_audio_request = None
        self._transport_active = False
        self._review_audio_worker.cancel()
        self._review_audio_timer.stop()
        self._review_preview.stop()
        if self._audio_focus is not None:
            self._audio_focus.cancel_request('tuning_review')
            if self._audio_focus.owns('tuning_review'):
                self._audio_focus.release('tuning_review')
        if had_request:
            self.reviewAudioChanged.emit()
        if was_transport:
            self.referenceTransportChanged.emit()

    def _reference_transport_audio(self):
        if self._studio_reference and Path(self._studio_reference).is_file():
            return Path(self._studio_reference)
        ref_sources = (self._prepared_reference or {}).get('sources') or {}
        for voice in ('lead', 'vocals', 'backing'):
            cand = ref_sources.get(voice)
            if cand and Path(cand).is_file():
                return Path(cand)
        for voice in ('lead', 'vocals', 'backing'):
            entry = self._review_sources.get(voice, {})
            for mode in (self._review_audio_mode, 'dry', 'mix'):
                cand = entry.get(mode)
                if cand and Path(cand).is_file():
                    return Path(cand)
        return None

    @Slot(float, result=bool)
    def toggleReferenceTransport(self, start_sec=-1.0):
        if self._transport_active or self._review_audio_request is not None:
            self.stopReviewAudio()
            return False
        if not self.project:
            return False
        path = self._reference_transport_audio()
        if path is None:
            self._studio_notice = tr('当前工程尚未绑定参考干声，无法试听。')
            self.changed.emit()
            return False
        if start_sec is not None and math.isfinite(start_sec) and start_sec >= 0.0:
            origin = float(start_sec)
        elif self._selected_notes:
            starts = [self.project.notes[i]['start'] for i in self._selected_notes if i in self.project.notes]
            origin = min(starts) if starts else max(0.0, self._left)
        else:
            origin = max(0.0, self._left)
        end = min(max(self.project.maximum, origin + 1.0), origin + 20.0)
        if end <= origin + 0.05:
            end = origin + 5.0
        request = ('__transport__', path)
        self._review_audio_request = request
        preview = self._review_preview

        def finish(played, error):
            if self._review_audio_request is not request:
                return
            if error is not None or not played or not preview.playing:
                self._review_audio_request = None
                self._transport_active = False
                if self._audio_focus is not None:
                    self._audio_focus.release('tuning_review')
                if error is not None:
                    self._studio_notice = tr('无法试听参考音频。')
                    self.changed.emit()
            else:
                self._transport_start = origin
                self._transport_end = end
                self._transport_wall = monotonic()
                self._transport_active = True
                self._review_audio_timer.start()
            self.reviewAudioChanged.emit()
            self.referenceTransportChanged.emit()

        def start():
            if self._review_audio_request is request:
                self._review_audio_worker.start(
                    'audition',
                    lambda stop, _send: preview.play(
                        path, origin, end, key='__transport__', pad_sec=0.0, cancelled=stop.is_set),
                    finish,
                )

        if self._audio_focus is None:
            start()
        else:
            self._audio_focus.claim('tuning_review', start)
        return True

    def _resolve_review(self, identities, current):
        before = [row['id'] for row in self._pending_reviews(filtered=True)]
        self._review_resolved = self._review_resolved.union(identities)
        errors = getattr(self, '_review_item_errors', None)
        if errors:
            for key in identities:
                errors.pop(key, None)
        self.stopReviewAudio()
        self._review_notice = ''
        self._review_active = ''
        self.reviewChanged.emit()
        index = before.index(current) + 1 if current in before else 0
        next_id = next((key for key in before[index:] + before[:index] if key not in self._review_resolved), '')
        if self._review_panel_open and next_id:
            self.focusReviewItem(next_id)
        else:
            self.reviewFocusChanged.emit()

    def _restore_review_focus(self, restored):
        self.reviewChanged.emit()
        if self._review_panel_open:
            pending = [row['id'] for row in self._pending_reviews(filtered=True)]
            restored_item = next((key for key in pending if key in restored), '')
            if restored_item:
                self.focusReviewItem(restored_item)
            elif self._review_active not in pending:
                self.stepReviewItem(1)

    def _review_error(self, identity, error, *, item_id=''):
        text = tr(str(error)) or tr('核对建议缺少有效的修正数据。')
        self._review_notice = text
        if item_id:
            errors = getattr(self, '_review_item_errors', None)
            if errors is None:
                errors = self._review_item_errors = {}
            errors[item_id] = text
        self._remember_edit_issue(identity, error)
        self.reviewChanged.emit()
        self.reviewFocusChanged.emit()
        if hasattr(self.parent(), 'pushToast'):
            self.parent().pushToast(text, 'warning')

    @staticmethod
    def _deleted_review_notes(edits, notes):
        return [row for row in edits if row.get('note_id') not in notes] + [
            {'note_id': identity, 'deleted': True} for identity in sorted(notes)]

    def _review_fix_edits(self, row, project):
        editor, edits = project.score_editor, project.note_edits
        action, identity = row['action'], row['note_id']
        kind = action['type']
        if kind == 'insert_note':
            index = project.tracks[row['trackId']]['index']
            step = next(part[2] for (track, _), part in editor.parts.items() if track == index)
            start = round(editor.clock.to_position(row['start']) / step)
            end = round(editor.clock.to_position(row['end']) / step)
            return [*edits, {'op': 'insert', 'insert_id': row['insert_id'], 'track_index': index,
                             'onset': start, 'duration': end - start, 'pitch': row['pitch'], 'lyric': row['lyric']}]
        if identity not in project.notes:
            raise ValueError('找不到对应的工程音符。')
        if kind == 'set_pitch':
            return editor.update(edits, identity, {'pitch': action['pitch']})
        if kind == 'delete_note':
            return self._deleted_review_notes(edits, {identity})
        if kind == 'merge_next':
            return plan_merge_notes(editor, identity, row['partner'], edits)
        if project.note_patches.get(identity, {}).get('split'):
            raise ValueError('请先撤销已有的音符拆分。')
        target = editor.targets[identity]
        onset = round((editor.clock.to_position(float(action['split_time'])) - target.offset) / target.step)
        return editor.update(edits, identity, {'split': {'onset': onset, 'pitch': action['second_pitch']}})

    @Slot(str, result=bool)
    def applyReviewFix(self, item_id):
        row = self._review_items.get(item_id)
        if not row or item_id in self._review_resolved or row['action'].get('type') not in _REVIEW_FIXES:
            return self._review_blocked(tr('核对建议缺少有效的修正数据。'), item_id=item_id)
        if not self._review_ready():
            return False
        self.setMode('single')
        self.focusReviewItem(item_id)
        try:
            if not row['trackId']:
                raise ValueError('找不到对应的工程声部。')
            base = self._review_base()
            if row['action']['type'] == 'rescue_tone_pitch':
                from vwa.analysis.tone_alignment import plan_tone_rescue_points

                if reason := self._review_fix_block_reason(row):
                    raise ValueError(reason)
                identity, action = row['note_id'], row['action']
                note = base.notes[identity]
                points = plan_tone_rescue_points(note['end'] - note['start'], action['tone'], action['language'],
                                                 intensity=action['intensity'], delta_pitch=action['delta_pitch'])
                samples = [[note['start'] + t, cents] for t, cents in points]
                strokes = base.pitch_layer.gesture(base.pitch_strokes, base.note_patches, identity, 'draw', samples)
                project = base.with_edits(base.note_edits, strokes)
            else:
                project = self._review_project(base, normalize_edits(self._review_fix_edits(row, base)))
            self._commit_review_score(project, [item_id], item_id)
            return True
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, StopIteration) as error:
            notice = error if isinstance(error, ValueError) else '核对建议缺少有效的修正数据。'
            self._review_error(row['note_id'], notice, item_id=item_id)
            return False

    def _commit_review_score(self, project, identities, current):
        previous = self.project
        same_geometry = previous.notes.keys() == project.notes.keys() and all(
            (note['start'], note['end']) == (project.notes[key]['start'], project.notes[key]['end'])
            for key, note in previous.notes.items())
        rows = self._regions if same_geometry else project.rebase_regions(previous, self._regions)
        self._record_edit()
        self._selected_notes = tuple(identity for identity in self._selected_notes if identity in project.notes)
        self._replace_edits(project, rows, '已修正核对项，可撤销。')
        self._resolve_review(identities, current)

    @Slot(str, str, result=bool)
    def applyReviewLyric(self, item_id, text):
        row = self._review_items.get(item_id)
        if not row or item_id in self._review_resolved or row['category'] != 'lyric_suspect' or not text.strip():
            return self._review_blocked(tr('核对建议缺少有效的修正数据。'))
        if not self._review_ready():
            return False
        self.setMode('single')
        self.focusReviewItem(item_id)
        try:
            base = self._review_base()
            edits = base.score_editor.update(base.note_edits, row['note_id'], {'lyric': text})
            self._commit_review_score(self._review_project(base, edits), [item_id], item_id)
            return True
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError) as error:
            self._review_error(row['note_id'], error if isinstance(error, ValueError) else '找不到对应的工程音符。',
                               item_id=item_id)
            return False

    @Slot(str, result=bool)
    def dismissReviewItem(self, item_id):
        if item_id not in self._review_items or item_id in self._review_resolved:
            return self._review_blocked(tr('核对项不存在或已处理。'))
        if self._pending_review_focus == item_id:
            self._pending_review_focus = ''
        self._record_edit()
        self._resolve_review([item_id], item_id)
        self.editStatusChanged.emit()
        return True

    def _auto_review_ghosts(self):
        return [row for row in self._pending_reviews() if row['tier'] == 'high' and row['category'] == 'ghost_note'
                and row['action'].get('high_confidence') is True and row['note_id'] in self.project.notes]

    @Slot(result=bool)
    def cleanAllHighConfidenceGhosts(self):
        if not self._review_ready():
            return False
        ghosts = self._auto_review_ghosts()
        if not ghosts:
            return self._review_blocked(tr('没有可自动清理的碎音。'))
        self.setMode('single')
        self.focusTrack(ghosts[0]['trackId'])
        notes = {row['note_id'] for row in ghosts}
        try:
            edits = normalize_edits(self._deleted_review_notes(self.project.note_edits, notes))
            project = self._review_project(self._review_base(), edits)
            self._commit_review_score(project, [row['id'] for row in ghosts], self._review_active)
            return True
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, StopIteration) as error:
            self._review_error('', error)
            return False
