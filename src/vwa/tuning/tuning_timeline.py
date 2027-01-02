"""Revision-bound note navigation and per-track style drafts for desktop and tools."""

from bisect import bisect_left, bisect_right
from copy import copy, deepcopy
import hashlib
from itertools import groupby
import json
import math
import re
import sys
from pathlib import Path
import unicodedata
from uuid import uuid4
from typing import Any, Callable

from vwa.app.common import atomic_json, file_hash, native_path
from vwa.app.i18n import tr
from vwa.formats.project_convert_compat import strip_extended_prefix
from vwa.tuning import tuning_engine as engine, tuning_workflow as workflow

from vwa.preparation.preparation_languages import normalize_english_punctuation
from vwa.formats.project_io import context_for_snapshot, copy_project_data, note_components
from vwa.state.project_state import (
    PROJECT_FILE, existing_song_directory, read_project, resolve_paths, song_directory, update_project,
)
from vwa.tuning.style_presets import region_settings, time_range_settings
from vwa.formats.svp_adapter import GROUPS_PARTLY_PROTECTED
from vwa.tuning.tuning_engine import DEFAULTS, digest
from vwa.tuning.tuning_execution import EDITOR_OPTION_KEYS, editor_options, validate_plan
from vwa.tuning.tuning_pitch_layer import PitchLayer, _normalize_strokes
from vwa.tuning.edit_policy import EditPolicy
from vwa.tuning.tuning_score_edits import PHONEMES, ScoreEdits, _special_lyric
from vwa.tuning.tuning_sources import all_standard_vpr, reference_controls, source_reason, validate_source
from vwa.tuning.tuning_workflow import inspect_project, read_source


_REGION_FIELDS = frozenset(('id', 'track_id', 'start_note_id', 'end_note_id', 'recipe'))
_DRAFT_FIELDS = frozenset(('schema_version', 'input_sha256', 'regions', 'options', 'preset', 'confirmed', '_sync', 'studio'))
LYRIC_BATCH_LIMIT = 4096
_SMALL_KANA = frozenset('ぁぃぅぇぉゃゅょゎァィゥェォャュョヮー')


def _is_han(char):
    return (char == '〇' or '\u3400' <= char <= '\u9fff' or '\uf900' <= char <= '\ufaff'
            or '\U00020000' <= char <= '\U000323af')


def _split_text_lyrics(text):
    """Split Han characters, Latin words and literal kana for manual pasting."""
    words, run, kana = [], [], False
    text = unicodedata.normalize('NFC', text)
    for index, char in enumerate(text):
        is_kana = '\u3041' <= char <= '\u30fa' or char == 'ー'
        is_ideograph = _is_han(char)
        joiner = (normalize_english_punctuation(char) in ("'", '-') and 0 < index < len(text) - 1
                  and all(letter.isascii() and letter.isalpha() for letter in (text[index - 1], text[index + 1])))
        separator = char.isspace() or (unicodedata.category(char).startswith('P') and not joiner)
        if run and (separator or is_ideograph or (is_kana and not (kana and char in _SMALL_KANA)) or
                    (kana and not is_kana)):
            words.append(''.join(run))
            run.clear()
            kana = False
        if is_ideograph:
            words.append(char)
        elif not separator:
            run.append(char)
            kana = is_kana
    if run:
        words.append(''.join(run))
    return words


def _contains_kana(text):
    return any('ぁ' <= char <= 'ヿ' or 'ｦ' <= char <= 'ﾟ' for char in text)


def _split_zh_pinyin(text):
    """Convert Han runs into toneless lowercase pinyin (ü -> v) while preserving non-Han tokens."""
    from vwa.app.common import ROOT, bundled_export_module

    try:
        pypinyin = bundled_export_module(ROOT, 'pypinyin')
    except (FileNotFoundError, ImportError, OSError):
        raise ValueError('中文拼音转换模块不可用，请在“模型与组件”检查工程转换运行库。') from None

    result = []
    for is_han, chars in groupby(text, _is_han):
        run = ''.join(chars)
        if not is_han:
            result.extend(_split_text_lyrics(run))
            continue
        rows = pypinyin.pinyin(run, style=pypinyin.Style.NORMAL, heteronym=False, errors='default')
        for char, row in zip(run, rows):
            syllable = (row[0] if row else char).strip().lower()
            syllable = syllable.replace('ü', 'v').replace('u:', 'v')
            result.append(syllable or char)
    return result


def split_batch_lyrics(text, mode='auto', *, language='', split_by_char=True):
    """Pair Japanese moras, Han characters, pinyin, or space-separated tokens with score notes."""
    if len(text) > 65536:
        raise ValueError('歌词太长，请分段粘贴。')
    if mode not in ('auto', 'space', 'zh', 'zh-pinyin', 'en-words', 'ja-kana', 'ja-romaji'):
        raise ValueError('请选择歌词切分方式。')
    text = unicodedata.normalize('NFC', text)
    if mode == 'zh-pinyin':
        return _split_zh_pinyin(text)
    if mode == 'space' or (not split_by_char and mode not in ('ja-kana', 'ja-romaji')):
        return [token for token in text.split() if token]
    japanese = mode in ('ja-kana', 'ja-romaji') or mode == 'auto' and language == 'ja'
    if not japanese and (mode != 'auto' or not _contains_kana(text)):
        return _split_text_lyrics(text)

    # Import only when lyrics need Japanese readings. The vendored package is
    # outside src/ and loading it must not change the GUI process environment.
    from vwa.app.vwa_paths import app_resource, resolve_component_path
    from vwa.preparation.preparation_languages import KASHI_G2P_MODEL
    backend = str(app_resource('dependencies/vocal2midi2'))
    if backend not in sys.path:
        sys.path.insert(0, backend)
    try:
        from inference.LyricFA.tools.JaG2p import JaG2p
        model = resolve_component_path('dependencies/vocal2midi2/' + KASHI_G2P_MODEL)
        converter = JaG2p(model_dir=str(model))
    except ImportError:
        raise ValueError('日语读音模型不可用，请在“模型与组件”检查本机文件。') from None

    result = []
    for is_japanese, chars in groupby(text, lambda char: _is_han(char) or _contains_kana(char) or char in '々〆'):
        run = ''.join(chars)
        if not is_japanese or not (japanese or _contains_kana(run)):
            result.extend(_split_text_lyrics(run))
            continue
        kana, romaji = converter.analyze_lyric_text(unicodedata.normalize('NFKC', run))
        if not kana or len(kana) != len(romaji) or any(_is_han(char) for mora in kana for char in mora):
            raise ValueError('有日语歌词无法确定读音，可以改用假名后再核对配对。')
        result.extend(romaji if mode == 'ja-romaji' else kana)
    return result


def batch_lyric_row(project, note, proposed, *, allow_sustain_override=False):
    """Prepare a UI row. A slur, breath or special native marker retains its text unless overridden."""
    old = note['lyric']
    is_sustain = str(old or '').strip() in ('-', '+', '+~', '+*')
    preserved = _special_lyric(old) and not (allow_sustain_override and is_sustain)
    row = {**note, 'before': old, 'after': proposed, 'reason': '', 'readings': [],
           'preserved': preserved, 'changed': False}
    if row['preserved']:
        marker = project.score_editor.rows[note['id']].get('lyric_raw') or old
        return {**row, 'before': marker, 'after': marker, 'reason': '延音、换气或原生标记已保留。'}
    text = proposed.strip()
    if note['lyricReason']:
        return {**row, 'reason': note['lyricReason'], 'blocked': text != old}
    if not text:
        return {**row, 'reason': '请填写歌词或保留原词。', 'blocked': True}
    target = project.score_editor.targets.get(note['id'])
    if len(text) == 1 and _is_han(text) and (not target or target.language in (None, 4)):
        from vwa.formats.vpr_adapter import chinese_score_readings
        try:
            row['readings'] = list(chinese_score_readings(text))
        except (ImportError, OSError, RuntimeError, ValueError):
            # Optional reading hints must not change the native edit policy.
            pass
    if text == old:
        return row
    try:
        project.score_editor.validate_lyric(note['id'], text)
    except ValueError as error:
        return {**row, 'reason': str(error), 'blocked': True}
    return {**row, 'changed': True}


def _notes_and_overlaps(notes):
    farthest = None
    for note in notes:
        yield note, farthest if farthest is not None and note['start'] < farthest['end'] - 1e-7 else None
        if farthest is None or note['end'] > farthest['end']:
            farthest = note


def _identity(value, prefix):
    return (isinstance(value, str) and value.startswith(prefix) and len(value) == len(prefix) + 24
            and all(c in '0123456789abcdef' for c in value[len(prefix):]))


def _lyric_key(text):
    return ''.join(c for c in normalize_english_punctuation(text).casefold() if not c.isspace())


def _fragment_identity(parent_id, start, end, used):
    """Derive a stable editor ID for the surviving part of one region."""
    nonce = 0
    while True:
        material = f'vwa.style-region-fragment/v1|{parent_id}|{start:.17g}|{end:.17g}|{nonce}'
        identity = hashlib.sha256(material.encode('utf-8')).hexdigest()[:32]
        if identity not in used:
            used.add(identity)
            return identity
        nonce += 1


class ProjectNotes:
    """Index the same project-coordinate IDs and tempo conversion as the Agent."""

    def __init__(self, project, context, *, score_editor=None, note_edits=(), pitch_layer=None):
        self.project = deepcopy(project)
        self.score_editor = score_editor
        self.note_edits = tuple(note_edits)
        self.note_patches = {row['note_id']: row for row in note_edits if 'note_id' in row}
        self.pitch_layer = pitch_layer
        self.native = pitch_layer.native if pitch_layer else None
        self.pitch_strokes = ()
        self._stroke_sizes = {}
        self.sha256 = project['sha256']
        if context['source_sha256'] != self.sha256:
            raise ValueError('工程在读取轨道期间已改变，请重新载入。')
        self.tracks = {
            row['track_id']: {'id': row['track_id'], 'index': row['track_index'],
                              'name': row['name'] or f"演唱轨 {row['track_index'] + 1}",
                              'noteCount': row['note_count_parsed'], 'editable': row['eligible_for_style'],
                              'styleOnly': row.get('style_only', False),
                              'reason': row.get('read_only_reason', '')}
            for row in context['tracks'] if row['vocal']
        }
        self.editable = tuple(key for key, row in self.tracks.items() if row['editable'])
        if not self.tracks:
            raise ValueError('工程中没有可显示的演唱轨。')
        by_track = {key: [] for key in self.tracks}
        for row in context['notes']:
            if row['track_id'] in by_track:
                by_track[row['track_id']].append(row)
        self.minimum, self.maximum = 0., 0.
        self.notes, self._windows, self._lyrics, self._components, self._component_ends = {}, {}, {}, {}, {}
        for key, values in by_track.items():
            self._index_track(key, values)
            if self.tracks[key]['editable'] and any(n.get('readOnlyReason') for n in self._windows[key][0]):
                self.tracks[key]['reason'] = GROUPS_PARTLY_PROTECTED
        self._update_bounds()

    def _index_track(self, key, values, *, reused=None):
        values.sort(key=lambda row: (row['start_seconds'], row['end_seconds'], row['note_index']))
        reused = reused or {}
        notes = tuple(reused.get(row['note_id']) or self._note_view(key, row) for row in values)
        self.notes.update((row['id'], row) for row in notes)
        ends, farthest = [], -math.inf
        for row in notes:
            farthest = max(farthest, row['end'])
            ends.append(farthest)
        self._windows[key] = (notes, ends)
        components = note_components([row for row in values if not row.get('read_only_reason')])
        self._components[key] = components
        self._component_ends[key] = [row['end'] for row in components]
        text, owners = [], []
        for i, row in enumerate(notes):
            token = _lyric_key(row['lyric'])
            text.append(token)
            owners.extend((i,) * len(token))
        self._lyrics[key] = (''.join(text), owners)

    def _note_view(self, key, row):
        note = {'id': row['note_id'], 'trackId': key, 'trackName': self.tracks[key]['name'],
                'lyric': (row['lyric'] or '')[:300], 'pitch': row['pitch'],
                'start': row['start_seconds'], 'end': row['end_seconds']}
        if self.score_editor:
            note.update(self.score_editor.capabilities(note['id']))
        if self.pitch_layer:
            note['drawReason'] = self.pitch_layer.reason(note['id'], {**note, 'lyric': row['lyric'] or ''})
        if row.get('read_only_reason'):
            note['readOnlyReason'] = row['read_only_reason']
        return note

    def _update_bounds(self):
        self.minimum, self.maximum = 0., 0.
        for notes, ends in self._windows.values():
            if notes:
                self.minimum = min(self.minimum, notes[0]['start'])
                self.maximum = max(self.maximum, ends[-1])

    def _project_note_edits(self, result, rows):
        context = self.score_editor.projected(list(rows))
        patches = {row['note_id']: row for row in rows if 'note_id' in row}
        changed = {identity for identity in self.note_patches.keys() | patches.keys()
                   if self.note_patches.get(identity) != patches.get(identity)}
        before_inserts = {row['insert_id']: row for row in self.note_edits if row.get('op') == 'insert'}
        after_inserts = {row['insert_id']: row for row in rows if row.get('op') == 'insert'}
        insert_tracks = {row['track_index'] for identity in before_inserts.keys() | after_inserts.keys()
                         if before_inserts.get(identity) != after_inserts.get(identity)
                         for row in (before_inserts.get(identity), after_inserts.get(identity)) if row}
        by_track = {self.score_editor.rows[identity]['track_id']: [] for identity in changed}
        by_track.update({key: [] for key, row in self.tracks.items() if row['index'] in insert_tracks})
        for row in context['notes']:
            if row['track_id'] in by_track:
                by_track[row['track_id']].append(row)
        result.note_edits, result.note_patches = rows, patches
        result.notes = self.notes.copy()
        result.tracks = self.tracks.copy()
        result._windows, result._lyrics = self._windows.copy(), self._lyrics.copy()
        result._components, result._component_ends = self._components.copy(), self._component_ends.copy()
        for key, values in by_track.items():
            structural = bool(self.tracks[key]['index'] in insert_tracks or any(
                self.score_editor.rows[identity]['track_id'] == key
                and ({'deleted', 'split'} & (self.note_patches.get(identity, {}).keys()
                                             | patches.get(identity, {}).keys())) for identity in changed))
            reused = {note['id']: note for note in self._windows[key][0] if note['id'] not in changed}
            if structural:
                reused = {}
                for note in self._windows[key][0]:
                    result.notes.pop(note['id'], None)
                result.tracks[key] = {**self.tracks[key], 'noteCount': len(values)}
            result._index_track(key, values, reused=reused)
        result._update_bounds()

    @classmethod
    def load(cls, path, *, expected_sha256=None, review_job='', review_source=None, stop_check=None,
             allow_curve_edits=True, snapshot=None, policy: EditPolicy | None = None):
        path = Path(path).expanduser().resolve()
        snapshot = snapshot or read_source(path, stop_check=stop_check)
        if expected_sha256 and snapshot.sha256 != expected_sha256:
            raise ValueError('已核验的工程在交接时发生变化。')
        geometry = snapshot.score.geometry
        project = inspect_project(path, snapshot=snapshot, geometry=geometry)
        context = context_for_snapshot(snapshot, geometry)
        editor = ScoreEdits(snapshot.data, snapshot.format, geometry, context,
                            allow_curve_edits=allow_curve_edits, policy=policy)
        pitch_layer = PitchLayer(snapshot.data, editor, geometry[1])
        if review_job and path.suffix.lower() in workflow.TUNING_SUFFIXES:
            indices = sorted(editor.editable_tracks)
            handoff = workflow.prepared_reference_handoff(review_job, review_source or path, indices)
            sources = handoff.get('sources', {})
            reference_tracks = set(sources) & (handoff.get('applied', {}).keys() | handoff.get('measured_pitch', {}).keys())
            if (handoff.get('base') and handoff.get('source_sha256') == snapshot.sha256 and reference_tracks):
                options = {'expression_mode': 'reference', 'track_indices': sorted(reference_tracks)}
                try:
                    if snapshot.format == 'vsqx':
                        score = snapshot
                        score_geometry = workflow.reference_score_geometry(snapshot, options, handoff)
                    else:
                        score = workflow.reference_snapshot(snapshot, options, handoff, for_score_edits=True)
                        score_geometry = score.score.geometry if score is not snapshot else None
                except (OSError, ValueError, KeyError, TypeError):
                    # Keep native protection when the prepared projection cannot be verified.
                    score_geometry = None
                if score_geometry is not None:
                    if score is not snapshot:
                        context = workflow.score_edit_context(score, score_geometry, snapshot)
                    editor = ScoreEdits(score.data, score.format, score_geometry, context,
                                        allow_curve_edits=allow_curve_edits, policy=policy)
                    project['review_reference_tracks'] = sorted(reference_tracks)
        result = cls(project, context, score_editor=editor, pitch_layer=pitch_layer)
        result.snapshot = snapshot
        return result

    def with_note_edits(self, rows):
        return self.with_edits(rows, self.pitch_strokes)

    def with_edits(self, rows, strokes):
        rows, strokes = tuple(rows), tuple(strokes)
        if (rows, strokes) == (self.note_edits, self.pitch_strokes):
            return self
        if self.score_editor is None:
            raise ValueError('当前工程没有可编辑的原生音符。')
        result = copy(self)
        if rows != self.note_edits:
            if any('native' in row for row in rows):
                from .desktop_score import apply_native
                result.native_preview = apply_native(self.score_editor, self.snapshot.data, rows)
            else:
                result.native_preview = self.snapshot.data
            if self.score_editor.allow_curve_edits and self.pitch_layer is not None:
                result.pitch_layer = copy(self.pitch_layer)
                base_notes = getattr(self.pitch_layer, '_base_notes', None)
                if base_notes is None:
                    base_notes = {k: v for k, v in self.pitch_layer.notes.items() if not k.startswith('ins_')}
                    self.pitch_layer._base_notes = base_notes
                result.pitch_layer.notes = base_notes.copy()
                result.pitch_layer._base_notes = base_notes
                result.pitch_layer.bind_inserts(self.score_editor, rows)
            self._project_note_edits(result, rows)
        if strokes == self.pitch_strokes:
            sizes = self._stroke_sizes
            strokes = self.pitch_strokes
        else:
            strokes, sizes = _normalize_strokes(list(strokes), self._stroke_sizes)
        if strokes:
            result.pitch_layer.validate(strokes, result.note_patches, self._stroke_sizes, self.note_patches)
        result.pitch_strokes = tuple(strokes)
        result._stroke_sizes = sizes
        return result

    @property
    def has_score_changes(self):
        return bool(self.note_edits or self.pitch_strokes)

    def edit_track_indices(self):
        return ({row['track_index'] if row.get('op') == 'insert' else self.score_editor.targets[row['note_id']].track
                 for row in self.note_edits}
                | {self.pitch_layer.notes[row['note_id']].track for row in self.pitch_strokes})

    def adjacent_note(self, track, identity, seconds, direction, *, editable_lyric=False):
        notes, _ = self._windows.get(track, ((), ()))
        step = 1 if direction > 0 else -1
        index = next((i for i, note in enumerate(notes) if note['id'] == identity), None)
        if index is None:
            if step > 0:
                indices = range(bisect_left(notes, seconds, key=lambda note: note['start']), len(notes))
            else:
                indices = range(bisect_right(notes, seconds, key=lambda note: note['start']) - 1, -1, -1)
        else:
            indices = range(index + step, len(notes) if step > 0 else -1, step)
        return next((notes[i] for i in indices if not editable_lyric or not notes[i].get('lyricReason')), None)

    def next_note(self, identity, direction=1):
        row = self.notes.get(identity)
        return (self.adjacent_note(row['trackId'], identity, row['start'], direction, editable_lyric=True)
                if row else None)

    def note_range(self, track, first, last):
        notes, _ = self._windows.get(track, ((), ()))
        indices = [i for i, row in enumerate(notes) if row['id'] in (first, last)]
        if not indices:
            return []
        return [row['id'] for row in notes[indices[0]:indices[-1] + 1]]

    def _batch_scope_notes(self, track, start, end, *, selected=()):
        track_notes = self._windows.get(track, ((), ()))[0]
        if selected:
            identities = set(selected)
            if len(identities) == 1:
                first_idx = next((i for i, row in enumerate(track_notes) if row['id'] in identities), None)
                notes = list(track_notes[first_idx:first_idx + LYRIC_BATCH_LIMIT + 1]) if first_idx is not None else []
            else:
                notes = [row for row in track_notes if row['id'] in identities]
        elif end > start:
            notes = self.visible((track,), start, end, limit=LYRIC_BATCH_LIMIT + 1)
        else:
            notes = list(track_notes[:LYRIC_BATCH_LIMIT + 1])
        if not notes:
            raise ValueError('当前轨道没有可填词的音符。')
        if len(notes) > LYRIC_BATCH_LIMIT:
            raise ValueError('目标音符过多，请框选部分区域后填词。')
        return notes, track_notes

    def lyric_batch(self, track, start, end, text, *, selected=(), mode='auto', language='',
                    repeat=False, split_by_char=True, overflow='truncate', tail='keep'):
        if overflow not in ('truncate', 'extend'):
            raise ValueError('超出歌词处理方式无效。')
        if tail not in ('keep', 'blank'):
            raise ValueError('剩余音符处理方式无效。')
        notes, track_notes = self._batch_scope_notes(track, start, end, selected=selected)
        japanese = track in self.score_editor.japanese_tracks or any(
            _contains_kana(row['lyric']) for row in track_notes)
        words = split_batch_lyrics(
            text, mode, language='ja' if japanese else language, split_by_char=split_by_char)
        rows, index = [], 0
        overlapping = {row['id'] for note, other in _notes_and_overlaps(notes)
                       if other is not None for row in (note, other)}
        last_replaced_row_idx = -1
        for note in notes:
            special = _special_lyric(note['lyric'])
            if special or not words:
                proposed = note['lyric']
                status_label = '延音保留' if special else '未改'
                ref_word = ''
            elif index < len(words):
                proposed = words[index]
                status_label = '未改' if str(note['lyric'] or '') == str(proposed) else '替换'
                ref_word = proposed
                last_replaced_row_idx = len(rows)
            elif repeat:
                proposed = words[index % len(words)]
                status_label = '未改' if str(note['lyric'] or '') == str(proposed) else '替换'
                ref_word = proposed
                last_replaced_row_idx = len(rows)
            elif tail == 'blank':
                proposed = '-'
                status_label = '清空'
                ref_word = ''
            else:
                proposed = note['lyric']
                status_label = '保留'
                ref_word = ''
            row = {**batch_lyric_row(self, note, proposed), 'overlap': note['id'] in overlapping,
                   'statusLabel': status_label, 'reference': ref_word}
            rows.append(row)
            if not special:
                index += 1
        extra = [] if (repeat or not words) else list(words[index:])
        if overflow == 'extend' and extra and last_replaced_row_idx >= 0:
            consumed = 0
            for idx in range(last_replaced_row_idx + 1, len(rows)):
                if consumed >= len(extra):
                    break
                if rows[idx]['preserved'] and str(notes[idx]['lyric'] or '').strip() in ('-', '+', '+~', '+*'):
                    note = notes[idx]
                    word = extra[consumed]
                    updated = batch_lyric_row(self, note, word, allow_sustain_override=True)
                    updated['overlap'] = rows[idx]['overlap']
                    updated['statusLabel'] = '扩展到延音位'
                    updated['reference'] = word
                    rows[idx] = updated
                    consumed += 1
            extra = extra[consumed:]
        return rows, extra

    def lyric_compare(self, track, start, end, text, *, selected=(), mode='auto', language=''):
        """Compare track notes against reference lyrics via banded DP without blind shifting."""
        from vwa.tuning.lyric_alignment_diff import compare_score_lyrics
        notes, _ = self._batch_scope_notes(track, start, end, selected=selected)
        compare_mode = 'pinyin' if mode == 'zh-pinyin' else 'auto'
        write_mode = 'pinyin' if mode == 'zh-pinyin' else 'reference'
        result = compare_score_lyrics(notes, text, compare_mode=compare_mode, write_mode=write_mode)
        overlapping = {row['id'] for note, other in _notes_and_overlaps(notes)
                       if other is not None for row in (note, other)}
        enriched = []
        for row in result['rows']:
            note_id = row.get('id')
            if row['status'] == 'wrong' and note_id and note_id in self.notes:
                checked = batch_lyric_row(self, self.notes[note_id], row['after'])
                enriched.append({
                    **row,
                    'blocked': bool(checked.get('blocked', False)),
                    'readings': checked.get('readings', []),
                    'reason': checked.get('reason') or row['reason'],
                    'overlap': note_id in overlapping,
                })
            else:
                enriched.append({**row, 'overlap': bool(note_id and note_id in overlapping)})
        return enriched, result['stats']

    def editing_issues(self, track, limit=120):
        """Locate actual collisions and authored phoneme guards without modifying notes."""
        rows = self._windows.get(track, ((), ()))[0]
        issues = []
        for note, other in _notes_and_overlaps(rows):
            if other is not None:
                issues.append({**note, 'reason': '同轨音符重叠', 'otherLyric': other['lyric']})
            if note.get('lyricReason') == PHONEMES and not _special_lyric(note['lyric']):
                issues.append({**note, 'reason': PHONEMES})
            if len(issues) > limit:
                break
        return issues[:limit], len(issues) > limit

    def visible(self, tracks, start, end, *, limit=4000):
        result = []
        for key in tracks:
            if key not in self._windows:
                continue
            notes, prefix_ends = self._windows[key]
            for index in range(bisect_right(prefix_ends, start), len(notes)):
                row = notes[index]
                if row['start'] >= end:
                    break
                if row['end'] > start:
                    result.append(row)
                    if limit is not None and len(result) >= limit:
                        return result
        return result

    def uses_group_styles(self, indices):
        return any(row['styleOnly'] and row['index'] in indices for row in self.tracks.values())

    def source_reason(self, mode, indices):
        return source_reason(self.project.get('format', 'svp'), mode, grouped=self.uses_group_styles(indices))

    def reference_controls(self, indices):
        format = self.project.get('format', 'svp')
        return reference_controls(format, grouped=self.uses_group_styles(indices),
                                  vpr_standard=format == 'vpr' and all_standard_vpr(self.native.tracks, indices))

    def validate_source(self, options, indices):
        format = self.project.get('format', 'svp')
        validate_source(format, options, grouped=self.uses_group_styles(indices),
                        vpr_standard=format == 'vpr' and all_standard_vpr(self.native.tracks, indices))

    def matches(self, query, *, limit=160):
        needle = _lyric_key(query[:256])
        if not needle:
            return []
        result = []
        for key, (text, owners) in self._lyrics.items():
            notes, _ = self._windows[key]
            last, used = -1, set()
            for _ in range(limit):
                last = text.find(needle, last + 1)
                if last < 0:
                    break
                first_note, last_note = notes[owners[last]], notes[owners[last + len(needle) - 1]]
                span = (first_note['id'], last_note['id'])
                if span not in used:
                    used.add(span)
                    lyric = ''.join(row['lyric'] for row in notes[owners[last]:owners[last + len(needle) - 1] + 1])
                    result.append({**first_note, 'endId': last_note['id'], 'lyric': lyric,
                                   'end': max(first_note['end'], last_note['end'])})
        return sorted(result, key=lambda row: (row['start'], row['trackId']))[:limit]

    def region(self, track, start, end, brush, *, identity=None):
        if track not in self.editable:
            raise ValueError('请选择可编辑的演唱轨。')
        components = self._components[track]
        touched = []
        for i in range(bisect_right(self._component_ends[track], start), len(components)):
            row = components[i]
            if row['start'] >= end:
                break
            touched.append(row)
        if not touched:
            return None
        first, last = touched[0], touched[-1]
        start, end = first['start'], last['end']
        time_range_settings((start, end))
        end_id = max(last['note_ids'], key=lambda key: (self.notes[key]['end'], self.notes[key]['start'], key))
        recipe = region_settings([{**brush, 'start': start, 'end': end,
                                   'track_index': self.tracks[track]['index']}])[0]
        return {'id': identity or uuid4().hex, 'track_id': track,
                'start_note_id': first['note_ids'][0], 'end_note_id': end_id, 'recipe': recipe}

    def _region_fragment(self, row, start, end, used):
        """Resolve a surviving interval back to complete lyric-note anchors."""
        brush = {key: deepcopy(value) for key, value in row['recipe'].items()
                 if key not in ('start', 'end', 'track_index')}
        identity = _fragment_identity(row['id'], start, end, used)
        fragment = self.region(row['track_id'], start, end, brush, identity=identity)
        if (fragment is None
                or fragment['recipe']['start'] < start - 1e-9
                or fragment['recipe']['end'] > end + 1e-9):
            raise ValueError('重叠覆盖后留下的旧片段无法对齐到完整歌词音符。')
        return fragment

    def overlay_regions(self, values, additions):
        """Apply later, already snapped regions over earlier same-track regions.

        The returned rows are the exact non-overlapping rows used by drafts and
        exports. A later region wins as one complete recipe after note
        snapping; surviving left and right intervals keep the earlier recipe.
        """
        if not isinstance(values, (list, tuple)) or not isinstance(additions, (list, tuple)):
            raise ValueError('风格时间片段必须为列表。')
        current = deepcopy(list(values))
        incoming = deepcopy(list(additions))
        self.verify_regions(current)
        for addition in incoming:
            self.verify_regions([addition])
        current_ids = {row['id'] for row in current}
        incoming_ids = [row['id'] for row in incoming]
        if len(incoming_ids) != len(set(incoming_ids)) or current_ids.intersection(incoming_ids):
            raise ValueError('风格时间片段 ID 必须唯一。')
        used = current_ids | set(incoming_ids)

        for addition in incoming:
            recipe = addition['recipe']
            updated = []
            for row in current:
                old = row['recipe']
                if (row['track_id'] != addition['track_id']
                        or old['end'] <= recipe['start'] or recipe['end'] <= old['start']):
                    updated.append(row)
                    continue
                if old['start'] < recipe['start']:
                    updated.append(self._region_fragment(row, old['start'], recipe['start'], used))
                if recipe['end'] < old['end']:
                    updated.append(self._region_fragment(row, recipe['end'], old['end'], used))
            updated.append(addition)
            if len(updated) > 128:
                raise ValueError('风格时间片段过多。')
            current = updated

        self.verify_regions(current)
        return sorted(current, key=lambda row: (row['recipe']['track_index'], row['recipe']['start'],
                                                row['recipe']['end'], row['id']))

    def verify_regions(self, values):
        if not isinstance(values, (list, tuple)):
            raise ValueError('风格时间片段必须为列表。')
        if len(values) > 128:
            raise ValueError('风格时间片段过多。')
        identities = [row.get('id') for row in values if isinstance(row, dict)]
        if len(identities) != len(values) or len(identities) != len(set(identities)):
            raise ValueError('风格时间片段 ID 必须唯一。')
        for row in values:
            recipe = row['recipe']
            track = row['track_id']
            brush = {k: v for k, v in recipe.items() if k not in ('start', 'end', 'track_index')}
            resolved = self.region(track, recipe['start'], recipe['end'], brush, identity=row['id'])
            if row != resolved:
                raise ValueError('片段边界或轨道身份与当前工程不符，请重新选择歌词音符。')
        return region_settings([row['recipe'] for row in values])

    def rebase_regions(self, previous, rows):
        """Recompute affected style region spans smoothly after note moves, resizes, splits, or deletes."""
        rebased = []
        for row in rows:
            track, recipe = row['track_id'], row['recipe']
            members = {note['id'] for note in previous.visible([track], recipe['start'], recipe['end'], limit=None)
                       if not note.get('readOnlyReason')}
            members.intersection_update(self.notes)
            members.update(n['id'] for n in self.visible([track], recipe['start'], recipe['end'], limit=None)
                           if n['id'] not in previous.notes and not n.get('readOnlyReason'))
            if not members:
                continue
            start = min(self.notes[key]['start'] for key in members)
            end = max(self.notes[key]['end'] for key in members)
            brush = {key: value for key, value in recipe.items() if key not in ('start', 'end', 'track_index')}
            moved = self.region(track, start, end, brush, identity=row['id'])
            if moved is None:
                continue
            rebased.append(moved)
        if not rebased:
            return []
        try:
            self.verify_regions(rebased)
            return rebased
        except ValueError:
            # Resolve any overlaps created when a note moved across another region's span.
            resolved = []
            for item in rebased:
                resolved = self.overlay_regions(resolved, [item])
            return resolved

    def expand_legacy(self, data, fallback):
        indices = data.get('track_indices', [])
        if indices:
            by_index = {row['index']: key for key, row in self.tracks.items()}
            if any(by_index.get(index) not in self.editable for index in indices):
                raise ValueError('旧草稿包含无法编辑的演唱轨，请在“校对与快速调教”检查旧草稿。')
            targets = [by_index[index] for index in indices]
        else:
            targets = list(fallback)
        if not targets:
            raise ValueError('旧草稿没有固定轨道，请先勾选迁移目标。')
        result = []
        for recipe in data['style_regions']:
            brush = {k: v for k, v in recipe.items() if k not in ('start', 'end')}
            found = [self.region(track, recipe['start'], recipe['end'], brush) for track in targets]
            if not any(found):
                raise ValueError('旧草稿有片段没有命中任何演唱音符，无法转换。')
            result.extend(row for row in found if row is not None)
        self.verify_regions(result)
        return result


def draft_options(value):
    """Validate persistent editor options even while local inputs are pending."""
    if not isinstance(value, dict) or set(value) - set(DEFAULTS) - EDITOR_OPTION_KEYS:
        raise ValueError('逐轨草稿含有未知调音选项。')
    temporary = {}
    if value.get('expression_mode') == 'calibrated' and not value.get('reference_calibration'):
        temporary['reference_calibration'] = 'pending'
    if value.get('expression_mode') == 'retained' and not (value.get('retained_project') or value.get('retained_sources')):
        temporary['retained_project'] = 'pending'
    options = editor_options({**value, **temporary})
    options.update(dict.fromkeys(temporary))
    return options


def normalize_timeline_draft(input_sha256, data):
    if (not isinstance(data, dict) or set(data) - _DRAFT_FIELDS or data.get('schema_version') != 2
            or data.get('input_sha256') != input_sha256):
        raise ValueError('逐轨草稿与当前工程身份不一致。')
    if type(data.get('confirmed', False)) is not bool:
        raise ValueError('候选基线确认无效。')
    rows = data.get('regions', [])
    if not isinstance(rows, list) or len(rows) > 128:
        raise ValueError('逐轨草稿最多允许 128 个片段。')
    ids = set()
    cleaned = []
    for row in rows:
        if (not isinstance(row, dict) or set(row) != _REGION_FIELDS
                or not isinstance(row['id'], str) or len(row['id']) != 32
                or not all(c in '0123456789abcdef' for c in row['id']) or row['id'] in ids
                or not _identity(row['track_id'], 'track_')
                or not _identity(row['start_note_id'], 'note_') or not _identity(row['end_note_id'], 'note_')
                or not isinstance(row['recipe'], dict) or 'track_index' not in row['recipe']):
            raise ValueError('逐轨草稿包含无效的片段或音符 ID。')
        ids.add(row['id'])
        cleaned.append({**row, 'recipe': region_settings([row['recipe']])[0]})
    region_settings([row['recipe'] for row in cleaned])
    options = draft_options(data.get('options', {}))
    if options['style_regions']:
        raise ValueError('逐轨片段只能通过音符身份保存。')
    preset = data.get('preset')
    if preset is not None:
        if (cleaned or EDITOR_OPTION_KEYS.intersection(options) or not isinstance(preset, dict)
                or preset.get('input_sha256') != input_sha256):
            raise ValueError('逐轨草稿的预设绑定与当前工程不符。')
        preset = validate_plan(preset, allow_pending=True)
    result = {'schema_version': 2, 'input_sha256': input_sha256, 'regions': cleaned,
              'options': options, 'preset': preset, 'confirmed': data.get('confirmed', False)}
    if 'studio' in data:
        studio = data['studio']
        if not isinstance(studio, dict) or set(studio) - {'expression_gestures'} != {'amounts', 'muted_regions'}:
            raise ValueError('无法读取调音设置。')
        amounts, muted = studio['amounts'], studio['muted_regions']
        channels = {'loudness', 'tension', 'breathiness'}
        if (not isinstance(amounts, dict) or set(amounts) - {'voicing'} != channels
                or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in amounts.values())
                or not isinstance(muted, list) or not all(isinstance(key, str) for key in muted)):
            raise ValueError('无法读取调音设置。')
        result['studio'] = {'amounts': dict(amounts), 'muted_regions': sorted(ids.intersection(muted))}
        if 'expression_gestures' in studio:
            result['studio']['expression_gestures'] = workflow.normalize_expression_gestures(studio['expression_gestures'])
    return result


def rebind_draft_for_project(project, data):
    """Carry over compatible style regions, options, and studio amounts after an external SHA change."""
    if (not isinstance(data, dict) or data.get('schema_version') != 2
            or not hasattr(project, 'region') or not hasattr(project, 'editable')):
        return None
    editable_ids = set(project.editable)
    by_track_index = {row['index']: key for key, row in project.tracks.items() if key in editable_ids}
    rebound_regions = []
    for row in data.get('regions') or ():
        if not isinstance(row, dict) or not isinstance(row.get('recipe'), dict):
            continue
        recipe = row['recipe']
        track_id = row.get('track_id')
        if track_id not in editable_ids:
            track_id = by_track_index.get(recipe.get('track_index'))
        if not track_id or track_id not in editable_ids:
            continue
        start, end = recipe.get('start'), recipe.get('end')
        if not (_finite_number(start) and _finite_number(end)) or float(end) <= float(start):
            continue
        lo = max(project.minimum, float(start))
        hi = min(project.maximum, float(end))
        if hi <= lo:
            continue
        brush = {key: deepcopy(value) for key, value in recipe.items()
                 if key not in ('start', 'end', 'track_index')}
        try:
            candidate = project.region(track_id, lo, hi, brush, identity=row.get('id'))
            if candidate is None:
                continue
            rebound_regions = project.overlay_regions(rebound_regions, [candidate])
        except (ValueError, KeyError, TypeError):
            continue
    kept_ids = {row['id'] for row in rebound_regions}

    raw_options = data.get('options') if isinstance(data.get('options'), dict) else {}
    cleaned_options = {
        key: deepcopy(value) for key, value in raw_options.items()
        if key not in EDITOR_OPTION_KEYS and key != 'style_regions'
    }
    if isinstance(cleaned_options.get('track_indices'), list):
        filtered_indices = [idx for idx in cleaned_options['track_indices'] if idx in by_track_index]
        cleaned_options['track_indices'] = filtered_indices or None
    if isinstance(cleaned_options.get('reference_sources'), list):
        cleaned_options['reference_sources'] = [
            row for row in cleaned_options['reference_sources']
            if isinstance(row, dict) and row.get('track_index') in by_track_index
        ]
    try:
        normalized_options = draft_options(cleaned_options)
    except (ValueError, TypeError, KeyError):
        normalized_options = draft_options({})

    candidate_doc = {
        'schema_version': 2,
        'input_sha256': project.sha256,
        'regions': rebound_regions,
        'options': normalized_options,
        'preset': None,
        'confirmed': bool(data.get('confirmed', False)),
    }
    studio = data.get('studio')
    if isinstance(studio, dict):
        amounts = studio.get('amounts')
        if isinstance(amounts, dict):
            valid_amounts = {}
            for channel in ('loudness', 'tension', 'breathiness', 'voicing'):
                val = amounts.get(channel)
                if _finite_number(val):
                    valid_amounts[channel] = max(0.0, min(1.0, float(val)))
            if {'loudness', 'tension', 'breathiness'} <= valid_amounts.keys():
                muted = studio.get('muted_regions') or ()
                candidate_doc['studio'] = {
                    'amounts': valid_amounts,
                    'muted_regions': sorted(kept_ids.intersection(k for k in muted if isinstance(k, str))),
                }
    try:
        normalized = normalize_timeline_draft(project.sha256, candidate_doc)
        project.verify_regions(normalized['regions'])
        return normalized
    except (ValueError, TypeError, KeyError):
        return None


class TuningState:
    """Keep song drafts with their song and independent drafts in recovery."""

    def __init__(self, root):
        self.root = Path(root)

    def _jobs_dir(self):
        from vwa.app.common import DATA_ROOT, ROOT, output_directory
        return output_directory() if self.root.resolve() in (ROOT.resolve(), DATA_ROOT.resolve()) else self.root / 'jobs'

    def _recovery_dir(self, source):
        identity = hashlib.sha256(str(Path(source).resolve()).casefold().encode()).hexdigest()[:24]
        return self.root / 'cache/recovery/tuning' / identity

    @staticmethod
    def _same_path(first, second):
        if not first or not second:
            return False
        try:
            return str(Path(first).resolve()).casefold() == str(Path(second).resolve()).casefold()
        except OSError:
            return False

    def _read_recovery_fallback(self, project, source):
        from vwa.tuning.preset_documents import read_regular_bytes

        rec_dir = self._recovery_dir(source)
        if not rec_dir.is_dir():
            return None
        candidates = []
        latest = rec_dir / 'latest.json'
        if latest.is_file():
            candidates.append(latest)
        try:
            others = [
                p for p in rec_dir.iterdir()
                if p.is_file() and p.suffix == '.json' and p.name != 'latest.json'
            ]
            others.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
            candidates.extend(others[:3])
        except OSError:
            pass
        for candidate in candidates:
            try:
                raw = read_regular_bytes(candidate, limit=1024**2)
                doc = json.loads(raw.decode('utf-8-sig'))
            except (OSError, ValueError):
                continue
            rebound = rebind_draft_for_project(project, doc)
            if rebound is not None:
                return {'exists': True, 'data': rebound, 'revision': digest(rebound),
                        'path': str(candidate), 'migrated_from_sha': doc.get('input_sha256')}
        return None

    def read(self, project, job='', *, source=None):
        identity = project.sha256
        source = source or project.project['path']
        song = existing_song_directory(source, job=job)
        if song is None:
            cached = read_tuning_edits(self._recovery_dir(source), identity, normalize=normalize_timeline_draft)
            if cached['exists']:
                return cached
            song = song_directory(source, self._jobs_dir())
        path = song / PROJECT_FILE
        song_editor_fallback = None
        if path.is_file():
            tuning = resolve_paths(song, read_project(song)['tuning'])
            data = tuning.get('editor')
            if data and data.get('input_sha256') == identity:
                return {'exists': True, 'data': normalize_timeline_draft(identity, data),
                        'revision': digest(data), 'path': str(path)}
            if (isinstance(data, dict) and data.get('schema_version') == 2
                    and self._same_path(tuning.get('active_project_path'), source)):
                song_editor_fallback = (data, path)
        v2 = read_tuning_edits(self.root / 'cache/style-region-drafts/v2', identity,
                               normalize=normalize_timeline_draft)
        if v2['exists']:
            return v2
        # Cross-SHA carry-over: keep compatible style regions & studio amounts after external edits.
        if song_editor_fallback is not None:
            raw_data, doc_path = song_editor_fallback
            rebound = rebind_draft_for_project(project, raw_data)
            if rebound is not None:
                return {'exists': True, 'data': rebound, 'revision': digest(rebound),
                        'path': str(doc_path), 'migrated_from_sha': raw_data.get('input_sha256')}
        recovered = self._read_recovery_fallback(project, source)
        if recovered is not None:
            return recovered
        return v2

    def legacy(self, identity):
        return read_tuning_edits(self.root / 'cache/style-region-drafts', identity)

    def write(self, project, data, job='', *, source=None):
        source = str(source or project.project['path'])
        song = existing_song_directory(source, job=job)
        data = normalize_timeline_draft(project.sha256, data)
        if song is None:
            rec_dir = self._recovery_dir(source)
            path = rec_dir / (_require_sha256(project.sha256) + '.json')
            atomic_json(path, data)
            atomic_json(rec_dir / 'latest.json', data)
            return self.read(project, source=source)
        options = data['options']
        refs = options.get('reference_sources', [])
        reference = refs[0].get('path', '') if refs else ''
        tuning = {'active_project_path': source, 'reference_vocal_path': reference,
                  'mode': 'reference' if options['expression_mode'] == 'reference' else 'style',
                  'style_id': options['performance_style'],
                  'params': {'strength': options['style_strength'], 'dynamics': options['dynamics_strength'],
                             'tension': options.get('reference_tension'), 'breathiness': options.get('reference_breathiness')},
                  'segments': data['regions'],
                  'manual_overrides': {key: options[key] for key in EDITOR_OPTION_KEYS if key in options},
                  'editor': data}
        update_project(song, {'tuning': tuning},
                       replace=(('tuning', 'editor'), ('tuning', 'manual_overrides'), ('tuning', 'params')))
        return {'revision': digest(data)}



def freeze_plan(project, regions, options, preset):
    normalized = editor_options(options)
    if tuple(normalized.get('note_edits', [])) != project.note_edits:
        raise ValueError('草稿里的音符修改与本次执行计划不一致。')
    if tuple(normalized.get('pitch_strokes', [])) != project.pitch_strokes:
        raise ValueError('草稿里的手绘修改与本次执行计划不一致。')
    project.validate_source(normalized, normalized['track_indices'] or [])
    if project.verify_regions(regions) != normalized['style_regions']:
        raise ValueError('逐轨片段与本次执行计划不一致。')
    if preset is not None:
        preset = validate_plan(preset, project=project.project, options=normalized)
    data = {'schema': 'vwa.track-tuning-plan/v2', 'input_sha256': project.sha256,
            'options': normalized, 'regions': deepcopy(regions), 'preset': preset}
    return digest(data), json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')


_REFERENCE_FLAGS = ('reference_dynamics', 'reference_tension', 'reference_breathiness', 'reference_voicing')
_SOURCES = ('preserve', 'reference', 'calibrated', 'retained')
_SETTING_KEYS = _REFERENCE_FLAGS + ('dynamics_strength', 'expression_density', 'style_technique',
                                    'technique_strength', 'technique_pitch')
_REGION_BRUSH_FIELDS = {
    'preset': 'performance_style', 'strength': 'style_strength', 'pitch': 'style_pitch',
    'detail': 'style_detail', 'technique': 'style_technique', 'technique_strength': 'technique_strength',
    'technique_pitch': 'technique_pitch', 'style_recipe': 'style_recipe',
}


class SourceChanged(ValueError):
    """The loaded source or its task revision is no longer current."""


def local_file_path(value) -> str:
    """Return a clean local path suitable for QUrl.fromLocalFile on Windows."""
    return strip_extended_prefix(str(value or ''))


def initial_viewport(project, active_track: str, default_span: float = 18.0) -> tuple[float, float]:
    """Start at project.minimum, or advance to the first vocal note on long-intro tracks."""
    span = min(default_span, max(1.0, project.maximum - project.minimum))
    left = project.minimum
    windows = getattr(project, '_windows', None) or {}
    notes = (windows.get(active_track) or ((), ()))[0]
    if not notes:
        for track_notes, _ in windows.values():
            if track_notes:
                notes = track_notes
                break
    if notes:
        first = float(notes[0]['start'])
        if first >= left + span * 0.85:
            upper = max(project.minimum, project.maximum - span)
            left = max(project.minimum, min(upper, first - 1.0))
    return left, span


def read_json_file(path, *, limit: int = 2 * 1024 * 1024):
    """Read a small workflow sidecar without trusting its size or schema."""
    path = Path(path)
    try:
        if not path.is_file() or not 0 < path.stat().st_size <= limit:
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def session_candidate(session, reason: str = ''):
    """Return the reverified result, or preserve a safe historical output."""
    try:
        return workflow.verified_result(session), ''
    except (OSError, ValueError, KeyError, TypeError) as error:
        reason = str(error)
    root = Path(session).resolve().parent
    state = read_json_file(root / 'status.json')
    if not state or not isinstance(state.get('output'), str):
        return None, reason
    try:
        declared = Path(state['output'])
        output = workflow._owned(root, declared if declared.is_absolute() else root / declared)
        if not output.is_file():
            return None, reason
        output_sha256 = file_hash(output)
        output_bytes = output.stat().st_size
        workflow.project_format(output)
        receipt_path = workflow._owned(root, workflow.receipt_path_for(output))
    except (OSError, ValueError):
        return None, reason
    receipt = read_json_file(receipt_path)
    if receipt and (receipt.get('session') not in (None, str(Path(session).resolve()))
                    or receipt.get('output') not in (None, str(output))):
        return None, reason
    report = receipt.get('report', {}) if receipt else {}
    return {
        'output': str(output), 'output_sha256': output_sha256, 'output_bytes': output_bytes,
        'receipt': str(receipt_path) if receipt_path.is_file() else '',
        'report': report if isinstance(report, dict) else {}, 'status': state.get('state', 'historical'),
        'receipt_verified': False, 'historical': True, 'historical_reason': reason,
    }, reason


def draft_projection(project, payload):
    options = payload['options'] if payload else {}
    result = project.with_edits(copy_project_data(options.get('note_edits', [])), options.get('pitch_strokes', []))
    if payload:
        result.verify_regions(payload['regions'])
    return result


def session_intent(session, project, *, default_options_fn: Callable[[], dict[str, Any]]):
    """Recover the last execution options and note identity where they are representable."""
    root = Path(session).resolve().parent
    warning = ''
    options = default_options_fn()
    raw_options = read_json_file(root / 'last-options.json')
    if raw_options is not None:
        try:
            options = draft_options(raw_options)
            project = draft_projection(project, {'options': options, 'regions': []})
        except (TypeError, ValueError) as error:
            warning = str(error)
            options = default_options_fn()
    recipes = options.get('style_regions', []) if isinstance(options, dict) else []
    by_index = {row['index']: key for key, row in project.tracks.items() if key in project.editable}
    regions = []
    for recipe in recipes if isinstance(recipes, list) else []:
        try:
            track = by_index[recipe['track_index']]
            brush = {key: deepcopy(recipe.get(key, engine.DEFAULTS[value]))
                     for key, value in _REGION_BRUSH_FIELDS.items()}
            region = project.region(track, recipe['start'], recipe['end'], brush)
            if region is not None:
                regions.append(region)
        except (KeyError, TypeError, ValueError) as error:
            warning = warning or str(error)
    options = draft_options({**options, 'style_regions': []})
    preset = None
    if not regions:
        try:
            preset = workflow.read_preset_binding(session)
        except (OSError, TypeError, ValueError) as error:
            warning = warning or str(error)
    payload = normalize_timeline_draft(project.sha256, {
        'schema_version': 2, 'input_sha256': project.sha256, 'regions': regions,
        'options': options, 'preset': preset, 'confirmed': False,
    })
    return payload, warning


def stop_check(stop) -> None:
    if stop.is_set():
        raise InterruptedError('调音操作已取消。')


def verify_input(project, job: str, artifact, stop) -> None:
    stop_check(stop)
    path = Path(project.project['path'])
    if not path.is_file() or file_hash(path, check=stop.is_set) != project.sha256:
        raise SourceChanged('源工程已改变，请重新载入；现有候选文件会保留。')
    if artifact:
        from vwa.ui.quick_results import detail

        inspected = detail(job, stop.is_set)
        identity = ('id', 'revision', 'sha256', 'path')
        if not any(row['available'] and all(row.get(key) == artifact.get(key) for key in identity)
                   for row in inspected['artifacts']):
            raise SourceChanged('任务中的源工程或上游版本已改变，请从任务与结果重新交接。')


def load_project(path, job: str, artifact, edits, sessions: Path, stop, *, review_score=False, legacy_sessions=None,
                 allow_curve_edits=True, policy: EditPolicy | None = None):
    stop_check(stop)
    project = ProjectNotes.load(path, expected_sha256=artifact.get('sha256') if artifact else None,
                                review_job=job if review_score else '', stop_check=stop.is_set,
                                allow_curve_edits=allow_curve_edits, policy=policy)
    verify_input(project, job, artifact, stop)
    restored = edits.read(project, job)
    previous = edits.legacy(project.sha256) if not restored['exists'] else {'data': None, 'revision': None}
    key = engine.digest([project.project['path'], project.sha256, job])[:24]
    root = sessions / key
    session = root / 'session.json'
    if legacy_sessions is not None and not Path(native_path(session)).is_file():
        previous_session = legacy_sessions / key / 'session.json'
        if Path(native_path(previous_session)).is_file():
            from vwa.app.vwa_io import checked_tree

            session = checked_tree(previous_session, legacy_sessions.parent)
    if Path(native_path(session)).is_file():
        data = workflow.read_session(session)
        if (data['input_sha256'], data['source'], data['job']) != (project.sha256, project.project['path'], job or None):
            raise ValueError('已有调音会话的源文件或任务不匹配。')
        result, warning = session_candidate(session)
    else:
        if Path(native_path(root)).exists():
            session = root.with_name(key + '-' + uuid4().hex[:8]) / 'session.json'
        result, warning = None, ''
    return project, restored, previous, session, result, warning


def resume_project(session, edits, stop, *, default_options_fn: Callable[[], dict[str, Any]],
                   has_review=lambda _job: False, allow_curve_edits=True):
    """Load any existing session from its immutable input snapshot."""
    path = Path(session).resolve()
    path = path / 'session.json' if path.is_dir() else path
    spec = workflow.read_session(path)
    source_warning = ''
    try:
        workflow.inspect_session_project(path)
    except (OSError, ValueError, KeyError, TypeError) as error:
        source_warning = str(error)
    snapshot = path.parent / spec['input_file']
    job = spec.get('job') or ''
    project = ProjectNotes.load(snapshot, expected_sha256=spec['input_sha256'],
                                review_job=job if has_review(job) else '', review_source=spec['source'],
                                stop_check=stop.is_set, allow_curve_edits=allow_curve_edits)
    project.project['candidate_origin'] = deepcopy(spec.get('input_origin'))
    verify_input(project, '', None, stop)
    restored = edits.read(project, spec.get('job') or '', source=spec['source'])
    previous = edits.legacy(project.sha256) if not restored['exists'] else {'data': None, 'revision': None}
    if restored['exists']:
        intent, warning = restored, ''
    else:
        payload, warning = session_intent(path, project, default_options_fn=default_options_fn)
        intent = {'data': payload, 'revision': None, 'recoveries': []}
    result, result_warning = session_candidate(path)
    warning = ' '.join(value for value in (source_warning, warning, result_warning if result else '') if value)
    return project, intent, previous, path, result, warning, spec['source'], spec.get('job') or ''


def preview_project(project, options, stop, send, *, inspect_report=None):
    """Compute parameter differences and the actual pitch layer before manual edits."""
    snapshot = workflow.read_source(project.project['path'])
    if snapshot.sha256 != project.sha256:
        raise SourceChanged('预览期间源工程已改变，请重新载入。')
    format, data = snapshot.format, snapshot.data
    if options['expression_mode'] != 'preserve':
        indices = workflow.check_targets(data, options, format)
        if options['expression_mode'] in ('reference', 'calibrated'):
            engine.sources_for(options, indices)
        else:
            for binding in engine.retained_rows(options, indices):
                path = Path(binding['project'])
                if not path.is_file() or workflow.project_format(path) != format:
                    raise ValueError('沿用原参数需要选择与当前工程同格式的文件。')
        return tr('已核对轨道和参数来源。参考音频、校准或沿用参数将在生成时处理。'), {}
    style = {}
    cancel = lambda: stop_check(stop)

    def capture(data):
        style.update(project.pitch_layer.curve_sources(data, cancel=cancel))

    _, report = workflow.apply_snapshot(snapshot, options, cancel=cancel, progress=send, observe_style=capture)
    if inspect_report is not None:
        inspect_report(report)
    indices = report['track_indices']
    curves = len(report['curve_changes'])
    if options.get('note_edits'):
        label = tr('预览：{tracks} 轨 · {notes} 个音符已修改 · {regions} 个风格片段 · {curves} 条曲线有变化。')
    else:
        label = tr('预览：{tracks} 轨 · {regions} 个逐轨片段 · {curves} 条曲线有变化。音符和时值保留。')
    label = label.format(tracks=len(indices), regions=len(options['style_regions']), curves=curves,
                         notes=len(report.get('note_changes', [])))
    if options.get('style_recipe') or any(region.get('style_recipe') for region in options['style_regions']):
        applied = report.get('style', {}).get('applied_controls', 0)
        skipped = report.get('style', {}).get('skipped_controls', 0)
        label += ' ' + tr('风格通道应用 {applied} 项，跳过 {skipped} 项。').format(applied=applied, skipped=skipped)
    if options.get('pitch_strokes'):
        label += ' ' + tr('手绘 {count} 段；覆盖风格音高偏移。').format(count=report['hand_pitch']['spans'])
    if format in workflow.STYLE_ADAPTERS and (not EDITOR_OPTION_KEYS.intersection(options) or options['style_regions']):
        adapter_note = {'vpr': ' VPR 只写 DYN 和 PIT；其他配方参数保留原样。',
                        'ustx': ' USTX 只写 DYN 和 PITD；其他配方参数保留原样。'}.get(format)
        label += tr(adapter_note) if adapter_note else ' ' + tr(workflow.style_adapter(format).STYLE_ONLY)
        if report.get('native_curve_skips'):
            label += tr(' 有原生曲线未能安全叠加，请核对回执。')
    elif report['status'] == 'partial':
        label += tr(' 有局部参数无法安全应用，生成后请核对结果。')
    return label, style


def execute_frozen_run(
    *,
    expected: str,
    raw: str,
    project,
    job: str,
    artifact,
    session: Path,
    resumed: bool,
    baseline: Path,
    original_source: str,
    stop,
    send,
):
    data = json.loads(raw)
    if engine.digest(data) != expected or data['input_sha256'] != project.sha256:
        raise ValueError('冻结计划已变化，请重新预览。')
    verify_input(project, job, artifact, stop)
    if not resumed and not Path(native_path(session)).is_file():
        workflow.create_session(baseline, session.parent, job=job or None)
    spec = workflow.read_session(session)
    identity = spec['input_sha256'], spec['source_sha256'], spec['source'], spec['job']
    if (identity != (project.sha256, project.sha256, original_source, job or None)
            or resumed and workflow._owned(session.parent, session.parent / spec['input_file']) != baseline):
        raise ValueError('会话输入不再对应冻结计划。')
    plan_path = workflow._owned(session.parent, session.parent / ('quick-plan-' + expected + '.json'))
    if not plan_path.is_file():
        atomic_json(plan_path, {'digest': expected, 'plan': data})
    else:
        stored = json.loads(plan_path.read_text(encoding='utf-8'))
        if stored.get('digest') != expected or engine.digest(stored.get('plan')) != expected:
            raise ValueError('已有逐轨计划的校验失败，未修改原工程或候选。')
    receipt = workflow.run_session(session, data['options'], cancel=lambda: stop_check(stop),
                                   progress=send, preset_binding=data['preset'])
    try:
        verify_input(project, job, artifact, stop)
        return receipt, ''
    except (OSError, ValueError) as stale:
        # Preserve a completed file even if the upstream job changed during rendering.
        return receipt, str(stale)


def classify_run_result(receipt: dict[str, Any], stale: str, project_format: str) -> tuple[str, str]:
    if stale:
        return 'partial', tr('已保留候选，但当前不可登记。') + ' ' + tr(stale)
    if not receipt.get('receipt_verified'):
        return 'partial', tr('工程已保存，回执待补全；可用同一计划重试。')
    partial = receipt['status'] == 'partial'
    state = 'partial' if partial else 'done'
    if partial:
        msg = tr('候选已生成，部分参数保留原样；请打开工程核对。')
    elif receipt['status'] == 'unchanged' and receipt['report'].get('mode') in ('reference', 'retained'):
        msg = tr('候选已生成，参数与原工程相同。')
    elif receipt['status'] == 'unchanged' and project_format in ('acep', 'ufdata'):
        msg = tr('本次没有可写入的音高变化，请检查所选音符和风格。')
    else:
        msg = tr('候选已生成。请在编辑器中核对并合成歌声。')
    return state, msg


def filter_task_projects(detail: dict[str, Any] | None) -> list[dict[str, str]]:
    rows = []
    for row in (detail or {}).get('artifacts', []):
        if (row.get('role') in ('editor_project', 'tuned_project') and row.get('available')
                and row.get('openable') and Path(row.get('path', '')).suffix.casefold() in workflow.TUNING_SUFFIXES):
            rows.append({
                'artifactId': str(row.get('id') or ''),
                'label': str(row.get('displayPath') or Path(row['path']).name),
                'path': str(row.get('path') or ''), 'sha256': str(row.get('sha256') or ''),
                'role': str(row.get('role') or ''),
            })
    return rows


def format_task_rows(rows) -> list[dict[str, str]]:
    return [
        {'jobId': str(row.get('jobId') or ''), 'title': str(row.get('title') or row.get('jobId') or ''),
         'statusText': str(row.get('statusText') or '')}
        for row in rows if isinstance(row, dict) and row.get('jobId')
    ]


MAX_DRAFT_REGIONS = 128
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_ALLOWED_FIELDS = frozenset({
    'schema_version', 'input_sha256', 'style_regions', 'mode', 'selection',
    'selected_index', 'track_indices', 'tool', 'editor_intent', 'next_tool',
    '_sync',
})
_TOOL_FIELDS = frozenset({
    'performance_style', 'style_strength', 'style_detail', 'style_pitch',
    'style_technique', 'technique_strength', 'technique_pitch',
})

class DraftError(ValueError):
    """A stable, machine-readable draft storage error."""

    def __init__(self, code, message, details=None):
        if details is not None and not isinstance(details, dict):
            raise TypeError('details must be a dict or None')
        self.code = str(code)
        self.message = str(message)
        self.details = dict(details or {})
        super().__init__(self.message)


def _invalid(message, **details):
    raise DraftError('invalid_draft', message, details)


def _require_sha256(value, *, field='input_sha256'):
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise DraftError(
            'invalid_' + field,
            '草稿的 ' + field + ' 必须是 64 位小写十六进制 SHA-256。',
            {'field': field},
        )
    return value


def _finite_number(value):
    return (type(value) in (int, float) and math.isfinite(value))


def _normalise_selection(value):
    # A cleared or not-yet-completed timeline selection is represented by null.
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        _invalid('草稿选区必须为 null 或两个有限数值。', field='selection')
    if not all(_finite_number(part) for part in value):
        _invalid('草稿选区端点必须是有限数值。', field='selection')
    first, second = sorted((float(value[0]), float(value[1])))
    return [first, second]


def _normalise_tracks(value):
    if value is None:
        return []
    if not isinstance(value, list):
        _invalid('草稿轨道列表必须为数组。', field='track_indices')
    tracks = []
    seen = set()
    for item in value:
        if type(item) is not int or item < 0:
            _invalid('草稿轨道索引必须为非负整数。', field='track_indices')
        if item in seen:
            _invalid('草稿轨道索引不能重复。', field='track_indices')
        seen.add(item)
        tracks.append(item)
    return tracks


def _normalise_tool(value):
    from vwa.tuning import style_catalog
    from vwa.tuning.style_presets import detail_settings, pitch_default, technique_settings

    if value is None:
        value = {}
    if not isinstance(value, dict):
        _invalid('草稿工具设置必须为对象。', field='tool')
    unknown = set(value) - _TOOL_FIELDS
    if unknown:
        _invalid('草稿工具设置包含未知字段。', field='tool', unknown=sorted(unknown))

    preset = value.get('performance_style', style_catalog.DEFAULT_STYLE_ID)
    if not style_catalog.is_visible_style(preset):
        _invalid('草稿工具的风格预设无效。', field='tool.performance_style')
    strength = value.get('style_strength', .6)
    if not _finite_number(strength) or not 0 <= strength <= 1:
        _invalid('草稿工具的风格强度应为 0–100%。', field='tool.style_strength')
    pitch = value.get('style_pitch', pitch_default(preset))
    if type(pitch) is not bool:
        _invalid('草稿工具的音高开关必须为布尔值。', field='tool.style_pitch')
    try:
        detail = detail_settings(value.get('style_detail'))
        technique = technique_settings(value)
    except (TypeError, ValueError) as error:
        _invalid(str(error), field='tool')

    return {
        'performance_style': preset,
        'style_strength': float(strength),
        'style_pitch': pitch,
        'style_detail': detail,
        'style_technique': technique['style_technique'],
        'technique_strength': technique['technique_strength'],
        'technique_pitch': technique['technique_pitch'],
    }


def normalize_draft(input_sha256, data):
    """Return the canonical flat schema-1 draft payload.

    Any supplied ``_sync`` object is deliberately ignored.  Sync sequence and
    writer fields are storage metadata and are assigned only by ``write``.
    """
    from vwa.tuning.style_presets import region_settings

    input_sha256 = _require_sha256(input_sha256)
    if not isinstance(data, dict):
        _invalid('草稿必须为 JSON 对象。')
    unknown = set(data) - _ALLOWED_FIELDS
    if unknown:
        _invalid('草稿包含未知字段。', unknown=sorted(unknown))

    schema_version = data.get('schema_version', 1)
    if type(schema_version) is not int or schema_version != 1:
        _invalid('草稿 schema_version 必须为 1。', field='schema_version')
    stored_input = data.get('input_sha256')
    if stored_input != input_sha256:
        _invalid('草稿 input_sha256 与目标文件不一致。', field='input_sha256')

    raw_regions = data.get('style_regions', [])
    if not isinstance(raw_regions, list) or len(raw_regions) > MAX_DRAFT_REGIONS:
        _invalid('草稿风格片段数量必须在 0–128 之间。', field='style_regions')
    if any(isinstance(row, dict) and 'track_index' in row for row in raw_regions):
        _invalid('逐轨片段必须保存在新版草稿中。', field='style_regions')
    selected_index = data.get('selected_index', -1)
    if type(selected_index) is not int or selected_index < -1 or selected_index >= len(raw_regions):
        _invalid('草稿所选片段索引越界。', field='selected_index')
    try:
        regions = region_settings(deepcopy(raw_regions))
    except (TypeError, ValueError) as error:
        _invalid(str(error), field='style_regions')

    # region_settings sorts by time.  Preserve the semantic selected region
    # instead of accidentally selecting whichever row moved into that position.
    if selected_index >= 0:
        chosen = raw_regions[selected_index]
        try:
            chosen_start = float(chosen['start'])
            chosen_end = float(chosen['end'])
        except (KeyError, TypeError, ValueError):
            _invalid('草稿所选片段没有有效时间范围。', field='selected_index')
        selected_index = next((index for index, row in enumerate(regions)
                               if row['start'] == chosen_start and row['end'] == chosen_end), -1)
        if selected_index < 0:
            _invalid('草稿所选片段无法在规范化后定位。', field='selected_index')

    mode = data.get('mode', 'whole')
    if mode not in ('whole', 'regions'):
        _invalid('草稿模式必须为 whole 或 regions。', field='mode')
    selection = _normalise_selection(data.get('selection'))
    tracks = _normalise_tracks(data.get('track_indices', []))
    tool = _normalise_tool(data.get('tool'))
    editor_intent = data.get('editor_intent', 'new')
    if editor_intent not in ('new', 'edit'):
        _invalid('草稿编辑意图必须为 new 或 edit。', field='editor_intent')
    if selected_index < 0:
        editor_intent = 'new'
    next_tool = _normalise_tool(data['next_tool']) if 'next_tool' in data else deepcopy(tool)

    return {
        'schema_version': 1,
        'input_sha256': input_sha256,
        'style_regions': regions,
        'mode': mode,
        'selection': selection,
        'selected_index': selected_index,
        'track_indices': tracks,
        'tool': tool,
        'editor_intent': editor_intent,
        'next_tool': next_tool,
    }


def read_tuning_edits(root, input_sha256, *, normalize=normalize_draft):
    from vwa.tuning.preset_documents import read_regular_bytes

    identity = _require_sha256(input_sha256)
    path = Path(root) / (identity + '.json')
    try:
        raw = read_regular_bytes(path, limit=1024**2)
    except FileNotFoundError:
        return {'exists': False, 'data': None, 'revision': None, 'path': str(path)}
    document = json.loads(raw.decode('utf-8-sig'))
    data = normalize(identity, document)
    return {'exists': True, 'data': data, 'revision': hashlib.sha256(raw).hexdigest(), 'path': str(path)}
