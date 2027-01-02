"""Native OpenUtau style editing. The style view is never serialized as a project."""

from dataclasses import dataclass, field
import math
import re

from pathlib import Path
from vwa.formats.svp_adapter import Note, Track
from vwa.tuning.tuning_clock import meter_events


USTX_MAX_BYTES = 64 * 1024**2
_USTX_TEXT_FIELDS = frozenset((
    'ustx_version', 'name', 'comment', 'lyric', 'singer', 'phonemizer',
    'phoneme', 'relative_path', 'abbr', 'track_name', 'track_color',
    'output_dir', 'cache_dir', 'renderer', 'resampler', 'wavtool',
))
MAX_BYTES = USTX_MAX_BYTES


def read_ustx_bytes(raw, *, require_version=True):
    """Parse ordinary OpenUtau YAML without aliases, ambiguous keys or YAML 1.1 booleans."""
    import yaml

    fast_loader = getattr(yaml, 'CSafeLoader', None)

    class Loader(fast_loader or yaml.SafeLoader):
        depth = 0

        def compose_node(self, parent, index):
            if self.depth >= 64 or self.check_event(yaml.AliasEvent):
                raise ValueError('USTX 不支持 YAML 别名或过深的嵌套。')
            self.depth += 1
            try:
                return super().compose_node(parent, index)
            finally:
                self.depth -= 1

        def construct_mapping(self, node, deep=False):
            result = {}
            for key_node, value_node in node.value:
                key = self.construct_object(key_node, deep=deep)
                if not isinstance(key, str) or key in result:
                    raise ValueError('USTX 包含非文本或重复的 YAML 键。')
                if (key in _USTX_TEXT_FIELDS and isinstance(value_node, yaml.ScalarNode)
                        and value_node.tag != 'tag:yaml.org,2002:null'):
                    value = value_node.value
                else:
                    value = self.construct_object(value_node, deep=deep)
                result[key] = value
            return result

    Loader.yaml_implicit_resolvers = {
        ch: [rule for rule in rules if rule[0] not in
             ('tag:yaml.org,2002:bool', 'tag:yaml.org,2002:timestamp')]
        for ch, rules in Loader.yaml_implicit_resolvers.items()
    }
    Loader.add_implicit_resolver('tag:yaml.org,2002:bool',
                                 re.compile(r'^(?:true|True|TRUE|false|False|FALSE)$'), list('tTfF'))
    if not 0 < len(raw) <= USTX_MAX_BYTES:
        raise ValueError('USTX 工程为空或超过 64 MiB。')
    try:
        text = raw.decode('utf-8-sig')
        if fast_loader:
            depth = 0
            for event in yaml.parse(text, Loader=fast_loader):
                if isinstance(event, yaml.AliasEvent):
                    raise ValueError('USTX 不支持 YAML 别名。')
                if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                    depth += 1
                    if depth >= 64:
                        raise ValueError('USTX 的 YAML 嵌套过深。')
                elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                    depth -= 1
        data = yaml.load(text, Loader=Loader)
    except (UnicodeError, yaml.YAMLError, TypeError, OverflowError) as error:
        raise ValueError('USTX 工程不是有效的 UTF-8 YAML。') from error
    if not isinstance(data, dict) or (require_version and 'ustx_version' not in data):
        raise ValueError('请选择带版本号的 OpenUtau USTX 工程。')
    return data


def read_ustx(path):
    """Use the same lyric and YAML rules for export verification and tuning."""
    return read_ustx_bytes(Path(path).read_bytes(), require_version=False)


read = read_ustx_bytes


QUARTER = 705600000
RESOLUTION = 480
BLICK = QUARTER // RESOLUTION
VERSIONS = frozenset(f'0.{minor}' for minor in range(6, 11))


def _supported_ustx_version(version):
    """Accept USTX 0.6+ structurally instead of capping at a fixed minor version."""
    if not isinstance(version, str):
        return False
    parts = version.strip().split('.')
    if len(parts) < 2 or not all(p.isdigit() for p in parts[:2]):
        return False
    major, minor = int(parts[0]), int(parts[1])
    return major > 0 or minor >= 6
STYLE_ONLY = 'USTX 支持「保留原表现」下的响度和音高偏差风格编辑。'
CHANNELS = {'dyn': ('loudness', 10, -240, 120), 'pitd': ('pitchDelta', 1, -1200, 1200)}
REFERENCE_CURVES = {
    'tenc': ('tension', 100, -100, 100),
    'brec': ('breathiness', 100, -100, 100),
    'voic': ('voicing', 100, 0, 100),
    'ene': ('energy', 10, -100, 100),
    'velc': ('velocity', 1, 0, 200),
}
CURVE_NEUTRALS = {'voic': 100, 'velc': 100}
MAX_SAMPLES = 750_000
MAX_POINTS = 250_000


def encode(output, raw):
    import yaml

    if raw.removeprefix(b"\xef\xbb\xbf").strip() and output == read(raw):
        return raw
    encoding = 'utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8'
    dumper = getattr(yaml, 'CSafeDumper', yaml.SafeDumper)
    return yaml.dump(output, Dumper=dumper, allow_unicode=True, sort_keys=False, width=100).encode(encoding)


_MERGED_TRACK_COLORS = ('Blue', 'Purple', 'Pink', 'Green', 'Orange', 'Teal')


def rename_default_track(path, title):
    """Replace generic Track1 naming in a single-voice USTX with a clear voice title."""
    target = Path(path)
    label = str(title or '').strip()
    if not label or not target.is_file():
        return False
    raw = target.read_bytes()
    data = read_ustx_bytes(raw, require_version=False)
    tracks = data.get('tracks')
    if not isinstance(tracks, list) or len(tracks) != 1 or not isinstance(tracks[0], dict):
        return False
    current = str(tracks[0].get('track_name') or '').strip()
    if current and current.casefold() != 'track1':
        return False
    tracks[0]['track_name'] = label
    parts = data.get('voice_parts')
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, dict) and str(part.get('name') or '').strip().casefold() in ('', 'track1', target.stem.casefold()):
                part['name'] = label
    target.write_bytes(encode(data, raw))
    return True


def merge_voice_ustx(sources, destination, *, job=None, expected_sha256=None):
    """Merge per-voice USTX files into one multi-track USTX for built-in review/tuning."""
    import copy
    from vwa.app.common import file_hash, preserve_changed_file

    loaded = []
    for title, source in sources:
        src_path = Path(source)
        if not src_path.is_file():
            continue
        loaded.append((str(title or '').strip() or src_path.stem, src_path, read_ustx(src_path)))
    if not loaded:
        return None

    base = copy.deepcopy(loaded[0][2])
    base['name'] = Path(destination).stem
    merged_tracks = []
    merged_parts = []
    for idx, (title, _src_path, doc) in enumerate(loaded):
        src_tracks = _objects(doc, 'tracks')
        src_parts = _objects(doc, 'voice_parts', default=[])
        track_entry = copy.deepcopy(src_tracks[0]) if src_tracks else {
            'phonemizer': 'OpenUtau.Core.DefaultPhonemizer',
            'renderer_settings': {},
            'mute': False,
            'solo': False,
            'volume': 0,
            'pan': 0,
            'track_expressions': [],
            'voice_color_names': [''],
        }
        track_entry['track_name'] = title
        track_entry['track_color'] = _MERGED_TRACK_COLORS[idx % len(_MERGED_TRACK_COLORS)]
        merged_tracks.append(track_entry)
        for part in src_parts:
            cloned = copy.deepcopy(part)
            cloned['track_no'] = idx
            cloned['name'] = title
            merged_parts.append(cloned)
    base['tracks'] = merged_tracks
    base['voice_parts'] = merged_parts
    base['wave_parts'] = []
    Layout(base)

    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    temporary = dest.with_name(dest.name + '.vwa-partial')
    try:
        temporary.write_bytes(encode(base, b''))
        Layout(read_ustx(temporary))
        digest = file_hash(temporary)
        preserved = preserve_changed_file(job or dest.parent, dest, expected_sha256, digest)
        temporary.replace(dest)
    finally:
        temporary.unlink(missing_ok=True)
    return {
        'sha256': digest,
        'tracks': [{'index': i, 'name': title} for i, (title, _, _) in enumerate(loaded)],
        'preserved_copy': preserved,
    }


def _tick(value):
    return type(value) is int and -2**30 < value < 2**30


def _objects(data, key, *, default=None):
    value = data.get(key, default)
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f'USTX 工程的 {key} 列表无效。')
    return value


@dataclass
class Part:
    track_index: int
    index: int
    offset: int
    notes: list[Note] = field(default_factory=list)
    overlap_spans: list[tuple[int, int]] = field(default_factory=list)
    adapted = True

    @property
    def key(self):
        return f'part:{self.index}'

    def style_track(self, track):
        return {'name': track['name'], 'mainRef': {'blickOffset': self.offset},
                'mainGroup': {'notes': [n.data for n in self.notes], 'parameters': {}}}


_JA_ROMAJI_MORA_RE = re.compile(
    r'^(?:[aiueon]|(?:sh|ch|ts|[kgsztdnhbpmyrwjf])y?[aiueo])$'
)


def _ustx_romaji_default_phonemizer_notice(tracks, voice_parts):
    """Detect unbound OpenUtau tracks whose Japanese romaji lyrics may render silent under DefaultPhonemizer."""
    by_track = {}
    for part in voice_parts:
        notes = part.get('notes')
        if isinstance(notes, list):
            by_track.setdefault(part.get('track_no'), []).extend(notes)
    for idx, track in enumerate(tracks):
        if str(track.get('singer') or '').strip():
            continue
        phonemizer = str(track.get('phonemizer') or '').strip()
        if phonemizer and phonemizer != 'OpenUtau.Core.DefaultPhonemizer':
            continue
        lyrics = [
            str(n.get('lyric') or '').strip().lower()
            for n in by_track.get(idx, ())
            if isinstance(n, dict) and str(n.get('lyric') or '').strip() not in ('', '-', '+', 'r', 'br')
        ]
        if len(lyrics) < 6:
            continue
        romaji = [w for w in lyrics if _JA_ROMAJI_MORA_RE.fullmatch(w)]
        distinct_multi = {w for w in romaji if len(w) >= 2}
        if len(romaji) / len(lyrics) >= 0.7 and len(distinct_multi) >= 2:
            return (
                '提示：该 USTX 工程使用罗马音歌词且未指定声库/音素器。'
                '在 OpenUtau 中导入日语平假名声库时，请切换支持罗马音的 Phonemizer，'
                '或在准备页改用“假名（平假名）”导出，否则可能显示正常但渲染静音。'
            )
    return ''


class Layout:
    """Place voice parts on actual tracks. Wave parts never become note targets."""

    step = BLICK

    def __init__(self, data):
        self.version = data['ustx_version']
        tracks = _objects(data, 'tracks')
        voice = _objects(data, 'voice_parts', default=[])
        waves = _objects(data, 'wave_parts', default=[])
        if data.get('resolution', RESOLUTION) != RESOLUTION:
            raise ValueError('USTX 调音需要每四分音符 480 tick。')
        if not tracks or any(not _tick(p.get('track_no')) or not 0 <= p['track_no'] < len(tracks)
                             for p in (*voice, *waves)):
            raise ValueError('USTX 片段引用的轨道无效。')
        vocal = {p['track_no'] for p in voice}
        wave = {p['track_no'] for p in waves}
        self.tracks = tuple(Track(i, i in wave and i not in vocal, native_refs=i in vocal)
                            for i in range(len(tracks)))
        meters = meter_events(data.get('time_signatures', []), 'bar_position', 'beat_per_bar', 'beat_unit')
        if not meters and ('beat_per_bar' in data or 'beat_unit' in data):
            meters = [{'index': 0, 'numerator': data.get('beat_per_bar', 4),
                       'denominator': data.get('beat_unit', 4)}]
        self.score = {
            'time': {'tempo': self._tempo(data), 'meter': meters},
            'tracks': [{'name': t.get('track_name') or f'轨道 {i+1}',
                        'mainRef': {'isInstrumental': self.tracks[i].instrumental,
                                    'voice': {'singer': t.get('singer'), 'phonemizer': t.get('phonemizer')}}}
                       for i, t in enumerate(tracks)],
        }
        self.warnings = []
        for i, row in enumerate(self.tracks):
            if row.instrumental:
                continue
            if not _supported_ustx_version(self.version):
                row.issues['track.ustx_version'] = (
                    'USTX 0.5 可预览；请在 OpenUtau 另存为新版工程后再调音。' if self.version == '0.5'
                    else '此 USTX 版本尚未验证写回，当前只读。')
            if data.get('expression_graphs') or tracks[i].get('expression_graph'):
                self.warnings.append({'track_index': i, 'code': 'track.ustx_graph',
                                      'message': '保留原 OpenUtau 表达式图（未修改）。'})
        for i, part in enumerate(voice):
            self._part(i, part)
        for row in self.tracks:
            if row.instrumental:
                continue
            if not row.note_count:
                row.issues.setdefault('track.no_notes', '轨道没有可安全定位的音符。')
            spans = sorted((n.start, n.end, p) for p in row.placements for n in p.notes)
            latest = -math.inf
            has_overlap = False
            for idx_s, (start, end, part) in enumerate(spans):
                if start < latest or (idx_s + 1 < len(spans) and spans[idx_s + 1][0] < end):
                    part.overlap_spans.append(((start - part.offset) // BLICK, (end - part.offset) // BLICK))
                    has_overlap = True
                latest = max(latest, end)
            if has_overlap:
                self.warnings.append({'track_index': row.index, 'code': 'track.ustx_overlap',
                                      'message': '轨道存在局部重叠音符，非重叠音符仍可正常编辑。'})
        if notice := _ustx_romaji_default_phonemizer_notice(tracks, voice):
            self.notice = notice

    @staticmethod
    def _tempo(data):
        # OpenUtau 0.5 stores constant tempo at the project root. The fallback
        # is for displaying this legacy score; the original remains read-only.
        source = ([{'position': 0, 'bpm': data.get('bpm')}] if data['ustx_version'] == '0.5' and 'tempos' not in data
                  else _objects(data, 'tempos'))
        result = []
        last = -1
        for t in source:
            position, bpm = t.get('position'), t.get('bpm')
            if (not _tick(position) or position <= last or (not result and position != 0)
                    or type(bpm) not in (float, int) or not 0 < bpm <= 1000):
                raise ValueError('USTX 速度表需要从 0 开始，且位置和 BPM 必须有效。')
            result.append({'position': position * BLICK, 'bpm': bpm})
            last = position
        if not result:
            raise ValueError('USTX 工程缺少速度表。')
        return result

    def _part(self, index, source):
        row = self.tracks[source['track_no']]
        pos = source.get('position')
        notes = source.get('notes')
        if not _tick(pos) or not isinstance(notes, list):
            row.issues.setdefault('track.ustx_part', '片段位置或音符列表无效。')
            return
        row.raw_count += len(notes)
        part = Part(row.index, index, pos * BLICK)
        for j, n in enumerate(notes):
            if not isinstance(n, dict):
                row.issues.setdefault('note.invalid', '片段中有无效音符。')
                continue
            start, duration, pitch = n.get('position'), n.get('duration'), n.get('tone')
            if (not _tick(start) or start < 0 or not _tick(duration) or duration <= 0
                    or not _tick(pos + start + duration) or type(pitch) is not int or not 0 <= pitch <= 127):
                row.issues.setdefault('note.timing_invalid', '片段包含无法定位的音符。')
                continue
            onset, duration = start * BLICK, duration * BLICK
            project_start = onset + part.offset
            lyric = n.get('lyric', '')
            vibrato = n.get('vibrato')
            explicit_vibrato = (isinstance(vibrato, dict) and type(vibrato.get('length')) in (int, float)
                                and vibrato['length'] > 0)
            score_note = {'onset': onset, 'duration': duration, 'pitch': pitch,
                          'lyrics': 'sil' if isinstance(lyric, str) and lyric.strip().casefold() == 'r' else lyric,
                          'attributes': {'dF0Vbr': 1 if explicit_vibrato else 0}}
            # Keep the native lyric visible, including a written rest alias.
            if score_note['lyrics'] != lyric:
                score_note['source_lyric'] = lyric
            part.notes.append(Note(j, score_note, project_start, project_start + duration, pitch))
        if part.notes:
            row.placements.append(part)


USTX_BRIDGE_BREATH = ('Asp', 'AP')
USTX_BRIDGE_SILENCE = ('R', 'SP')


def score_note(onset, duration, pitch, lyric):
    return {'position': onset, 'duration': duration, 'tone': pitch, 'lyric': lyric,
            'pitch': {'data': [{'x': x, 'y': 0, 'shape': 'io'} for x in (-40, 40)], 'snap_first': True},
            'vibrato': dict.fromkeys(('length', 'period', 'depth', 'in', 'out', 'shift', 'drift', 'vol_link'), 0)}


def bridge_note_inventory(data):
    """Written notes partitioned into ordinary musical events and named controls."""
    from collections import Counter

    notes, markers = {}, {}
    ignored = set(USTX_BRIDGE_BREATH + USTX_BRIDGE_SILENCE)
    for part in _objects(data, 'voice_parts', default=[]):
        track = part['track_no']
        onset = part.get('position')
        rows = part.get('notes')
        if not _tick(onset) or not isinstance(rows, list):
            raise ValueError('USTX 片段位置或音符列表无效。')
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError('USTX 含无法映射的音符，未生成跨格式文件。')
            pos, duration, tone = row.get('position'), row.get('duration'), row.get('tone')
            if (not _tick(pos) or pos < 0 or not _tick(duration) or duration <= 0
                    or not _tick(onset + pos + duration) or type(tone) is not int or not 0 <= tone <= 127):
                raise ValueError('USTX 含无法映射的音符，未生成跨格式文件。')
            lyric = row.get('lyric', '')
            if not isinstance(lyric, str):
                raise ValueError('USTX 含无法映射的音符，未生成跨格式文件。')
            if lyric in ignored:
                markers.setdefault(track, Counter())[lyric] += 1
            else:
                notes.setdefault(track, Counter())[(onset + pos, duration, tone)] += 1
    return notes, markers


def native_copy_document(data, track_indices, *, include_instrumental, source_dir, target_dir):
    """Filter clips without renumbering track slots or re-interpreting their contents."""
    from copy import deepcopy
    import os

    voice = _objects(data, 'voice_parts', default=[])
    waves = _objects(data, 'wave_parts', default=[])
    keep = set(track_indices)
    # Retain empty clips (including tracks without notes) in a full project save.
    if all(not part.get('notes') or part['track_no'] in keep for part in voice):
        voice_parts = voice
    else:
        voice_parts = [part for part in voice if part['track_no'] in keep]
    wave_parts = waves if include_instrumental else []
    clips_changed = len(voice_parts) != len(voice) or len(wave_parts) != len(waves)
    if clips_changed and not _supported_ustx_version(data.get('ustx_version')):
        raise ValueError('此 USTX 版本尚未验证原生分轨，请使用「原样另存」。')

    output = deepcopy(data)
    if len(voice_parts) != len(voice):
        output['voice_parts'] = deepcopy(voice_parts)
    if len(wave_parts) != len(waves):
        output['wave_parts'] = deepcopy(wave_parts)
    if clips_changed:
        active = {part['track_no'] for part in [*voice_parts, *wave_parts]}
        # Removed clips must not leave an unheard exported track soloed.
        for i, track in enumerate(output['tracks']):
            if i not in active and track.get('solo'):
                track['solo'] = False

    rebased = 0
    if target_dir != source_dir:
        for part in output.get('wave_parts', []):
            ref = part.get('relative_path')
            if not isinstance(ref, str) or not ref or '\0' in ref:
                raise ValueError('USTX 含无法重定位的音频引用；请在源目录保存。')
            path = Path(ref)
            # A Windows drive-relative path has no deterministic origin.
            if path.anchor and not path.is_absolute():
                raise ValueError('USTX 含无法重定位的音频引用；请在源目录保存。')
            if not path.is_absolute():
                resolved = Path(os.path.abspath(source_dir / path))
                try:
                    part['relative_path'] = Path(os.path.relpath(resolved, target_dir)).as_posix()
                except ValueError:  # Different Windows drives.
                    part['relative_path'] = str(resolved)
                rebased += 1
    return output, rebased


def selected_indices(data, options, *, layout=None):
    layout = layout or Layout(data)
    if options['expression_mode'] != 'preserve':
        raise ValueError(STYLE_ONLY)
    indices = options['track_indices']
    if indices is None:
        if options['style_scope'] == 'all_vocals':
            indices = [t.index for t in layout.tracks if not t.instrumental and t.note_count]
        else:
            indices = [t.index for t in layout.tracks if t.writable][:1]
    if not indices:
        raise ValueError('USTX 工程没有可编辑的演唱轨。')
    for index in indices:
        if not 0 <= index < len(layout.tracks) or layout.tracks[index].instrumental:
            raise ValueError('所选索引不是有效的 USTX 演唱轨。')
        if not layout.tracks[index].writable:
            raise ValueError(f'演唱轨 {index+1}：{layout.tracks[index].reason}')
    return list(indices)


def _native_curve(data, part, abbr, *, limits=None):
    """Return the exact curve and index, or preserve a custom/invalid channel."""
    spec = (CHANNELS | REFERENCE_CURVES)[abbr] if limits is None else None
    low, high = limits if limits is not None else spec[2:]
    neutral = CURVE_NEUTRALS.get(abbr, 0)
    expressions = data.get('expressions', {})
    if not isinstance(expressions, dict):
        return None, None, 'ustx_custom_expression_preserved'
    descriptor = expressions.get(abbr)
    if abbr in expressions and (not isinstance(descriptor, dict)
            or descriptor.get('abbr') != abbr or descriptor.get('type') != 'Curve'
            or (descriptor.get('min'), descriptor.get('max'), descriptor.get('default_value')) != (low, high, neutral)):
        return None, None, 'ustx_custom_expression_preserved'
    curves = part.get('curves', [])
    if not isinstance(curves, list) or any(not isinstance(c, dict) for c in curves):
        return None, None, 'ustx_invalid_curve_preserved'
    indices = [i for i, c in enumerate(curves) if c.get('abbr') == abbr]
    if len(indices) > 1:
        return None, None, 'ustx_invalid_curve_preserved'
    if not indices:
        return None, {'abbr': abbr, 'xs': [], 'ys': []}, ''
    index = indices[0]
    curve = curves[index]
    xs, ys = curve.get('xs'), curve.get('ys')
    if (not isinstance(xs, list) or not isinstance(ys, list) or len(xs) != len(ys)
            or any(not _tick(x) for x in xs) or any(a >= b for a, b in zip(xs, xs[1:]))
            or any(type(y) is not int or not low <= y <= high for y in ys)):
        return None, None, 'ustx_invalid_curve_preserved'
    return index, curve, ''


def editable_curve(data, part, abbr):
    """Use the same descriptor and range checks as the reference editor."""
    index, curve, reason = _native_curve(data, part, abbr)
    if reason:
        from vwa.tuning.edit_policy import HardBoundaryError
        raise HardBoundaryError("UNREPRESENTABLE_CURVE", reason)
    return index, curve


def declare_reference_curve(data, abbr):
    if abbr in REFERENCE_CURVES:
        name, _, low, high = REFERENCE_CURVES[abbr]
        data.setdefault('expressions', {}).setdefault(abbr, {
            'name': f'{name} (curve)', 'abbr': abbr, 'type': 'Curve',
            'min': low, 'max': high, 'default_value': CURVE_NEUTRALS.get(abbr, 0), 'is_flag': False,
        })


def _native_samples(grid, xs, ys, neutral=0):
    import numpy as np

    result = np.full(len(grid), neutral, dtype=np.int64)
    if len(xs):
        xs, ys = np.asarray(xs, dtype=np.int64), np.asarray(ys, dtype=np.int64)
        right = np.searchsorted(xs, grid, side='right')
        inside = (right > 0) & (right < len(xs))
        r = right[inside]
        l = r - 1
        # Match MusicMath.Linear's arithmetic and UCurve.Sample's rounding.
        result[inside] = np.rint(ys[l] + (ys[r] - ys[l]) * (grid[inside] - xs[l]) / (xs[r] - xs[l]))
        result[grid == xs[-1]] = ys[-1]
    return result


def _add_native_delta(original, rendered, abbr, *, saturate=False):
    """Quantize once on the OpenUtau tick grid and prove equality outside the edit."""
    import numpy as np

    _, multiplier, low, high = (CHANNELS | REFERENCE_CURVES)[abbr]
    points = rendered['points']
    style_x = np.asarray(points[::2], dtype=np.float64) / BLICK
    style_y = np.asarray(points[1::2], dtype=np.float64) * multiplier
    xs, ys = original['xs'], original['ys']
    lo = min(math.floor(style_x[0]), xs[0] if xs else math.inf) - 1
    hi = max(math.ceil(style_x[-1]), xs[-1] if xs else -math.inf) + 1
    if hi - lo + 1 > MAX_SAMPLES:
        return None, 'ustx_curve_capacity'
    grid = np.arange(lo, hi + 1, dtype=np.int64)
    # OpenUtau UCurve.Sample returns the descriptor default outside its knots.
    base = _native_samples(grid, xs, ys, CURVE_NEUTRALS.get(abbr, 0))
    delta = np.interp(grid, style_x, style_y, left=0., right=0.)
    if abbr == 'dyn':
        delta[base == low] = 0  # The minimum is native hard mute, not -24 dB.
        low += 1
    positive, negative = delta > 1e-10, delta < -1e-10
    if saturate:
        # Values outside the requested span, including hard mute, stay exact.
        active = positive | negative
        target = base.copy()
        target[active] = np.rint(np.clip(base[active] + delta[active], low, high))
    else:
        scale = 1.
        if positive.any():
            scale = min(scale, float(np.min((high - base[positive]) / delta[positive])))
        if negative.any():
            scale = min(scale, float(np.min((low - base[negative]) / delta[negative])))
        target = np.rint(base + delta * max(0., scale)).astype(np.int64)
    changed = target != base
    if not changed.any():
        return None, 'ustx_no_native_delta'
    return encode_native_curve(original, grid, target, changed)


def encode_native_curve(original, grid, target, changed):
    """Keep native knots and prove exact playback of the desired integer grid."""
    import numpy as np

    xs = original['xs']
    lo = grid[0]
    keep = np.zeros(len(grid), dtype=bool)
    keep[[0, -1]] = True
    if xs:
        keep[np.asarray(xs, dtype=np.int64) - lo] = True
        keep[[xs[0] - lo - 1, xs[-1] - lo + 1]] = True
    transitions = np.flatnonzero(changed[1:] != changed[:-1])
    keep[transitions] = keep[transitions + 1] = True
    bends = np.flatnonzero((np.diff(target, n=2) != 0) & changed[1:-1]) + 1
    keep[bends] = True
    knots = np.flatnonzero(keep)
    observed = _native_samples(grid, grid[knots], target[knots])
    bad = np.flatnonzero(observed != target)
    if len(bad):
        # Integer anchors can otherwise change rounding in the old linear
        # interval. Densify only the intervals that need exact preservation.
        right = np.unique(np.searchsorted(knots, bad))
        spans = np.zeros(len(grid) + 1, dtype=np.int32)
        spans[knots[right - 1] + 1] += 1
        spans[knots[right]] -= 1
        keep |= np.cumsum(spans[:-1]) > 0
        knots = np.flatnonzero(keep)
    if len(knots) > MAX_POINTS:
        return None, 'ustx_curve_capacity'
    if not np.array_equal(_native_samples(grid, grid[knots], target[knots]), target):
        raise ValueError('USTX 曲线整数回读不一致，未写入候选。')
    return {**original, 'xs': grid[knots].tolist(), 'ys': target[knots].tolist()}, ''


def curve_points(data, part):
    found = {}
    for abbr, (name, scale, _low, _high) in CHANNELS.items():
        _index, curve, reason = _native_curve(data, part.raw, abbr)
        if not reason:
            found[name] = tuple((part.placement.offset + tick * BLICK, value / scale)
                                for tick, value in zip(curve['xs'], curve['ys']))
    return found
