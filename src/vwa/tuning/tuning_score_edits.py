"""Revision-bound edits to native scores without format conversion."""
from bisect import bisect_right
from copy import deepcopy
from dataclasses import dataclass, replace
import hashlib
import json
import math
import re
import unicodedata

from vwa.preparation.preparation_languages import lyric_continuation, normalize_english_punctuation
from vwa.tuning.edit_policy import EditPolicy, HARD_LOCK_KEYS, HardBoundaryError, LOCK_KEYS
from vwa.tuning.vocal_expression import SV_QUARTER
from vwa.tuning.tuning_native import at_path as _native, native_group_path
from vwa.tuning.tuning_note_detail import DETAILS, field_views, integer_field, read_fields, valid_value


DIRECT_FORMATS = frozenset(('ustx', 'svp'))
VOCALOID_FORMATS = frozenset(('vpr', 'vprx', 'vsqx'))
ADAPTED_FIELDS = {
    'vpr': {'lyric': 'lyric', 'pitch': 'number', 'onset': 'pos', 'duration': 'duration'},
    'vprx': {'lyric': 'lyric', 'pitch': 'number', 'onset': 'pos', 'duration': 'duration'},
    'vsqx': {'lyric': 'lyric', 'pitch': 'number', 'onset': 'pos', 'duration': 'duration'},
    'acep': {'lyric': 'lyric', 'pitch': 'pitch', 'onset': 'pos', 'duration': 'dur'},
    'ufdata': {'lyric': 'lyric', 'pitch': 'key', 'onset': 'tickOn', 'duration': 'tickOff'},
}
FORMATS = DIRECT_FORMATS | frozenset(ADAPTED_FIELDS)
STRUCTURAL_FORMATS = frozenset(('svp', 'ustx', 'acep', 'vpr', 'vsqx'))
FIELDS = frozenset(('lyric', 'pitch', 'onset', 'duration', 'pronunciation')) | DETAILS.keys()
MAX_EDITS = 4096
MAX_EDIT_BYTES = 640 * 1024  # Leave room in the shared draft for styles and metadata.
MIN_STRUCTURAL_SECONDS = .025
UNSUPPORTED = '此工程格式暂不支持改词或改音符。'
PHONEMES = '此音符有手工发音或延音设置，请在原编辑器改词。'
TIMING = '此音符或片段有手工时序、曲线或音素，已保护原位置和时长。'
PITCH = '此片段有原生音高锚点或重录参数，已保护音符音高。'
VPR_PHONEME = '无法为此 VOCALOID 歌词确定原语言的发音。可使用工程里同语言的已有词，或在 VOCALOID 中改词。'
VPR_PHONE_COUNT = '新发音与原音素的数量不同，无法保留音素位置，请在 VOCALOID 中改词。'
VOCALOID_LINKED_LYRIC = '这个英文词有需要保护的续唱发音，请在 VOCALOID 中一起修改。'


def _lyric(text):
    if not isinstance(text, str):
        raise ValueError('歌词必须是文字。')
    text = text.strip()
    if (not text or len(text) > 300 or any(unicodedata.category(c) in ('Cc', 'Cs', 'Zl', 'Zp') for c in text)
            or (text not in ('-', '+', 'br') and _special_lyric(text, extended=False))):
        raise ValueError('请输入单个音符的歌词文字；延音、换气和手工发音请在原编辑器处理。')
    return text


def _pronunciation(value):
    if (not isinstance(value, str) or len(value) > 300 or '[' in value or ']' in value
            or any(unicodedata.category(ch) in ('Cc', 'Cs', 'Zl', 'Zp') for ch in value)):
        raise ValueError('请输入发音文字，可用空格分隔音素。')
    return value.strip()


def _score_integer(field, value):
    lower = 1 if field == 'duration' else 0
    upper = 127 if field == 'pitch' else 2**52 - 1
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError('音符音高、位置或时长无效。')
    return value


def _normalize_insert(row):
    required = {'op', 'insert_id', 'track_index', 'onset', 'duration', 'pitch', 'lyric'}
    source_fields = {'source_note_id', 'source_onset', 'source_duration'}
    if not required <= row.keys() <= required | {'part_key', 'split', 'curve_offset'} | source_fields:
        raise ValueError('插入音符的字段无效。')
    identity = row['insert_id']
    source = row.get('source_note_id')
    if source is not None and (not source_fields <= row.keys()
                               or not isinstance(source, str) or not re.fullmatch(r'note_[0-9a-f]{24}', source)):
        raise ValueError('插入音符的身份无效。')
    pattern = r'note_[0-9a-f]{24}' if source else r'ins_[0-9a-f]{12,24}'
    if not isinstance(identity, str) or not re.fullmatch(pattern, identity):
        raise ValueError('插入音符的身份无效。')
    item = dict(row, lyric='-' if source and row['lyric'] == '-' else _lyric(row['lyric']))
    if _special_lyric(item['lyric']) and item['lyric'] not in ('-', '+', 'br'):
        raise ValueError('请输入可演唱的插入歌词。')
    for field in ('track_index', 'onset', 'duration', 'pitch'):
        item[field] = _score_integer(field, row[field])
    if source:
        item['source_onset'] = _score_integer('onset', row['source_onset'])
        item['source_duration'] = _score_integer('duration', row['source_duration'])
    if 'split' in row:
        item['split'] = _normalize_split(row['split'])
    if 'curve_offset' in row:
        item['curve_offset'] = _curve_offset(row['curve_offset'])
    if 'part_key' in row and (not isinstance(row['part_key'], str) or not 0 < len(row['part_key']) <= 128):
        raise ValueError('插入音符的片段无效。')
    return item


def _normalize_split(value):
    if not isinstance(value, dict) or not {'onset'} <= value.keys() <= {'onset', 'pitch', 'lyric'}:
        raise ValueError('拆分音符的字段无效。')
    split = {field: _score_integer(field, value[field]) for field in ('onset', 'pitch') if field in value}
    if 'lyric' in value:
        split['lyric'] = '-' if value['lyric'] == '-' else _lyric(value['lyric'])
        if split['lyric'] not in ('-', '+', 'br') and _special_lyric(split['lyric']):
            raise ValueError('请输入可演唱的拆分歌词。')
    return split


def _normalize_note_edit(row):
    if not row.keys() <= FIELDS | {'note_id', 'deleted', 'split', 'curve_offset', 'native'} or len(row) < 2:
        raise ValueError('音符修改含有未知字段。')
    identity = row.get('note_id')
    if not isinstance(identity, str) or not re.fullmatch(r'note_[0-9a-f]{24}', identity):
        raise ValueError('音符修改的身份无效。')
    if 'deleted' in row:
        if row['deleted'] is not True:
            raise ValueError('删除不能与同一音符的其他修改一起保存。')
        if row.keys() == {'note_id', 'deleted'}:
            return {'note_id': identity, 'deleted': True}
        if (row.keys() == {'note_id', 'deleted', 'native'}
                and isinstance(row.get('native'), dict) and row['native'] == {'detach': True}):
            return {'note_id': identity, 'deleted': True, 'native': {'detach': True}}
        raise ValueError('删除不能与同一音符的其他修改一起保存。')
    item = {'note_id': identity}
    if 'native' in row:
        native = row['native']
        if (not isinstance(native, dict) or not native or not native.keys() <= {'patch', 'detach', 'splices'}
                or not isinstance(native.get('patch', {}), dict) or type(native.get('detach', False)) is not bool
                or not isinstance(native.get('splices', []), list)):
            raise HardBoundaryError('INVALID_GEOMETRY')
        from .edit_plan import validate_note_patch
        validate_note_patch(native.get('patch', {}))
        for splice in native.get('splices', []):
            if (not isinstance(splice, list) or len(splice) != 3 or any(type(x) is not int for x in splice[:2])
                    or not isinstance(splice[2], list) or len(splice[2]) > 1):
                raise HardBoundaryError('INVALID_GEOMETRY')
        item['native'] = deepcopy(native)
    if 'split' in row:
        item['split'] = _normalize_split(row['split'])
    if 'curve_offset' in row:
        item['curve_offset'] = _curve_offset(row['curve_offset'])
    for key in FIELDS & row.keys():
        value = row[key]
        if key == 'lyric':
            item[key] = _lyric(value)
        elif key == 'pronunciation':
            item[key] = _pronunciation(value)
        elif key in DETAILS:
            if not valid_value(key, value):
                raise ValueError('音符参数超出可编辑范围。')
            item[key] = int(value) if int(value) == value else value
        else:
            item[key] = _score_integer(key, value)
    return item


def _curve_offset(value):
    if type(value) is not int or not -2**52 < value < 2**52:
        raise ValueError('音符位置无效。')
    return value


def normalize_edits(rows):
    if not isinstance(rows, list) or len(rows) > MAX_EDITS:
        raise ValueError('音符修改清单无效或过长。')
    output, seen = [], set()
    size = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('音符修改含有未知字段。')
        item = _normalize_insert(row) if row.get('op') == 'insert' else _normalize_note_edit(row)
        identity = item.get('note_id', item.get('insert_id'))
        if identity in seen:
            raise ValueError('音符修改的身份无效或重复。')
        seen.add(identity)
        size += len(json.dumps(item, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
        if size > MAX_EDIT_BYTES:
            raise ValueError('音符修改清单无效或过长。')
        output.append(item)
    return sorted(output, key=lambda row: (row.get('note_id', ''), row.get('insert_id', '')))


def _split_identity(identity, onset):
    return 'note_' + hashlib.sha256(f'{identity}:split:{onset}'.encode()).hexdigest()[:24]


def _nonempty(value):
    if isinstance(value, dict):
        return any(_nonempty(entry) for key, entry in value.items() if key != 'mode')
    return bool(value)


def _special_lyric(lyric, *, extended=True):
    lyric = lyric.strip().casefold()
    return (not lyric or lyric_continuation(lyric) is not None or lyric in ('r', 'sil', 'pau', 'br', 'ap', 'sp')
            or lyric.startswith('.') or '[' in lyric or ']' in lyric or extended and
            (lyric == '/' or re.fullmatch(r'br\d+', lyric) is not None or re.search(r'#\d+$', lyric) is not None))


def _trim_phones(value):
    if isinstance(value, str):
        tokens = value.split()
        if tokens and len(tokens) <= 40 and len(value) <= 300 and not _special_lyric(value):
            return ' '.join(tokens)
    return None


@dataclass(frozen=True)
class NativeGroup:
    path: tuple
    raw: dict
    minimum: int
    maximum: int
    timed: bool
    protected: frozenset
    pitch_starts: tuple = ()
    pitch_ends: tuple = ()
    pitch_absolute: bool = False
    unknown_pitch: bool = False
    native_bend: bool = False

    def pitch_window(self, start, end):
        i = bisect_right(self.pitch_ends, start)
        before = self.pitch_ends[i-1] if i else self.minimum
        after = self.pitch_starts[i] if i < len(self.pitch_starts) else self.maximum
        return max(self.minimum, before), min(self.maximum, after), after < end


def _adapted_group(data, format, place, *, allow_curve_edits=True):
    step = getattr(place, 'step', SV_QUARTER // 480)
    path = native_group_path(format, place.track_index, place.index)
    raw = _native(data, path)
    offset = place.offset // step
    lower = max(0, -offset)
    if format in VOCALOID_FORMATS:
        from vwa.formats.vpr_adapter import PIT, _curve as controller, score_automation_changes_in_part
        upper = place.length
        if upper is None:
            upper = max((note.end - place.offset) // step for note in place.notes)
        if allow_curve_edits:
            timed = bool(raw.get('timingProtected'))
            native_bend = False
        elif format == 'vsqx':
            from vwa.formats.vsqx_adapter import projected_note_protection

            timed, native_bend = projected_note_protection(raw, lower)
        else:
            track_effects = data['tracks'][place.track_index].get('midiEffects') if format == 'vprx' else None
            timed = (raw.get('timingProtected') or score_automation_changes_in_part(raw, lower)
                     or track_effects and score_automation_changes_in_part({'midiEffects': track_effects}, lower))
            _, bend = controller(raw, PIT)
            native_bend = bend is None or any(event['value'] != 0 for event in bend['events'])
        timed = timed or len(place.notes) != len(raw['notes'])
        return NativeGroup(path, raw, lower, min(upper, 2**30 - 1 - max(0, offset)),
                           timed, frozenset(place.overlap_spans), native_bend=native_bend)
    if format == 'acep':
        first = int(raw.get('clipPos', 0))
        upper = first + int(raw.get('clipDur', raw.get('dur')))
        params = raw.get('parameters', {})
        # The named offset/voice lanes can't override the base MIDI note.
        relative = {'pitchDelta', 'energy', 'breathiness', 'tension', 'falsetto', 'gender', 'vuv',
                    'realEnergy', 'realBreathiness', 'realTension', 'realFalsetto'}
        unknown = any(v for key, v in params.items() if key not in relative)
        return NativeGroup(path, raw, max(lower, first), min(10**8 - 1, upper),
                           False if allow_curve_edits else any(params.values()),
                           frozenset(place.protected), unknown_pitch=unknown)
    pitch = raw.get('pitch') or {'ticks': [], 'values': [], 'isAbsolute': True}
    ticks, values = pitch['ticks'], pitch['values']
    starts, ends = [], []
    for i, value in enumerate(values):
        if value is not None and value != 0:
            start, end = ticks[i], ticks[i+1] if i+1 < len(ticks) else 10**8
            if start < end:
                starts.append(start)
                ends.append(end)
    return NativeGroup(path, raw, lower, 10**8 - 1, False, frozenset(),
                       tuple(starts), tuple(ends), pitch['isAbsolute'])


def _vpr_phone_positions(note, phones):
    points = note.get('phonemePositions')
    if points is None or points == []:
        return ()
    if (not phones or not isinstance(points, list) or len(points) != len(phones.split()) + 1
            or any(not isinstance(p, dict) or set(p) != {'pos'} or type(p['pos']) is not int
                   or not -2**30 < p['pos'] < 2**30 for p in points)):
        return None
    positions = tuple(p['pos'] for p in points)
    return positions if positions == tuple(sorted(positions)) else None


def _adapted_target(format, group, index, old, *, allow_curve_edits=True):
    note = group.raw['notes'][index]
    start, end = old['onset'], old['onset'] + old['duration']
    timed = group.timed or (start, end) in group.protected
    pitched = group.unknown_pitch
    if not allow_curve_edits and index + 1 < len(group.raw['notes']):
        next_note = group.raw['notes'][index + 1]
        next_lyric = next_note.get('lyric')
        if isinstance(next_lyric, str) and (lyric_continuation(next_lyric) is not None or next_lyric == '/'):
            timed = True
    lyric_reason, minimum_duration, lang, slots = '', 1, None, 0
    if format in VOCALOID_FORMATS:
        from vwa.formats.vpr_adapter import _authored_vibrato, score_language
        phones = _trim_phones(note.get('phoneme'))
        positions = _vpr_phone_positions(note, phones)
        lock = note.get('isProtected')
        locked = lock is not None and lock is not False
        lang = score_language(group.raw, note)
        if locked or positions is None or note.get('phoneme') and not phones:
            lyric_reason = PHONEMES
        elif lang is None:
            lyric_reason = VPR_PHONEME
        elif lang == 1 and old['lyric'].endswith('-'):
            # Yamaha can store an already split English syllable here.
            lyric_reason = VOCALOID_LINKED_LYRIC
        if positions:
            slots = len(positions) - 1
            minimum_duration = max(1, min(old['duration'], positions[-1] + 1))
        skill = note.get('singingSkill')
        if isinstance(skill, dict) and type(skill.get('duration')) is int:
            minimum_duration = max(minimum_duration, min(old['duration'], skill['duration']))
        pitched = (not allow_curve_edits and bool(note.get('directPitches'))) or (
            not allow_curve_edits and format == 'vprx' and locked
        )
        timed = timed or pitched or (not allow_curve_edits and locked) or positions is None or (
            not allow_curve_edits and _authored_vibrato(note)
        )
        if format == 'vsqx' and start < group.minimum:
            timed = True
    elif format == 'acep':
        custom_timing = (note.get('headConsonants') or note.get('tailConsonants')
                         or note.get('consonantLen') or note.get('brLen') or note.get('phonemes'))
        if (custom_timing or note.get('pronunciation') or note.get('syllable')
                or note.get('freezedDefaultSyllable')):
            lyric_reason = PHONEMES
        timed = timed or (not allow_curve_edits and bool(custom_timing))
    elif note.get('phoneme'):
        lyric_reason = PHONEMES
    return lyric_reason, timed, pitched, minimum_duration, lang, slots


def _english_linked_notes(part, index):
    """Find the original contiguous continuation notes for one word."""
    from vwa.formats.vpr_adapter import score_language

    head = part['notes'][index]
    end = head['pos'] + head['duration']
    linked = []
    for next_index in range(index + 1, len(part['notes'])):
        note = part['notes'][next_index]
        text = note.get('lyric')
        if (not isinstance(text, str) or (not lyric_continuation(text) and text != '/')
                or type(note.get('pos')) is not int or type(note.get('duration')) is not int
                or not 0 <= note['pos'] - end <= 1 or score_language(part, note) != 1):
            break
        linked.append(note)
        end = note['pos'] + note['duration']
    return tuple(linked)


@dataclass(frozen=True)
class Target:
    track: int
    path: tuple
    offset: int
    step: int
    minimum: int
    maximum: int
    old: dict
    fields: dict
    lyric_reason: str
    timing_reason: str
    pitch_reason: str
    pronunciation: str
    minimum_duration: int = 1
    language: int | None = None
    phoneme_slots: int = 0
    linked_notes: tuple = ()
    structural_reason: str = ''
    pitch_offset: int = 0

    def reason(self, field):
        if field not in self.fields:
            return '所选音符没有此原生参数，或该参数受保护。'
        return {'lyric': self.lyric_reason, 'pitch': self.pitch_reason,
                'onset': self.timing_reason, 'duration': self.timing_reason}.get(field, '')

    def capabilities(self):
        return {'lyricReason': self.lyric_reason, 'timingReason': self.timing_reason,
                'pitchReason': self.pitch_reason}


class ScoreEdits:
    def __init__(self, data, format, geometry, context, *, allow_curve_edits=True, policy: EditPolicy | None = None):
        self.format = format
        self.context = context
        self.policy = policy or EditPolicy.from_legacy(allow_curve_edits=allow_curve_edits)
        self.allow_curve_edits = not self.policy.legacy_protection
        self.minimum_seconds = 0 if self.allow_curve_edits else MIN_STRUCTURAL_SECONDS
        self.shared_ids = set()
        self.locked_ids = set()
        self.field_locks = {}
        project, layout = geometry
        self.vsqx_sequence = layout.sequence if format == 'vsqx' else None
        native_data = self.vsqx_sequence if self.vsqx_sequence is not None else data
        self.clock = layout.clock if format in FORMATS else None
        self.targets = {}
        self.parts = {}
        self.track_ids = {row['track_index']: row['track_id'] for row in context['tracks']}
        self.editable_tracks = set()
        self.japanese_tracks = set()
        if format == 'svp':
            for index, track in enumerate(data.get('tracks', [])):
                refs = [track.get('mainRef'), *(track.get('groups') or [])]
                for ref in refs:
                    voice = (ref.get('database') or {}) if isinstance(ref, dict) else {}
                    if (voice.get('languageOverride') or voice.get('language')) in ('japanese', 'ja'):
                        self.japanese_tracks.update(row['track_id'] for row in context['tracks']
                                                    if row['track_index'] == index)
                        break
        self.vpr_words = {}
        self.rows = {row['note_id']: row for row in context['notes']}
        if not self.clock:
            return
        placements = {(track.index, place.key): place for track in layout.tracks if track.writable
                      for place in track.style_placements}
        shared = {}
        if format == 'svp' and self.allow_curve_edits:
            shared = {(track.index, place.key): place for track in layout.tracks for place in track.placements
                      if place.protection and place.protection[0] == 'track.group_shared'}
        part_limits = {}
        self.native_groups = {}
        self.group_rows = {}
        self.track_notes = {}
        for row in context['notes']:
            track = row['track_index']
            self.track_notes.setdefault(track, []).append(row)
            coordinate = track, row.get('group_placement', 'main')
            place = placements.get(coordinate)
            if coordinate in shared:
                place = shared[coordinate]
                self.shared_ids.add(row['note_id'])
            elif place is None or row.get('read_only_reason'):
                continue
            local_index = row['note_index']
            minimum = 0
            absolute_pitch = False
            adapted = format in ADAPTED_FIELDS
            if adapted:
                group_key = track, place.key
                self.group_rows.setdefault(group_key, []).append(row)
                if group_key not in self.native_groups:
                    self.native_groups[group_key] = _adapted_group(
                        native_data, format, place, allow_curve_edits=self.allow_curve_edits)
                group = self.native_groups[group_key]
                path = group.path
                note = group.raw['notes'][local_index]
                fields = ADAPTED_FIELDS[format]
                step = getattr(place, 'step', SV_QUARTER // 480)
                minimum, maximum = group.minimum, group.maximum
            elif format == 'ustx':
                path = ('voice_parts', place.index)
                group = data['voice_parts'][place.index]
                note = group['notes'][local_index]
                fields = {'lyric': 'lyric', 'pitch': 'tone', 'onset': 'position', 'duration': 'duration'}
                step = SV_QUARTER // 480
                # Keep the part and the location of its automation fixed.
                if path not in part_limits:
                    maximum = group.get('duration')
                    actual_end = max((n.end - place.offset) // step for n in place.notes)
                    limit = 2**30 - 1 - max(0, place.offset // step)
                    part_limits[path] = min(limit, maximum) if type(maximum) is int and maximum >= actual_end else actual_end
                maximum = part_limits[path]
                manual_phones = bool(note.get('phoneme_overrides') or note.get('phoneme_expressions'))
                timed = not self.allow_curve_edits and (
                    _nonempty(group.get('curves')) or bool(note.get('phoneme_overrides'))
                )
                pitched = False
            else:
                pitch_offset = int(place.ref.get('pitchOffset', 0) or 0)
                if pitch_offset and not self.allow_curve_edits:
                    continue
                path = (('tracks', track, 'mainGroup') if place.library_index is None
                        else ('library', place.library_index))
                group = place.group
                note = group['notes'][local_index]
                fields = {'lyric': 'lyrics', 'pitch': 'pitch', 'onset': 'onset', 'duration': 'duration'}
                step = 1
                maximum = min(2**52 - 1, 2**52 - 1 - place.offset)
                begin, end = place.ref.get('blickAbsoluteBegin', 0), place.ref.get('blickAbsoluteEnd', -1)
                # Layout already protects any clip that cuts off a note. A clip
                # can store boundaries even when its entire score is visible.
                if begin != 0 or end != -1:
                    minimum = max(0, begin - place.offset)
                    if end != -1:
                        maximum = min(maximum, end - place.offset)
                manual_phones = bool(note.get('phonemes'))
                attributes = note.get('attributes') or {}
                timed = not self.allow_curve_edits and (
                    _nonempty(group.get('parameters')) or bool(note.get('retakes'))
                    or bool(note.get('phonemes'))
                    or (isinstance(attributes, dict) and bool(attributes.get('dur')))
                )
                params = group.get('parameters') or {}
                absolute_pitch = not self.allow_curve_edits and (
                    _nonempty(group.get('pitchControls'))
                    or bool(note.get('pitchControls') or note.get('retakes'))
                )
                pitched = absolute_pitch or (not self.allow_curve_edits and _nonempty(params.get('pitchDelta')))
                timed = timed or pitched
            if format != 'svp':
                pitch_offset = 0
            raw_group = group.raw if adapted else group
            self.parts.setdefault((track, place.key), (place, path, step, minimum, maximum, raw_group))
            old = {key: note.get(raw, '' if key == 'lyric' else None) for key, raw in fields.items()}
            if format == 'ufdata':
                old['duration'] -= old['onset']
            if (type(old['onset']) is not int or old['onset'] < 0
                    or type(old['duration']) is not int or old['duration'] <= 0
                    or type(old['pitch']) is not int or not 0 <= old['pitch'] <= 127
                    or not isinstance(old['lyric'], str)):
                continue
            if pitch_offset:
                display_pitch = old['pitch'] + pitch_offset
                if not 0 <= display_pitch <= 127:
                    continue
                old['pitch'] = display_pitch
            floor, language, slots, linked = 1, None, 0, ()
            if adapted:
                lyric_reason, timed, pitched, floor, language, slots = _adapted_target(
                    format, group, local_index, old, allow_curve_edits=self.allow_curve_edits)
                if format == 'ufdata' and not self.allow_curve_edits:
                    minimum, maximum, curve_overlaps = group.pitch_window(old['onset'], old['onset']+old['duration'])
                    timed = timed or curve_overlaps
                    pitched = group.pitch_absolute and curve_overlaps
                if _special_lyric(old['lyric']) or not row['singing']:
                    if self.allow_curve_edits and old['lyric'] in ('-', '+', 'br'):
                        pass
                    else:
                        lyric_reason = PHONEMES
                        # Melisma/hold notes carry their own MIDI key. Preserve their
                        # phonemes and timing, while allowing pitch-only corrections in modern edit mode.
                        timed = True
                        if not (self.allow_curve_edits and lyric_continuation(old['lyric']) is not None):
                            pitched = True
                if format in VOCALOID_FORMATS and language == 0:
                    self.japanese_tracks.add(row['track_id'])
                if language == 1 and not lyric_reason:
                    linked = _english_linked_notes(group.raw, local_index)
                if format in VOCALOID_FORMATS and not lyric_reason and not linked and (phones := _trim_phones(note.get('phoneme'))):
                    word = self._word_key(track, language, old['lyric'])
                    self.vpr_words[word] = phones if self.vpr_words.get(word, phones) == phones else None
            else:
                lyric_reason = PHONEMES if (not self.allow_curve_edits and manual_phones) or (
                    _special_lyric(old['lyric'], extended=False)
                    and not (self.allow_curve_edits and old['lyric'] in ('-', '+', 'br'))
                ) else ''
            structural_reason = ''
            if self.policy.respect_explicit_locks and any(note.get(key) for key in HARD_LOCK_KEYS):
                self.locked_ids.add(row['note_id'])
                structural_reason = TIMING
            elif self.policy.respect_explicit_locks and self.policy.legacy_protection and any(
                note.get(key) for key in LOCK_KEYS
            ):
                self.locked_ids.add(row['note_id'])
                structural_reason = TIMING
            if not self.allow_curve_edits and format == 'ustx' and (anchor := note.get('pitch')):
                points = anchor.get('data') if isinstance(anchor, dict) else None
                if (not isinstance(points, list) or anchor.get('snap_first') is False
                        or points and (len(points) != 2 or any(
                            not isinstance(point, dict) or point.get('y') != 0 or point.get('x') != x
                            or point.get('shape', 'io') != 'io' for x, point in zip((-40, 40), points)))):
                    structural_reason = PITCH
            if format in VOCALOID_FORMATS:
                if group.native_bend:
                    structural_reason = PITCH
                elif slots and not self.allow_curve_edits:
                    structural_reason = TIMING
            if (_special_lyric(old['lyric']) or not row['singing']) and not (
                self.allow_curve_edits and old['lyric'] in ('-', '+', 'br')
            ):
                structural_reason = PHONEMES
            if not self.allow_curve_edits and (not adapted or format == 'acep') and local_index + 1 < len(raw_group['notes']):
                following = raw_group['notes'][local_index + 1]
                lyric = following.get(fields['lyric'])
                if (isinstance(lyric, str) and (lyric_continuation(lyric) is not None or lyric == '/')
                        and following.get(fields['onset']) == old['onset'] + old['duration']):
                    structural_reason = PHONEMES
            fields = {key: (value,) for key, value in fields.items()}
            if row['singing'] and not _special_lyric(old['lyric']):
                consonant_protected = format in ('vpr', 'vprx') and (
                    data['tracks'][track].get('type') != 0 or group.raw.get('aiVoice') or note.get('phonemePositions'))
                detail_fields, detail_values = read_fields(
                    format, note, pitch_protected=absolute_pitch, consonant_protected=consonant_protected)
                fields.update(detail_fields)
                old.update(detail_values)
            phones = note.get('phonemes' if format == 'svp' else 'phoneme')
            if format == 'ustx' and (hint := re.search(r'\[([^\]]+)\]\s*$', old['lyric'])):
                phones = hint[1]
            if row['singing'] and not _special_lyric(old['lyric'], extended=False):
                if format == 'svp' and not (place.ref.get('blickAbsoluteBegin', 0)
                                            or place.ref.get('blickAbsoluteEnd', -1) != -1):
                    fields['pronunciation'] = ('phonemes',)
                elif format == 'ustx' and not manual_phones:
                    fields['pronunciation'] = ('lyric',)
                if 'pronunciation' in fields:
                    old['pronunciation'] = phones.strip() if isinstance(phones, str) else ''
            if self.allow_curve_edits and format in ('svp', 'ustx', 'acep', 'vpr', 'vprx', 'vsqx', 'ufdata'):
                if old['lyric'] in ('-', '+', 'br'):
                    structural_reason = ''
                    if format not in VOCALOID_FORMATS or lyric_reason not in (PHONEMES, VPR_PHONEME, VOCALOID_LINKED_LYRIC):
                        lyric_reason = ''
                elif format in ('svp', 'ustx', 'acep') and row['singing']:
                    structural_reason = lyric_reason = ''
                if format == 'acep' and (old['onset'], old['onset'] + old['duration']) not in group.protected:
                    timed = False
            if self.policy.respect_explicit_locks and note.get('lockedFields'):
                locks = self.field_locks[row['note_id']] = set(note['lockedFields'])
                timed = timed or bool(locks & {'duration', 'onset'})
                pitched = pitched or 'pitch' in locks
                if 'lyric' in locks:
                    lyric_reason = PHONEMES
                structural_reason = TIMING
            if row['note_id'] in self.shared_ids and not self.allow_curve_edits:
                timed = pitched = True
                structural_reason = lyric_reason = 'SHARED_SCOPE_REQUIRED'
            if row['note_id'] in self.locked_ids:
                timed = pitched = True
                structural_reason = lyric_reason = TIMING
            target = Target(
                track, (*path, 'notes', local_index), place.offset, step, minimum, maximum, old, fields,
                lyric_reason, TIMING if timed else '', PITCH if pitched else '',
                phones.strip()[:300] if isinstance(phones, str) else '', floor, language, slots, linked,
                structural_reason, pitch_offset)
            self.targets[row['note_id']] = target
            if not (lyric_reason and timed and pitched) or (DETAILS.keys() | {'pronunciation'}) & fields.keys():
                self.editable_tracks.add(track)
        for rows in self.group_rows.values():
            rows.sort(key=lambda row: row['note_index'])

    @staticmethod
    def _word_key(track, language, lyric):
        text = normalize_english_punctuation(lyric) if language == 1 else lyric
        return track, language, text.strip().casefold()

    def _pronunciations(self, target, lyric):
        from vwa.formats.vpr_adapter import score_phoneme

        phones = []
        if target.linked_notes:
            from vwa.formats.vocaloid_english import pronounce_notes
            tails = [(row['pos'], row['duration'], '-' if row['lyric'] == '/' else row['lyric'])
                     for row in target.linked_notes]
            head = target.old['onset'], target.old['duration']
            before, issues = pronounce_notes([(*head, target.old['lyric']), *tails])
            phones, new_issues = pronounce_notes([(*head, lyric), *tails])
            if issues or new_issues:
                raise ValueError(VOCALOID_LINKED_LYRIC)
            for old, expected, new in zip(target.linked_notes, before[1:], phones[1:]):
                raw = old.get('phoneme')
                if new != raw and (raw != expected or old.get('isProtected') or old.get('phonemePositions')):
                    raise ValueError(VOCALOID_LINKED_LYRIC)
            if before[0] != target.pronunciation and phones[0] != target.pronunciation:
                raise ValueError(VOCALOID_LINKED_LYRIC)
        else:
            word = self._word_key(target.track, target.language, lyric)
            result = self.vpr_words[word] if word in self.vpr_words else score_phoneme(target.language, lyric)
            if not result:
                raise ValueError(VPR_PHONEME)
            phones = [result]
        if target.phoneme_slots and len(phones[0].split()) != target.phoneme_slots:
            raise ValueError(VPR_PHONE_COUNT)
        return phones

    def capabilities(self, identity):
        target = self.targets.get(identity)
        if target is None:
            reason = (self.rows.get(identity, {}).get('read_only_reason') or '此音符的原生配置尚不支持编辑。'
                      if self.format in FORMATS else UNSUPPORTED)
            return {'lyricReason': reason, 'timingReason': reason, 'pitchReason': reason}
        return target.capabilities()

    def validate_lyric(self, identity, value):
        """Check a single replacement using the same policy as candidate generation."""
        target = self.targets.get(identity)
        if target is None:
            raise ValueError('此音符不能修改。')
        text = _lyric(value)
        if text != target.old['lyric']:
            if target.lyric_reason:
                raise ValueError(target.lyric_reason)
            if (self.format in ADAPTED_FIELDS or self.policy.legacy_protection) and _special_lyric(text) and not (
                    self.allow_curve_edits and text in ('-', '+', 'br')):
                raise ValueError(PHONEMES)
            if self.format in VOCALOID_FORMATS:
                self._pronunciations(target, text)
        return text

    def note_details(self, identity, patch):
        target = self.targets.get(identity)
        if target is None:
            return [], ''
        pronunciation = (self._pronunciations(target, patch['lyric'])[0]
                         if self.format in VOCALOID_FORMATS and 'lyric' in patch else target.pronunciation)
        return field_views(target.fields, {**target.old, **patch}), patch.get('pronunciation', pronunciation)

    def _structural_target(self, identity, *, deleting=False):
        if self.format not in STRUCTURAL_FORMATS:
            raise ValueError(UNSUPPORTED)
        target = self.targets.get(identity)
        if target is None:
            raise ValueError('所选音符不能进行结构修改。')
        if identity in self.locked_ids or identity in self.field_locks:
            raise HardBoundaryError('EXPLICIT_LOCK', TIMING, identity)
        lyric_block = '' if (deleting and self.allow_curve_edits) else target.lyric_reason
        if reason := (target.structural_reason or target.timing_reason or target.pitch_reason
                      or lyric_block or (VOCALOID_LINKED_LYRIC if target.linked_notes else '')):
            raise ValueError(reason)
        return target

    def _interval(self, offset, step, onset, duration):
        start = offset + onset * step
        end = start + duration * step
        return {'onset_tick': onset * step, 'duration_tick': duration * step,
                'project_onset_tick': start, 'project_end_tick': end,
                'start_seconds': self.clock.to_seconds(start), 'end_seconds': self.clock.to_seconds(end)}

    def _new_note(self, track, raw_group, onset, duration, pitch, lyric, *, target=None, head_lyric=None, pitch_offset=0):
        if self.format == 'svp':
            from vwa.formats.svp_adapter import score_note
            offset = target.pitch_offset if target is not None else int(pitch_offset or 0)
            native_pitch = pitch - offset
            if not 0 <= native_pitch <= 127:
                raise ValueError('音符音高、位置或时长无效。')
            return score_note(onset, duration, native_pitch, lyric), None
        elif self.format == 'ustx':
            from vwa.formats.ustx_adapter import score_note
        elif self.format == 'acep':
            from vwa.formats.acep_adapter import score_note
        else:
            from vwa.formats.vpr_adapter import score_language, score_note, score_phoneme
            language = target.language if target else score_language(raw_group, {})
            if language is None:
                anchor = (raw_group['notes'][0] if self.format == 'vsqx'
                          else min(raw_group['notes'], key=lambda note: abs(note['pos'] - onset)))
                language = score_language(raw_group, anchor)
            if language is None:
                raise ValueError(VPR_PHONEME)
            head_phones = None
            if lyric == '-':
                phoneme = '-'
                if language == 1:
                    from vwa.formats.vocaloid_english import split_held_phonemes
                    phones = (self._pronunciations(target, head_lyric)[0]
                              if head_lyric != target.old['lyric'] or not target.pronunciation
                              else target.pronunciation)
                    head_phones, phoneme = split_held_phonemes(phones.split())
            else:
                word = self._word_key(track, language, lyric)
                phoneme = self.vpr_words[word] if word in self.vpr_words else score_phoneme(language, lyric)
                if not phoneme:
                    raise ValueError(VPR_PHONEME)
            return score_note(onset, duration, pitch, lyric, language, phoneme), head_phones
        return score_note(onset, duration, pitch, lyric), None

    def _insert_part(self, edit):
        if self.format not in STRUCTURAL_FORMATS:
            raise ValueError(UNSUPPORTED)
        track, key = edit['track_index'], edit.get('part_key')
        candidates = [(part_key, part) for (index, part_key), part in self.parts.items()
                      if index == track and (key is None or part_key == key)]
        if track not in self.editable_tracks or not candidates:
            raise ValueError('请选择可编辑的演唱轨和片段。')

        def covers(candidate):
            _, (place, _, step, minimum, maximum, _) = candidate
            onset = edit['onset'] * step - place.offset
            return minimum * step <= onset and onset + edit['duration'] * step <= maximum * step

        covering = [candidate for candidate in candidates if covers(candidate)]
        if len(covering) > 1:
            # SVP's unbounded main group can coexist with a bounded or visible library group.
            visible = [candidate for candidate in covering if candidate[1][0].notes[0].start
                       <= edit['onset'] * candidate[1][2] < candidate[1][0].notes[-1].end]
            covering = visible or covering
        return next(iter(covering), candidates[0])

    def _plan_insert(self, edit):
        track = edit['track_index']
        if self.policy.legacy_protection and _special_lyric(edit['lyric']):
            raise ValueError(PHONEMES)
        key, (place, path, step, minimum, maximum, raw) = self._insert_part(edit)
        onset, remainder = divmod(edit['onset'] * step - place.offset, step)
        duration, pitch, lyric = (edit[field] for field in ('duration', 'pitch', 'lyric'))
        if not self.allow_curve_edits:
            if self.format in ('ustx', 'acep') and _nonempty(raw.get('curves' if self.format == 'ustx' else 'parameters')):
                raise ValueError(TIMING)
            if self.format in VOCALOID_FORMATS:
                group = self.native_groups[track, key]
                if group.timed or group.native_bend:
                    raise ValueError(PITCH if group.native_bend else TIMING)
            if self.format == 'svp' and (_nonempty(raw.get('parameters')) or _nonempty(raw.get('pitchControls'))):
                raise ValueError(TIMING)
        if self.format in ('ustx', 'vpr') and raw.get('duration') is None:
            maximum = 2**30 - 1 - max(0, place.offset // step)
        elif self.format == 'ustx' and isinstance(raw.get('duration'), int):
            later = [other[0].offset for (t_idx, _), other in self.parts.items()
                     if t_idx == track and other[0].offset > place.offset]
            if not later:
                maximum = 2**30 - 1 - max(0, place.offset // step)
            else:
                maximum = min(2**30 - 1 - max(0, place.offset // step),
                              max(maximum, (min(later) - place.offset) // step))
        interval = self._interval(place.offset, step, onset, duration)
        if remainder or onset < minimum or onset + duration > maximum:
            raise ValueError('插入音符超出片段的可编辑范围。')
        if interval['end_seconds'] - interval['start_seconds'] < self.minimum_seconds - 1e-9:
            raise ValueError('插入音符至少需要 25 毫秒。')
        return path, None, {**interval, 'note_id': edit['insert_id'], 'note_index': len(raw['notes']),
                            'track_id': self.track_ids[track], 'track_index': track,
                            'track_offset_tick': place.offset, 'group_placement': key,
                            'pitch': pitch, 'pitch_known': True, 'lyric': lyric, 'lyric_raw': lyric,
                            'lyric_known': True, 'singing': True}

    def projected(self, rows):
        edits = normalize_edits(rows)
        return self._plan(edits)[0] if edits else self.context

    def _plan(self, edits, *, detached_placements=None):
        if self.format not in FORMATS:
            raise ValueError(UNSUPPORTED)
        if self.allow_curve_edits:
            edits = self._flatten_splits(edits)
        detached_placements = set(detached_placements or ()) | {
            (self.rows[e['note_id']]['track_index'], self.rows[e['note_id']].get('group_placement', 'main'))
            for e in edits
            if 'note_id' in e and e.get('native', {}).get('detach') is True and e['note_id'] in self.rows
        }
        changed, changed_timing = {}, set()
        field_edits, deleted, added, split_phones = [], set(), [], {}
        for edit in edits:
            if edit.get('op') == 'insert':
                addition = self._plan_insert(edit)
                added.append(addition)
                self._register_insert(edit, addition[0], addition[2])
                continue
            identity = edit['note_id']
            target = self.targets.get(identity)
            if target is None:
                raise ValueError('所选音符的身份或原生编辑能力已变化，请重新载入。')
            if identity in self.locked_ids or self.field_locks.get(identity, set()).intersection(edit):
                raise HardBoundaryError('EXPLICIT_LOCK', TIMING, identity)
            if identity in self.shared_ids and edit.keys() - {'note_id', 'native'}:
                placement_key = (self.rows[identity]['track_index'], self.rows[identity].get('group_placement', 'main'))
                if placement_key not in detached_placements:
                    raise HardBoundaryError('SHARED_SCOPE_REQUIRED')
            if edit.get('deleted'):
                self._structural_target(identity, deleting=True)
                deleted.add(identity)
                continue
            if ('lyric' in edit and target.pronunciation and 'pronunciation' not in edit
                    and self.policy.phoneme_policy in ('replace', 'rebind') and edit['lyric'] != target.old['lyric']):
                raise HardBoundaryError('PHONEME_REBIND_REQUIRED', PHONEMES, identity)
            local = dict(target.old)
            native_fields = edit.get('native', {}).get('patch', {})
            for key in ('onset', 'duration', 'lyric', 'pitch'):
                if key in native_fields:
                    local[key] = native_fields[key] + target.pitch_offset if key == 'pitch' else native_fields[key]
            patch = {key: value for key, value in edit.items() if key not in ('split', 'curve_offset', 'native')}
            for field in edit.keys() & FIELDS:
                if field in local and edit[field] == local[field]:
                    continue
                if field == 'lyric':
                    self.validate_lyric(identity, edit[field])
                elif problem := target.reason(field):
                    raise ValueError(problem)
                if field in DETAILS and integer_field(field, target.fields[field]) and type(edit[field]) is not int:
                    raise ValueError('此音符参数需要整数。')
                local[field] = edit[field]
            if not 0 <= local['pitch'] - target.pitch_offset <= 127:
                raise ValueError('音符音高、位置或时长无效。')
            if edit.keys() & {'vibrato_in', 'vibrato_out'} and local.get('vibrato_in', 0) + local.get('vibrato_out', 0) > 100:
                raise ValueError('颤音渐入与渐出的比例之和不能超过 100%。')
            onset, duration = local['onset'], local['duration']
            if onset != target.old['onset'] or duration != target.old['duration']:
                if onset < target.minimum or onset + duration > target.maximum:
                    raise ValueError('音符超出原片段或原生曲线之间的可编辑范围。')
                if duration < target.minimum_duration:
                    raise ValueError('音符过短，会截断原有音素位置。')
                changed_timing.add(identity)
            row = self.rows[identity]
            if split := edit.get('split'):
                if self.policy.legacy_protection and split.get('lyric') in ('+', 'br'):
                    raise ValueError(PHONEMES)
                self._structural_target(identity)
                second = split['onset']
                first_duration, second_duration = second - onset, onset + duration - second
                first_interval = self._interval(target.offset, target.step, onset, first_duration)
                second_interval = self._interval(target.offset, target.step, second, second_duration)
                if (min(first_duration, second_duration) < target.minimum_duration
                        or any(interval['end_seconds'] - interval['start_seconds'] < self.minimum_seconds - 1e-9
                               for interval in (first_interval, second_interval))):
                    raise ValueError('拆分后的每个音符至少需要 25 毫秒，并须保留原有最短时长。')
                pitch, lyric = split.get('pitch', local['pitch']), split.get('lyric', '-')
                key = target.track, row.get('group_placement', 'main')
                path = target.path[:-2]
                native, head = self._new_note(target.track, self.parts[key][-1], second, second_duration,
                                              pitch, lyric, target=target, head_lyric=local['lyric'])
                if head is not None:
                    split_phones[identity] = head
                # Split children stay stable across draft reload and Undo/Redo.
                child = _split_identity(identity, second)
                child_row = {**row, **second_interval, 'note_id': child, 'pitch': pitch,
                             'lyric': lyric, 'lyric_raw': lyric, 'lyric_known': True}
                added.append((path, native, child_row))
                self.targets[child] = replace(target, old={**target.old, 'onset': second,
                                                           'duration': second_duration, 'pitch': pitch, 'lyric': lyric})
                self.rows[child] = child_row
                duration = patch['duration'] = first_duration
                changed_timing.add(identity)
            field_edits.append(patch)
            interval = self._interval(target.offset, target.step, onset, duration)
            if 'project_end_tick' not in row:
                del interval['project_end_tick']
            lyric = ({'lyric': local['lyric'], 'lyric_raw': local['lyric'], 'lyric_known': True}
                     if local['lyric'] != target.old['lyric'] else {})
            changed[identity] = {**row, **lyric, **interval, 'pitch': local['pitch']}
        if not self.allow_curve_edits:
            for group in {(self.rows[i]['track_index'], self.rows[i].get('group_placement', 'main'))
                          for i in changed_timing} & self.group_rows.keys():
                # Preserve native note order and stable IDs in legacy mode.
                rows = [row for row in self.group_rows[group] if row['note_id'] not in deleted]
                for a, b in zip(rows, rows[1:]):
                    ai, bi = a['note_id'], b['note_id']
                    if ((ai in changed_timing or bi in changed_timing)
                            and a['project_onset_tick'] <= b['project_onset_tick']
                            and changed.get(ai, a)['project_onset_tick'] > changed.get(bi, b)['project_onset_tick']):
                        raise ValueError('音符不能移到同片段的相邻音符之外。')
        deleted_tracks = {self.targets[identity].track for identity in deleted}
        affected = {self.targets[identity].track for identity in changed_timing} | deleted_tracks
        additions = {}
        for _, _, row in added:
            additions.setdefault(row['track_index'], []).append(row)
            changed_timing.add(row['note_id'])
        field_edits_by_id = {p['note_id']: p for p in field_edits if 'note_id' in p}

        def _trim_note(note_row, new_start_tick, new_end_tick):
            nid = note_row['note_id']
            nt = self.targets.get(nid)
            if (nt is None or nid in self.locked_ids or nid in self.field_locks
                    or nt.reason('onset') or nt.reason('duration')):
                return None
            new_onset_u = (new_start_tick - nt.offset) // nt.step
            new_dur_u = (new_end_tick - new_start_tick) // nt.step
            if new_onset_u < nt.minimum or new_onset_u + new_dur_u > nt.maximum or new_dur_u < nt.minimum_duration:
                return None
            iv = self._interval(nt.offset, nt.step, new_onset_u, new_dur_u)
            if 'project_end_tick' not in note_row:
                del iv['project_end_tick']
            updated = {**note_row, **iv}
            changed[nid] = updated
            if nid in field_edits_by_id:
                field_edits_by_id[nid]['onset'] = new_onset_u
                field_edits_by_id[nid]['duration'] = new_dur_u
            else:
                patch_row = {'note_id': nid, 'onset': new_onset_u, 'duration': new_dur_u}
                field_edits.append(patch_row)
                field_edits_by_id[nid] = patch_row
            return updated

        for track in affected | additions.keys():
            ordered = sorted([*(changed.get(row['note_id'], row) for row in self.track_notes[track]
                                if row['note_id'] not in deleted), *additions.get(track, ())],
                             key=lambda row: (row['start_seconds'], row['end_seconds']))
            if (not self.allow_curve_edits and track in deleted_tracks
                    and not any(note['singing'] and not _special_lyric(note['lyric'] or '') for note in ordered)):
                raise ValueError('每条演唱轨必须保留至少一个可演唱的音符。')
            furthest = touched_end = -math.inf
            prev_row = None
            for idx_o, note in enumerate(ordered):
                start, end = note['start_seconds'], note['end_seconds']
                touched = note['note_id'] in changed_timing
                if start < (furthest if touched else touched_end):
                    if self.allow_curve_edits and prev_row is not None:
                        prev_start = prev_row['project_onset_tick']
                        cur_start = note['project_onset_tick']
                        cur_end = cur_start + note['duration_tick']
                        prev_end = prev_start + prev_row['duration_tick']
                        trimmed = None
                        if prev_start < cur_start:
                            trimmed = _trim_note(prev_row, prev_start, cur_start)
                            if trimmed is not None:
                                ordered[idx_o - 1] = trimmed
                                furthest = trimmed['end_seconds']
                                if prev_row['note_id'] in changed_timing:
                                    touched_end = trimmed['end_seconds']
                        if trimmed is None and prev_end < cur_end:
                            trimmed = _trim_note(note, prev_end, cur_end)
                            if trimmed is not None:
                                note = ordered[idx_o] = trimmed
                                start, end = note['start_seconds'], note['end_seconds']
                        if trimmed is None:
                            raise ValueError('改动会使同轨音符重叠，已保留原位置。')
                    else:
                        raise ValueError('改动会使同轨音符重叠，已保留原位置。')
                furthest = max(furthest, end)
                if touched:
                    touched_end = max(touched_end, end)
                prev_row = note
        notes = [changed.get(row['note_id'], row) for row in self.context['notes'] if row['note_id'] not in deleted]
        tracks = self.context['tracks']
        if deleted or added:
            notes.extend(row for _, _, row in added)
            notes.sort(key=lambda row: (row['track_index'], row['project_onset_tick'], row['note_index']))
            counts = {index: len(additions.get(index, ())) for index in deleted_tracks | additions.keys()}
            for identity in deleted:
                counts[self.targets[identity].track] -= 1
            tracks = [{**row, **{name: row[name] + counts.get(row['track_index'], 0)
                                 for name in ('note_count_raw', 'note_count_parsed')}} for row in tracks]
        for index, (path, native, row) in enumerate(added):
            if native is None:
                track = row['track_index']
                place, _, step, _, _, raw = self.parts[track, row['group_placement']]
                source_edit = next(edit for edit in edits if edit.get('insert_id') == row['note_id'])
                source_target = self.targets.get(source_edit.get('source_note_id'))
                place_pitch_offset = int(place.ref.get('pitchOffset', 0) or 0) if self.format == 'svp' else 0
                native, _ = self._new_note(track, raw, row['onset_tick'] // step, row['duration_tick'] // step,
                                           row['pitch'], row['lyric'], target=source_target,
                                           head_lyric=source_target.old['lyric'] if source_target else None,
                                           pitch_offset=place_pitch_offset)
                added[index] = path, native, row
        return {**self.context, 'notes': notes, 'tracks': tracks}, field_edits, deleted, added, split_phones

    def update(self, rows, identity, changes):
        return self.update_many(rows, {identity: changes})

    def update_many(self, rows, changes_by_note):
        rows = self._flatten_splits(rows) if self.allow_curve_edits else rows
        other = {row.get('note_id', row.get('insert_id')): dict(row) for row in rows}
        for identity, changes in changes_by_note.items():
            target = self.targets.get(identity)
            if target is None:
                raise ValueError('此音符不能修改。')
            if other.get(identity, {}).get('op') == 'insert':
                edit = {**other[identity], **changes}
                if 'onset' in changes:
                    edit['onset'] = (target.offset + changes['onset'] * target.step) // target.step
                other[identity] = edit
                continue
            edit = {**other.pop(identity, {'note_id': identity}), **changes}
            edit = {key: value for key, value in edit.items()
                    if key == 'note_id' or value != target.old.get(key, 0 if key == 'curve_offset' else None)}
            if len(edit) > 1:
                other[identity] = edit
        return normalize_edits(list(other.values()))

    def _register_insert(self, edit, path, row):
        template = self.targets.get(edit.get('source_note_id')) or next(
            (t for t in self.targets.values() if t.path[:-2] == path), None)
        if template:
            self.targets[row['note_id']] = replace(template,
                old={**template.old, 'onset': row['onset_tick'] // template.step,
                     'duration': row['duration_tick'] // template.step, 'pitch': row['pitch'], 'lyric': row['lyric']},
                lyric_reason='', timing_reason='', pitch_reason='', structural_reason='')
            self.rows[row['note_id']] = row

    def _flatten_splits(self, rows):
        """Persist split children as source-bound inserts before the next edit."""
        result = []
        for row in rows:
            if 'split' not in row:
                result.append(row)
                continue
            identity = row.get('note_id', row.get('insert_id'))
            if identity not in self.targets and row.get('op') == 'insert':
                addition = self._plan_insert(row)
                self._register_insert(row, addition[0], addition[2])
            target = self.targets.get(identity)
            if target is None:
                raise ValueError('所选音符的身份或原生编辑能力已变化，请重新载入。')
            split = row['split']
            if identity in self.locked_ids or identity in self.field_locks:
                raise HardBoundaryError('EXPLICIT_LOCK', TIMING, identity)
            start = row.get('onset', target.old['onset'])
            if row.get('op') == 'insert':
                start -= target.offset // target.step
            end = start + row.get('duration', target.old['duration'])
            cut = split['onset']
            source = row.get('source_note_id', identity)
            shift = row.get('curve_offset', start - target.old['onset']
                            if row.get('duration', target.old['duration']) == target.old['duration'] else 0)
            source_start = row.get('source_onset', target.old['onset'])
            source_end = source_start + row.get('source_duration', target.old['duration'])
            source_end = min([source_end, *(r['source_onset'] for r in rows
                                           if r.get('source_note_id') == source
                                           and r['source_onset'] > source_start)])
            source_cut = min(source_end, cut - shift)
            head = {k: v for k, v in row.items() if k != 'split'}
            head['duration'] = cut - start
            head['curve_offset'] = shift
            if 'source_duration' in head:
                head['source_duration'] = source_cut - source_start
            child = {'op': 'insert', 'insert_id': _split_identity(identity, cut), 'track_index': target.track,
                     'part_key': str(self.rows[identity].get('group_placement', 'main')),
                     'onset': (target.offset + cut * target.step) // target.step, 'duration': end - cut,
                     'pitch': split.get('pitch', row.get('pitch', target.old['pitch'])),
                     'lyric': split.get('lyric', '-'), 'source_note_id': source,
                     'source_onset': source_cut, 'source_duration': source_end - source_cut,
                     'curve_offset': shift}
            result.extend((head, child))
        return result

    def gesture(self, identity, current, action, seconds, pitch, horizontal):
        target = self.targets.get(identity)
        if target is None or not math.isfinite(seconds) or type(pitch) is not int or not 0 <= pitch <= 127:
            raise ValueError('音符位置无效。')
        start = current.get('onset', target.old['onset'])
        duration = current.get('duration', target.old['duration'])
        if action == 'move' and not horizontal:
            return {'pitch': pitch}
        position = round((self.clock.to_position(seconds) - target.offset) / target.step)
        if action == 'move':
            start = max(target.minimum, min(target.maximum - duration, position))
            return {'onset': start, 'pitch': pitch}
        if action == 'resize':
            return {'duration': max(target.minimum_duration, min(target.maximum, position) - start)}
        if action == 'resize_left':
            end = start + duration
            new_start = max(target.minimum, min(end - target.minimum_duration, position))
            return {'onset': new_start, 'duration': end - new_start}
        raise ValueError('未知音符操作。')

    def geometry(self, identity, patch, changes):
        target = self.targets[identity]
        note = {**target.old, **patch, **changes}
        if patch.get('split') and 'duration' not in changes:
            note['duration'] = patch['split']['onset'] - note['onset']
        first = target.offset + note['onset'] * target.step
        return {'start': self.clock.to_seconds(first),
                'end': self.clock.to_seconds(first + note['duration'] * target.step), 'pitch': note['pitch']}

    def gesture_selection(self, patches, selected, primary, action, seconds, pitch, horizontal,
                          push_neighbors=False, *, edits=None):
        """Resolve a gesture once, in native units, for both the ghost and commit."""
        selected = tuple(selected)
        context = self.projected(list(edits if edits is not None else patches.values()))
        current_rows = {row['note_id']: row for row in context['notes']}
        edit_rows = {row.get('note_id', row.get('insert_id')): row for row in
                     (self._flatten_splits(edits) if edits is not None and self.allow_curve_edits else patches.values())}
        # Split heads use their visible duration, rather than the unsplit baseline.
        effective = dict(patches)
        for identity in selected:
            target = self.targets.get(identity)
            row = current_rows.get(identity)
            if target is None or row is None:
                raise ValueError('选区内有受保护的音符。')
            effective[identity] = {**patches.get(identity, {}),
                                   'onset': row['onset_tick'] // target.step,
                                   'duration': row['duration_tick'] // target.step,
                                   'pitch': row['pitch'],
                                   **({'curve_offset': edit_rows[identity]['curve_offset']}
                                      if 'curve_offset' in edit_rows.get(identity, {}) else {})}
        patches = effective
        patch = patches.get(primary, {})
        changes = self.gesture(primary, patch, action, seconds, pitch, horizontal)
        anchor = self.targets[primary]
        original = {**anchor.old, **patch}
        delta = {name: (value - original[name]) * (anchor.step if name != 'pitch' else 1)
                 for name, value in changes.items() if value != original[name]}
        # All notes share one delta. Intersect every part and neighbor constraint
        # before applying it, keeping vertical movement independent of timing.
        lower, upper = -math.inf, math.inf
        pitch_lower, pitch_upper = -127, 127
        neighbor = None
        selected_set = set(selected)
        for identity in selected:
            target = self.targets.get(identity)
            if target is None:
                raise ValueError('所选音符的身份或原生编辑能力已变化，请重新载入。')
            row = current_rows[identity]
            start = row['project_onset_tick']
            end = start + row['duration_tick']
            before, after = target.offset + target.minimum * target.step, target.offset + target.maximum * target.step
            previous = following = None
            for other in context['notes']:
                if (other['track_index'] != target.track or other['note_id'] == identity
                        or action == 'move' and other['note_id'] in selected_set):
                    continue
                a, b = other['project_onset_tick'], other['project_onset_tick'] + other['duration_tick']
                if b <= start and b >= before:
                    before, previous = b, other
                if a >= end and a <= after:
                    after, following = a, other
            if self.allow_curve_edits and action == 'move':
                # Allow moving freely across adjacent notes; overlaps are auto-trimmed below.
                part_min = target.offset + target.minimum * target.step
                part_max = target.offset + target.maximum * target.step
                lower, upper = max(lower, part_min - start), min(upper, part_max - end)
            else:
                if (push_neighbors or self.allow_curve_edits) and len(selected) == 1 and action in ('resize', 'resize_left'):
                    peer = following if action == 'resize' else previous
                    peer_target = self.targets.get(peer['note_id']) if peer else None
                    if (peer_target and peer_target.path[:-2] == target.path[:-2]
                            and not peer_target.timing_reason and not peer_target.structural_reason
                            and peer['note_id'] not in self.locked_ids and peer['note_id'] not in self.field_locks):
                        a = peer['project_onset_tick']
                        b = a + peer['duration_tick']
                        # A pushed neighbor keeps its existing length if already shorter than the gesture floor.
                        reserve = min(MIN_STRUCTURAL_SECONDS, self.clock.to_seconds(b) - self.clock.to_seconds(a))
                        if action == 'resize':
                            floor = math.floor((self.clock.to_position(self.clock.to_seconds(b) - reserve)
                                               - peer_target.offset) / peer_target.step)
                            after = min(target.offset + target.maximum * target.step,
                                        peer_target.offset + min(floor, (b - peer_target.offset) // peer_target.step
                                                                - peer_target.minimum_duration) * peer_target.step)
                        else:
                            floor = math.ceil((self.clock.to_position(self.clock.to_seconds(a) + reserve)
                                               - peer_target.offset) / peer_target.step)
                            before = max(target.offset + target.minimum * target.step,
                                         peer_target.offset + max(floor, (a - peer_target.offset) // peer_target.step
                                                                  + peer_target.minimum_duration) * peer_target.step)
                        neighbor = peer, peer_target
                if action == 'move':
                    lower, upper = max(lower, before - start), min(upper, after - end)
                elif action == 'resize':
                    lower = max(lower, target.minimum_duration * target.step - (end - start))
                    upper = min(upper, after - end)
                else:
                    lower = max(lower, before - start)
                    upper = min(upper, end - start - target.minimum_duration * target.step)
            min_pitch = max(0, target.pitch_offset)
            max_pitch = min(127, 127 + target.pitch_offset)
            pitch_lower, pitch_upper = max(pitch_lower, min_pitch - row['pitch']), min(pitch_upper, max_pitch - row['pitch'])
        time_field = 'duration' if action == 'resize' else 'onset'
        if time_field in delta:
            quantum = math.lcm(*(self.targets[i].step for i in selected))
            delta[time_field] = max(math.ceil(lower / quantum),
                                    min(math.floor(upper / quantum), round(delta[time_field] / quantum))) * quantum
            if action == 'resize_left':
                delta['duration'] = -delta[time_field]
        if 'pitch' in delta:
            delta['pitch'] = max(pitch_lower, min(pitch_upper, delta['pitch']))
        result = {}
        for identity in selected:
            target = self.targets.get(identity)
            if target is None:
                raise ValueError('选区内有受保护的音符。')
            current = {**target.old, **patches.get(identity, {})}
            proposed = {name: current[name] + round(value / (target.step if name != 'pitch' else 1))
                        for name, value in delta.items()}
            for field in proposed:
                if reason := target.reason(field):
                    raise ValueError(reason)
            geometry = {**current, **proposed}
            if (not 0 <= geometry['pitch'] <= 127 or geometry['onset'] < target.minimum
                    or geometry['onset'] + geometry['duration'] > target.maximum
                    or geometry['duration'] < target.minimum_duration):
                raise ValueError('所选音符无法一起移到此位置或拉伸到此长度。')
            result[identity] = proposed
            if self.allow_curve_edits and (horizontal or action != 'move'):
                previous_offset = current.get('curve_offset', current['onset'] - target.old['onset']
                                              if current['duration'] == target.old['duration'] else 0)
                result[identity]['curve_offset'] = previous_offset + (
                    proposed.get('onset', current['onset']) - current['onset'] if action == 'move' else 0)
        if neighbor:
            peer, target = neighbor
            primary_geometry = self.geometry(primary, patches[primary], result[primary])
            edge = primary_geometry['end' if action == 'resize' else 'start']
            position = round((self.clock.to_position(edge) - target.offset) / target.step)
            a = peer['onset_tick'] // target.step
            b = a + peer['duration_tick'] // target.step
            if action == 'resize' and position > a:
                result[peer['note_id']] = {'onset': position, 'duration': b - position}
            elif action == 'resize_left' and position < b:
                result[peer['note_id']] = {'duration': position - a}
        if self.allow_curve_edits and action == 'move' and 'onset' in delta and delta['onset'] != 0:
            for identity in selected:
                target = self.targets[identity]
                current = {**target.old, **patches.get(identity, {}), **result[identity]}
                ns = target.offset + current['onset'] * target.step
                ne = ns + current['duration'] * target.step
                for other in context['notes']:
                    oid = other['note_id']
                    if other['track_index'] != target.track or oid in selected_set or oid in result:
                        continue
                    oa = other['project_onset_tick']
                    ob = oa + other['duration_tick']
                    if oa >= ne or ob <= ns:
                        continue
                    ot = self.targets.get(oid)
                    if (ot is None or oid in self.locked_ids or oid in self.field_locks
                            or ot.timing_reason):
                        continue
                    oa_u = other['onset_tick'] // ot.step
                    ob_u = oa_u + other['duration_tick'] // ot.step
                    if oa < ns < ob:
                        new_dur_u = (ns - ot.offset) // ot.step - oa_u
                        if new_dur_u >= ot.minimum_duration:
                            result[oid] = {'duration': new_dur_u}
                    elif oa < ne < ob:
                        new_onset_u = (ne - ot.offset) // ot.step
                        new_dur_u = ob_u - new_onset_u
                        if new_dur_u >= ot.minimum_duration:
                            result[oid] = {'onset': new_onset_u, 'duration': new_dur_u}
        return result

    def quantize_selection(self, patches, selected, *, division=16, strength=1.0,
                           target='onset', swing=0.0, edits=None):
        """Quantize selected notes onto the project musical grid without overlap."""
        from .tuning_clock import SV_QUARTER

        if self.format not in FORMATS or self.clock is None:
            raise ValueError(UNSUPPORTED)
        if type(division) is bool or division not in (4, 8, 12, 16, 24, 32, 64):
            raise ValueError('量化网格无效。')
        if (isinstance(strength, bool) or not isinstance(strength, (int, float))
                or not math.isfinite(strength) or not 0.0 <= strength <= 1.0):
            raise ValueError('量化力度必须在 0 到 1 之间。')
        if (isinstance(swing, bool) or not isinstance(swing, (int, float))
                or not math.isfinite(swing) or not -0.5 <= swing <= 0.5):
            raise ValueError('摇摆度必须在 -0.5 到 0.5 之间。')
        if target not in ('onset', 'both', 'end', 'duration'):
            raise ValueError('量化方式无效。')

        selected_order = tuple(dict.fromkeys(selected))
        if not selected_order:
            return {}, {'affected': 0, 'skipped': 0, 'total': 0}

        context = self.projected(list(edits if edits is not None else patches.values()))
        current_rows = {row['note_id']: row for row in context['notes']}
        edit_rows = {
            row.get('note_id', row.get('insert_id')): row
            for row in (self._flatten_splits(edits) if edits is not None and self.allow_curve_edits else patches.values())
        }

        editable_ids = set()
        skipped = 0
        duration_locked = (self.format == 'ufdata')
        for identity in selected_order:
            note_target = self.targets.get(identity)
            row = current_rows.get(identity)
            if (note_target is None or row is None
                    or identity in self.locked_ids or identity in self.field_locks
                    or note_target.reason('onset')
                    or (target in ('both', 'end', 'duration') and (duration_locked or note_target.reason('duration')))):
                skipped += 1
                continue
            editable_ids.add(identity)

        if not editable_ids:
            raise ValueError('所选音符均受保护或不支持时间量化。')

        if strength == 0.0:
            return {}, {'affected': 0, 'skipped': skipped, 'total': len(editable_ids)}

        grid_sv = (4 * SV_QUARTER) // int(division)

        def snap_sv(pos_sv):
            idx = round(pos_sv / grid_sv)
            snapped = (idx + (idx % 2) * swing) * grid_sv
            return round(pos_sv + strength * (snapped - pos_sv))

        tracks_affected = {current_rows[i]['track_index'] for i in editable_ids}
        changes = {}

        for track_index in sorted(tracks_affected):
            track_rows = sorted(
                (row for row in context['notes'] if row['track_index'] == track_index),
                key=lambda r: (r['project_onset_tick'], r['project_onset_tick'] + r['duration_tick'], r.get('note_index', 0)),
            )
            n = len(track_rows)
            # Right-to-left upper bound pass: prevent pushing into fixed neighbors or part ceiling.
            max_end = [0] * n
            next_wall = math.inf
            for idx in range(n - 1, -1, -1):
                row = track_rows[idx]
                nid = row['note_id']
                start_sv = row['project_onset_tick']
                end_sv = start_sv + row['duration_tick']
                if nid not in editable_ids:
                    max_end[idx] = end_sv
                    next_wall = start_sv
                else:
                    nt = self.targets[nid]
                    part_max_sv = nt.offset + nt.maximum * nt.step
                    min_dur_sv = nt.minimum_duration * nt.step
                    ceiling = min(part_max_sv, next_wall) if math.isfinite(next_wall) else part_max_sv
                    max_end[idx] = max(end_sv, ceiling) if ceiling < start_sv + min_dur_sv else ceiling
                    next_wall = max_end[idx] - min_dur_sv

            resolved = [None] * n  # list of (start_sv, end_sv, onset_u, dur_u)
            for idx, row in enumerate(track_rows):
                nid = row['note_id']
                start_sv = row['project_onset_tick']
                dur_sv = row['duration_tick']
                end_sv = start_sv + dur_sv
                if nid not in editable_ids:
                    resolved[idx] = (start_sv, end_sv, None, None)
                    continue

                nt = self.targets[nid]
                step = nt.step
                offset = nt.offset
                min_u = nt.minimum
                max_u = nt.maximum
                min_dur_u = nt.minimum_duration
                cur_onset_u = row['onset_tick'] // step
                cur_dur_u = row['duration_tick'] // step

                if target == 'onset':
                    des_start_sv = snap_sv(start_sv)
                    des_end_sv = des_start_sv + dur_sv
                elif target == 'both':
                    des_start_sv = snap_sv(start_sv)
                    des_end_sv = max(des_start_sv + min_dur_u * step, snap_sv(end_sv))
                elif target == 'end':
                    des_start_sv = start_sv
                    des_end_sv = max(start_sv + min_dur_u * step, snap_sv(end_sv))
                else:  # duration
                    des_start_sv = start_sv
                    des_dur_sv = max(min_dur_u * step, snap_sv(dur_sv))
                    des_end_sv = start_sv + des_dur_sv

                # Lower bound from previous note on this track.
                part_min_sv = offset + min_u * step
                prev_end_sv = resolved[idx - 1][1] if idx > 0 else part_min_sv
                ceil_sv = min(max_end[idx], offset + max_u * step)
                latest_start_sv = ceil_sv - min_dur_u * step

                prop_start_sv = max(part_min_sv, min(latest_start_sv, des_start_sv))
                if prop_start_sv < prev_end_sv:
                    # Try gently trimming previous selected note if it owns the overlapping tail.
                    prev_row = track_rows[idx - 1]
                    prev_id = prev_row['note_id']
                    if prev_id in editable_ids and not duration_locked and not self.targets[prev_id].reason('duration'):
                        pt = self.targets[prev_id]
                        p_start_sv, _, p_onset_u, _ = resolved[idx - 1]
                        trimmed_end_u = math.floor((prop_start_sv - pt.offset) / pt.step)
                        trimmed_dur_u = trimmed_end_u - p_onset_u
                        if trimmed_dur_u >= pt.minimum_duration:
                            new_prev_end_sv = pt.offset + trimmed_end_u * pt.step
                            resolved[idx - 1] = (p_start_sv, new_prev_end_sv, p_onset_u, trimmed_dur_u)
                            prev_end_sv = new_prev_end_sv
                    if prop_start_sv < prev_end_sv:
                        prop_start_sv = prev_end_sv

                # Convert start to native units while guaranteeing >= prev_end_sv and <= latest_start_sv.
                min_onset_u = max(min_u, math.ceil((prev_end_sv - offset) / step))
                max_onset_u = min(max_u - min_dur_u, math.floor((ceil_sv - offset) / step) - min_dur_u)
                if max_onset_u < min_onset_u:
                    # Crowded immutable span: keep original position safely.
                    resolved[idx] = (start_sv, end_sv, cur_onset_u, cur_dur_u)
                    continue

                onset_u = max(min_onset_u, min(max_onset_u, round((prop_start_sv - offset) / step)))
                final_start_sv = offset + onset_u * step

                if target == 'onset':
                    des_end_sv = final_start_sv + dur_sv
                max_end_u = min(max_u, math.floor((ceil_sv - offset) / step))
                if duration_locked:
                    dur_u = cur_dur_u
                    if onset_u + dur_u > max_end_u:
                        onset_u = max(min_onset_u, max_end_u - dur_u)
                        final_start_sv = offset + onset_u * step
                    if onset_u + dur_u > max_end_u or onset_u < min_onset_u:
                        resolved[idx] = (start_sv, end_sv, cur_onset_u, cur_dur_u)
                        continue
                else:
                    end_u = max(onset_u + min_dur_u, min(max_end_u, round((des_end_sv - offset) / step)))
                    dur_u = end_u - onset_u

                final_end_sv = offset + (onset_u + dur_u) * step
                resolved[idx] = (final_start_sv, final_end_sv, onset_u, dur_u)

            for idx, row in enumerate(track_rows):
                nid = row['note_id']
                if nid not in editable_ids:
                    continue
                _, _, onset_u, dur_u = resolved[idx]
                nt = self.targets[nid]
                cur_onset_u = row['onset_tick'] // nt.step
                cur_dur_u = row['duration_tick'] // nt.step
                if onset_u == cur_onset_u and dur_u == cur_dur_u:
                    continue
                proposed = {}
                if onset_u != cur_onset_u:
                    proposed['onset'] = onset_u
                if dur_u != cur_dur_u and not duration_locked:
                    proposed['duration'] = dur_u
                if self.allow_curve_edits:
                    base_patch = edit_rows.get(nid, {})
                    current = {**nt.old, **patches.get(nid, {}),
                               'onset': cur_onset_u, 'duration': cur_dur_u,
                               **({'curve_offset': base_patch['curve_offset']} if 'curve_offset' in base_patch else {})}
                    previous_offset = current.get(
                        'curve_offset',
                        current['onset'] - nt.old['onset'] if current['duration'] == nt.old['duration'] else 0,
                    )
                    proposed['curve_offset'] = previous_offset + (
                        onset_u - cur_onset_u if dur_u == cur_dur_u else 0
                    )
                changes[nid] = proposed

        return changes, {'affected': len(changes), 'skipped': skipped, 'total': len(editable_ids)}

    def materialize(self, data, rows):
        edits = normalize_edits(rows)
        if self.allow_curve_edits:
            edits = normalize_edits(self._flatten_splits(edits))
        detached_placements = {
            (self.rows[e['note_id']]['track_index'], self.rows[e['note_id']].get('group_placement', 'main'))
            for e in edits
            if 'note_id' in e and e.get('native', {}).get('detach') is True and e['note_id'] in self.rows
        }
        native_edits = [row for row in edits if 'native' in row]
        if native_edits:
            from .desktop_score import apply_native
            data = apply_native(self, data, edits)
            edits = [{key: value for key, value in row.items() if key != 'native'} for row in edits]
            edits = [row for row in edits if len(row) > 1]
        output = deepcopy(self.vsqx_sequence if self.vsqx_sequence is not None else data)
        details = [dict(note_id=row['note_id'], track_index=self.targets[row['note_id']].track,
                        operation='native', fields=row['native']) for row in native_edits]
        if not edits:
            return deepcopy(data), details
        projected, field_edits, deleted, added, split_phones = self._plan(edits, detached_placements=detached_placements)
        if self.allow_curve_edits:
            self._follow_curves(output, projected, edits)
        from .desktop_score import current_path

        def _resolved_path(identity):
            return current_path(self, identity, output) if identity in self.shared_ids else self.targets[identity].path

        reordered_parts = set()
        for edit in field_edits:
            target = self.targets[edit['note_id']]
            resolved = _resolved_path(edit['note_id'])
            native = _native(output, resolved)
            changed = {}
            derived = {}
            for field, value in sorted(edit.items()):
                if field == 'note_id' or value == target.old[field]:
                    continue
                if self.format == 'ustx' and (field == 'pronunciation'
                        or (field == 'lyric' and target.old.get('pronunciation') and 'pronunciation' not in edit)):
                    if field == 'pronunciation':
                        lyric, hint = native['lyric'], value
                    else:
                        lyric, hint = value, target.old['pronunciation']
                    lyric = re.sub(r'\s*\[[^\]]+\]\s*$', '', lyric).rstrip()
                    native['lyric'] = f'{lyric} [{hint}]' if hint else lyric
                elif not (self.format == 'ufdata' and field == 'duration'):
                    path = target.fields[field]
                    write_val = value - target.pitch_offset if (field == 'pitch' and target.pitch_offset) else value
                    _native(native, path[:-1])[path[-1]] = write_val
                changed[field] = {'before': target.old[field], 'after': value}
            if changed:
                if changed.keys() & {'onset', 'duration'}:
                    reordered_parts.add(resolved[:-2])
                if self.policy.phoneme_policy == 'regenerate' and self.format == 'svp' and 'lyric' in changed and 'pronunciation' not in changed and native.get('phonemes'):
                    derived['phonemes'] = {'before': native['phonemes'], 'after': ''}
                    native['phonemes'] = ''
                elif self.policy.phoneme_policy == 'regenerate' and self.format == 'ustx' and 'lyric' in changed and native.get('phoneme_overrides'):
                    derived['phoneme_overrides'] = {'before': native['phoneme_overrides'], 'after': []}
                    native['phoneme_overrides'] = []
                if self.format == 'ufdata' and changed.keys() & {'onset', 'duration'}:
                    end = edit.get('onset', target.old['onset']) + edit.get('duration', target.old['duration'])
                    derived['tickOff'] = {'before': native['tickOff'], 'after': end}
                    native['tickOff'] = end
                elif self.format in VOCALOID_FORMATS and 'lyric' in changed:
                    phones, *tails = self._pronunciations(target, edit['lyric'])
                    if phones != native.get('phoneme'):
                        derived['phoneme'] = {'before': native.get('phoneme'), 'after': phones}
                        native['phoneme'] = phones
                    for offset, value in enumerate(tails, start=1):
                        index = resolved[-1] + offset
                        peer = _native(output, (*resolved[:-1], index))
                        previous = peer.get('phoneme')
                        if previous != value:
                            derived.setdefault('continuation_phonemes', []).append({
                                'note_index': index, 'before': previous, 'after': value})
                            peer['phoneme'] = value
            if target_id := split_phones.get(edit['note_id']):
                if native['phoneme'] != target_id:
                    current = derived.get('phoneme', {}).get('before', native['phoneme'])
                    native['phoneme'] = target_id
                    derived['phoneme'] = {'before': current, 'after': target_id}
            if changed or derived:
                details.append({'note_id': edit['note_id'], 'track_index': target.track, 'fields': changed,
                                **({'native_fields': derived} if derived else {})})
        removed_by_part, added_by_part = {}, {}
        for identity in sorted(deleted):
            target = self.targets.get(identity)
            if target is None:
                raise ValueError('所选音符的身份或原生编辑能力已变化，请重新载入。')
            resolved = _resolved_path(identity)
            removed_by_part.setdefault(resolved[:-2], set()).add(resolved[-1])
            details.append({'note_id': identity, 'track_index': target.track, 'operation': 'delete'})
        for path, native, row in added:
            if row['note_id'] in self.shared_ids:
                path = _resolved_path(row['note_id'])[:-2]
            added_by_part.setdefault(path, []).append((None, native))
            details.append({'note_id': row['note_id'], 'track_index': row['track_index'],
                            'operation': 'insert' if row['note_id'].startswith('ins_') else 'split'})
        note_origins = {}
        onset_key = {'svp': 'onset', 'ustx': 'position', 'ufdata': 'tickOn'}.get(self.format, 'pos')
        for path in sorted(removed_by_part.keys() | added_by_part.keys() | reordered_parts):
            group = _native(output, path)
            remaining = [(index, note) for index, note in enumerate(group['notes'])
                         if index not in removed_by_part.get(path, ())]
            ordered = sorted([*remaining, *added_by_part.get(path, ())], key=lambda entry: entry[1][onset_key])
            group['notes'] = [note for _, note in ordered]
            if self.format == 'ustx' and isinstance(group.get('duration'), int) and group['notes']:
                tail_end = max(n['position'] + n['duration'] for n in group['notes'])
                if tail_end > group['duration']:
                    group['duration'] = tail_end
            elif self.format in ('vpr', 'vprx') and isinstance(group.get('duration'), int) and group['notes']:
                tail_end = max(n['pos'] + n['duration'] for n in group['notes'])
                if tail_end > group['duration']:
                    group['duration'] = tail_end
            if self.vsqx_sequence is not None:
                note_origins[path[1], path[3]] = [origin for origin, _ in ordered]
        if self.vsqx_sequence is not None:
            from vwa.formats.vsqx_adapter import merge_sequence, verify_sequence
            edited = output
            output = merge_sequence(data, self.vsqx_sequence, output, note_origins=note_origins)
            verify_sequence(output, edited)
        return output, details

    def _follow_curves(self, output, projected, edits):
        from vwa.tuning.curve_follow import Interval
        from vwa.tuning.note_edit_engine import follow_owned

        from .desktop_score import current_path
        after = {row['note_id']: row for row in projected['notes']}
        mappings = {}
        for edit in edits:
            if edit.get('op') == 'insert':
                if source := edit.get('source_note_id'):
                    target = self.targets[source]
                    row = after[edit['insert_id']]
                    start = row['onset_tick'] // target.step
                    end = start + row['duration_tick'] // target.step
                    group_path = (current_path(self, source, output)[:-2]
                                  if source in self.shared_ids else target.path[:-2])
                    mappings.setdefault(group_path, []).append(Interval(
                        edit['source_onset'], edit['source_onset'] + edit['source_duration'],
                        start, end, row['pitch'] - target.old['pitch'],
                        time_shift=edit.get('curve_offset')))
                continue
            identity = edit['note_id']
            target = self.targets.get(identity)
            if target is None:
                raise ValueError('所选音符的身份或原生编辑能力已变化，请重新载入。')
            old = target.old
            a, b = old['onset'], old['onset'] + old['duration']
            source_end = min([b, *(r['source_onset'] for r in edits if r.get('source_note_id') == identity)])
            new = after.get(identity)
            path = current_path(self, identity, output)[:-2] if identity in self.shared_ids else target.path[:-2]
            rows = mappings.setdefault(path, [])
            if new is None:
                # A merge owns the deleted successor's performance as well.
                owner = next((row for row in projected['notes']
                              if row['track_index'] == target.track
                              and row.get('group_placement', 'main') == self.rows[identity].get('group_placement', 'main')
                              and row['project_onset_tick'] <= target.offset + a * target.step
                              and row['project_onset_tick'] + row['duration_tick'] >= target.offset + b * target.step), None)
                rows.append(Interval(a, b, a, b, owner['pitch'] - old['pitch'] if owner else 0, owner is None))
                continue
            start = new['onset_tick'] // target.step
            end = start + new['duration_tick'] // target.step
            if split := edit.get('split'):
                if self.policy.legacy_protection and split.get('lyric') in ('+', 'br'):
                    raise ValueError(PHONEMES)
                cut = split['onset']
                child = _split_identity(identity, cut)
                tail = after[child]
                rows.extend((Interval(a, a + cut - start, start, end, new['pitch'] - old['pitch']),
                             Interval(a + cut - start, b, cut,
                                      cut + tail['duration_tick'] // target.step, tail['pitch'] - old['pitch'])))
            elif (a, b, old['pitch']) != (start, end, new['pitch']) or edit.get('curve_offset'):
                # An extended merge must not erase its successor's owned slice.
                merged = [self.targets[i['note_id']].old['onset'] for i in edits if i.get('deleted')
                          and self.targets[i['note_id']].path[:-2] == path
                          and b <= self.targets[i['note_id']].old['onset'] < end]
                rows.append(Interval(a, source_end, start, min(merged) if merged else end, new['pitch'] - old['pitch'],
                                     time_shift=edit.get('curve_offset')))
        for path, rows in mappings.items():
            follow_owned(_native(output, path), self.format, rows, self.policy)


def plan_merge_notes(score_edits, first_note_id, second_note_id, existing_edits=()):
    """Extend the first note and delete its immediate successor as one validated draft."""
    first = score_edits._structural_target(first_note_id)
    second = score_edits._structural_target(second_note_id)
    if first_note_id == second_note_id or first.track != second.track or first.path[:-1] != second.path[:-1]:
        raise ValueError('合并需要同一片段内的两个相邻音符。')
    edits = normalize_edits(score_edits._flatten_splits(existing_edits) if score_edits.allow_curve_edits
                            else list(existing_edits))
    patches = {edit.get('note_id'): edit for edit in edits if 'note_id' in edit}
    if any(patches.get(identity, {}).keys() & {'deleted', 'split'} for identity in (first_note_id, second_note_id)):
        raise ValueError('请先撤销这两个音符已有的删除或拆分。')
    context = score_edits.projected(edits)
    part_key = score_edits.rows[first_note_id].get('group_placement', 'main')
    neighbors = [row for row in context['notes'] if row['track_index'] == first.track
                 and row.get('group_placement', 'main') == part_key]
    neighbors.sort(key=lambda row: (row['project_onset_tick'], row['note_index']))
    for left, right in zip(neighbors, neighbors[1:]):
        if (left['note_id'], right['note_id']) == (first_note_id, second_note_id):
            if left['onset_tick'] + left['duration_tick'] > right['onset_tick']:
                break
            duration = (right['onset_tick'] + right['duration_tick'] - left['onset_tick']) // first.step
            inserted = any(edit.get('insert_id') == second_note_id for edit in edits)
            pending = [edit for edit in edits if edit.get('note_id', edit.get('insert_id')) != second_note_id]
            pending = score_edits.update(pending, first_note_id, {'duration': duration})
            merged = normalize_edits(pending if inserted else [*pending, {'note_id': second_note_id, 'deleted': True}])
            score_edits.projected(merged)
            return merged
    raise ValueError('合并需要同一片段内按时间排列且不重叠的两个相邻音符。')
