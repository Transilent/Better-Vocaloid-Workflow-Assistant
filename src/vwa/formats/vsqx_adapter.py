"""Edit VSQX in its native XML and project shared VOCALOID score/controller data."""
from bisect import bisect_right
from copy import deepcopy
from functools import cached_property
from itertools import repeat
import os
import re
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.parsers import expat
from xml.sax.saxutils import escape

from vwa.tuning.vocal_expression import SV_QUARTER
from vwa.formats.vocaloid_pitch import pre_measure_ticks
from vwa.formats import vpr_adapter as vocaloid


MAX_BYTES = 64 * 1024**2
STYLE_ONLY = 'VSQX 支持「保留原表现」下的 DYN 力度与 PIT 音高弯曲。'
_NAMES = {
    3: dict(part='musicalPart', name='trackName', tick='posTick', duration='durTick',
            pitch='noteNum', velocity='velocity', lyric='lyric', phoneme='phnms', note_style='noteStyle',
            bank='vBS', controller='mCtrl', value='attr', numerator='nume',
            denominator='denomi', measure='posMes', bpm='bpm'),
    4: dict(part='vsPart', name='name', tick='t', duration='dur', pitch='n', velocity='v', lyric='y',
            phoneme='p', note_style='nStyle', bank='bs', controller='cc', value='v',
            numerator='nu', denominator='de', measure='m', bpm='v'),
}
_CONTROL_IDS = {
    version: {names[version - 2]: channel for channel, names in vocaloid.CONTROLLER_NAMES.items()}
    for version in (3, 4)
}


MAX_XML_ELEMENTS = 1_000_000
MAX_STRUCTURE_DEPTH = 128
MAX_TRACKS = 512
MAX_GROUPS = 2_048
MAX_NOTES = 200_000
VSQX_NAMESPACES = {
    3: "http://www.yamaha.co.jp/vocaloid/schema/vsq3/",
    4: "http://www.yamaha.co.jp/vocaloid/schema/vsq4/",
}
_PACKED_TAG = 'vwaPackedControllerRun'
_CC = r'<cc><t>(0|[1-9][0-9]{0,9})</t><v id="([DBPS])">(-?[0-9]{1,10})</v></cc>'
_PLAIN_CONTROL = re.compile(_CC)
_PACKED_MARKER = re.compile(rb'<vwaPackedControllerRun i="([0-9]+)"/>')
_CONTROL_RUNS = re.compile(
    r'<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|(?P<run>(?:' + _CC.replace('(', '(?:') + r'){8,256})', re.DOTALL,
)


def _decode_vsqx(raw: bytes) -> tuple[str, bool]:
    from vwa.formats.xml_engine import reject_dtd_entity, validate_utf8_xml

    text, bom = validate_utf8_xml(raw, label="VSQX")
    reject_dtd_entity(text, label="VSQX")
    return text, bom


def _namespace(node):
    return node.tag.partition('}')[0] + '}' if node.tag.startswith('{') else ''


def _elements(parent, name):
    return parent.findall(_namespace(parent) + name)


def _child(parent, name):
    nodes = _elements(parent, name)
    if len(nodes) > 1:
        raise ValueError(f'VSQX 包含重复的 {name} 节点。')
    return nodes[0] if nodes else None


def _text(node):
    if node is None:
        return ''
    if len(node):
        raise ValueError(f'VSQX 的 {node.tag.rpartition("}")[2]} 不是标量。')
    return node.text or ''


def _integer(parent, name, default=None):
    value = _text(_child(parent, name)).strip()
    if not value and default is not None:
        return default
    try:
        number = int(value)
    except ValueError as error:
        raise ValueError(f'VSQX 的 {name} 必须是有效整数。') from error
    if not -(2**31) <= number < 2**31:
        raise ValueError(f'VSQX 的 {name} 超出原生刻度范围。')
    return number


def _check(stop_check):
    if stop_check is not None and stop_check():
        raise InterruptedError('VSQX')


def _document(text, stop_check=None):
    _check(stop_check)
    try:
        if stop_check is None:
            root = ET.fromstring(text)
        else:
            parser = ET.XMLParser()
            for start in range(0, len(text), 65536):
                _check(stop_check)
                parser.feed(text[start:start + 65536])
            root = parser.close()
    except (ET.ParseError, RecursionError, LookupError) as error:
        raise ValueError(f'无法解析 VSQX XML：{error}') from error
    for version, namespace in VSQX_NAMESPACES.items():
        if root.tag == f'{{{namespace}}}vsq{version}':
            return root, version
    raise ValueError('请选择命名空间正确的 VSQX3 或 VSQX4 工程。')


def _pack_controls(text, stop_check):
    # Exact, attribute-free runs can remain in their original text. The XML
    # parser still validates the surrounding document and namespace scope.
    # Comments, CDATA and processing instructions are matched as whole tokens.
    if _PACKED_TAG in text or '<cc><t>' not in text:
        return text, ()
    runs = []

    def replace(match):
        run = match['run']
        if run is None:
            return match[0]
        _check(stop_check)
        runs.append(run)
        return f'<{_PACKED_TAG} i="{len(runs) - 1}"/>'

    return _CONTROL_RUNS.sub(replace, text), runs


def _validated_document(text, stop_check=None):
    payload, runs = _pack_controls(text, stop_check)
    root, version = _document(payload, stop_check)
    # Count leaves in their parent's child count, including foreign elements.
    count = 1
    checkpoint = 2048

    def visit(node, depth):
        nonlocal count, checkpoint
        width = len(node)
        count += width
        if count > MAX_XML_ELEMENTS or depth + bool(width) > MAX_STRUCTURE_DEPTH:
            raise ValueError('VSQX XML 超出结构安全上限。')
        if stop_check is not None and count >= checkpoint:
            _check(stop_check)
            checkpoint = count + 2048
        for child in node:
            if len(child):
                visit(child, depth + 1)
            elif runs and child.tag.rpartition('}')[2] == _PACKED_TAG:
                count += 3 * runs[int(child.get('i'))].count('<cc>') - 1
                if count > MAX_XML_ELEMENTS or depth + 2 > MAX_STRUCTURE_DEPTH:
                    raise ValueError('VSQX XML 超出结构安全上限。')

    visit(root, 1)
    return root, version, runs, payload if runs else None


class _Source(dict):
    """The original text is the payload. Keep a private, reusable parse beside it."""

    def __init__(self, text, parsed):
        super().__init__(xml=text)
        self._text = text
        self._parsed = parsed

    def copy(self):
        clone = _Source(self['xml'], self._parsed if self['xml'] is self._text else None)
        clone.update(self)
        return clone

    def __deepcopy__(self, memo):
        clone = self.copy()
        memo[id(self)] = clone
        clone.update(deepcopy(dict(self), memo))
        return clone


def _parsed(data, stop_check=None):
    _check(stop_check)
    text = data['xml']
    if isinstance(data, _Source) and text is data._text and data._parsed is not None:
        return data._parsed
    return read(text.encode('utf-8'), stop_check=stop_check)._parsed


def read(raw, *, stop_check=None):
    _check(stop_check)
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError('VSQX 工程为空或超过 64 MiB。')
    text, _ = _decode_vsqx(raw)
    return _Source(text, _validated_document(text, stop_check))


def encode(output, raw):
    payload = output['xml'].encode('utf-8')
    if raw.startswith(b'\xef\xbb\xbf'):
        payload = b'\xef\xbb\xbf' + payload
    if len(payload) > MAX_BYTES:
        raise ValueError('候选 VSQX 超过 64 MiB。')
    return payload


def _tempo(root, names):
    master = _child(root, 'masterTrack')
    if master is None:
        raise ValueError('VSQX 缺少主轨。')
    resolution = _integer(master, 'resolution')
    count = _integer(master, 'preMeasure', 0)
    if not 1 <= resolution <= 1_000_000 or SV_QUARTER % resolution or not 0 <= count <= 10_000:
        raise ValueError('VSQX 拍分辨率或预备小节无法安全换算。')
    signatures = [(_integer(row, names['measure']), _integer(row, names['numerator']),
                   _integer(row, names['denominator'])) for row in _elements(master, 'timeSig')]
    origin = pre_measure_ticks(signatures, resolution, count)
    step = SV_QUARTER // resolution
    tempos = {}
    for row in _elements(master, 'tempo'):
        tick, value = _integer(row, names['tick']), _integer(row, names['bpm'])
        if tick in tempos and tempos[tick] != value:
            raise ValueError('VSQX 同一位置包含相互冲突的速度。')
        tempos[tick] = value
    if any(tick < 0 or not 0 < value <= 100000 for tick, value in tempos.items()):
        raise ValueError('VSQX 速度事件位置或 BPM 无效。')
    tempos.setdefault(0, 12000)
    events = [{'position': (tick - origin) * step, 'bpm': value / 100.}
              for tick, value in sorted(tempos.items())]
    meters = [{'index': bar - count, 'numerator': numerator, 'denominator': denominator}
              for bar, numerator, denominator in signatures]
    return events, meters, origin, step, count


def _control_rows(part, names, ids, length, *, index_nodes=False, stop_check=None, runs=()):
    """Keep one held stream per controller and optionally index its XML nodes."""
    grouped, known_nodes = {identity: [] for identity in ids}, {}
    invalid = set()
    unknown_owner = False
    malformed = False
    namespace = _namespace(part)
    tick_tag, value_tag = (namespace + names[key] for key in ('tick', 'value'))
    limit = min(length, 2**31 - 1)
    control_tag = namespace + names['controller']
    packed_tag = namespace + _PACKED_TAG
    controls = (element for element in part if element.tag in (control_tag, packed_tag)) if runs else part.findall(control_tag)
    for i, control in enumerate(controls):
        if stop_check is not None and not i & 2047:
            _check(stop_check)
        if runs and control.tag == packed_tag:
            _check(stop_check)
            run = runs[int(control.get('i'))]
            if index_nodes:
                entries = ((match.groups(), match) for match in _PLAIN_CONTROL.finditer(run))
            else:
                entries = zip(_PLAIN_CONTROL.findall(run), repeat(None))
            for (tick_text, identity, value_text), match in entries:
                position, value = int(tick_text), int(value_text)
                if position > limit or not -(2**31) <= value < 2**31:
                    invalid.add(identity)
                    malformed = True
                else:
                    grouped[identity].append({'pos': position, 'value': value})
                    if index_nodes and identity in ids:
                        known_nodes[identity, position] = control, match
            continue
        identity = ''
        try:
            if len(control) == 2 and control[0].tag == tick_tag and control[1].tag == value_tag:
                tick, field = control[0], control[1]
            else:
                field = _child(control, names['value'])
                identity = field.get('id') if field is not None else ''
                tick = _child(control, names['tick'])
                if tick is None or field is None:
                    raise ValueError('VSQX controller')
            identity = field.get('id')
            if not identity or len(field) or len(tick):
                raise ValueError('VSQX controller')
            position, value = int(tick.text or ''), int(field.text or '')
            if not 0 <= position <= limit or not -(2**31) <= value < 2**31:
                raise ValueError('VSQX controller')
        except ValueError:
            malformed = True
            if identity:
                invalid.add(identity)
            else:
                unknown_owner = True
            continue
        stream = grouped.setdefault(identity, [])
        stream.append({'pos': position, 'value': value})
        if index_nodes and identity in ids:
            known_nodes[identity, position] = control, field
    currents = []
    for identity, name in ids.items():
        events = grouped.get(identity, [])
        blocked = unknown_owner or identity in invalid
        if blocked or events:
            currents.append({'name': name, 'events': None if blocked else sorted(events, key=lambda row: row['pos'])})
    for identity, rows in grouped.items():
        if identity not in ids:
            malformed |= rows[0]['pos'] != 0 or any(row['value'] != rows[0]['value'] for row in rows)
    return currents, known_nodes, malformed


def has_pitch_content(part, version, *, stop_check=None):
    """Detect in-part authored bends without marking the protected lane writable."""
    names = _NAMES[int(version)]
    pitch_id = next(key for key, channel in _CONTROL_IDS[int(version)].items() if channel == vocaloid.PIT)
    length = _integer(part, 'playTime')
    for index, control in enumerate(_elements(part, names['controller'])):
        if stop_check is not None and not index & 2047:
            _check(stop_check)
        field = _child(control, names['value'])
        if field is None or field.get('id') != pitch_id:
            continue
        try:
            if 0 <= _integer(control, names['tick']) <= length and _integer(control, names['value']):
                return True
        except ValueError:
            continue
    return False


def projected_curve_writable(events, name):
    """Validate ranges and ordering on already parsed, sorted VSQX events."""
    if events is None:
        return False
    _, low, high = vocaloid.CONTROLLERS[name]
    previous = -1
    for event in events:
        tick = event['pos']
        if tick <= previous or not low <= event['value'] <= high:
            return False
        previous = tick
    return previous < 2**30


def projected_note_protection(part, minimum):
    """Apply the VOCALOID edit policy to normalized VSQX controller lanes."""
    timed = part['timingProtected']
    bend = False
    for control in part['controllers']:
        name, events = control['name'], control['events']
        if events is None:
            timed = True
            bend |= name == vocaloid.PIT
            continue
        if not events:
            continue
        if not timed:
            first = events[0]['value']
            timed = (events[-1]['pos'] >= 2**30
                     or first != vocaloid.CONTROLLERS[name][0] and events[0]['pos'] > minimum
                     or any(event['value'] != first for event in events))
        if name == vocaloid.PIT:
            bend = any(event['value'] for event in events) or not projected_curve_writable(events, name)
    return timed, bend


def _note(note, names, singers, singer_ticks):
    position = _integer(note, names['tick'])
    singer = bisect_right(singer_ticks, position) - 1
    phoneme = _child(note, names['phoneme'])
    lock = phoneme.get('lock', '') if phoneme is not None else ''
    style = _child(note, names['note_style'])
    vibrato = 0
    if style is not None:
        for field in _elements(style, names['value']):
            if field.get('id') == 'vibLen' and _text(field).strip() not in ('', '0'):
                vibrato = 1
    try:
        velocity = _integer(note, names['velocity'], -1)
    except ValueError:
        velocity = -1
    return {'pos': position, 'duration': _integer(note, names['duration']), 'number': _integer(note, names['pitch']),
            'velocity': velocity, 'lyric': _text(_child(note, names['lyric'])), 'phoneme': _text(phoneme),
            'isProtected': lock not in ('', '0'), 'langID': singers[singer][1] if singer >= 0 else None,
            'vibrato': {'duration': vibrato}}


class Layout(vocaloid.Layout):
    format = 'vsqx'
    versions = (3, 4)
    tempo = staticmethod(lambda data: data['tempos'])
    meters = staticmethod(lambda data: data['meters'])
    bounded_curves = True
    style_only = STYLE_ONLY
    notice = 'VSQX 支持参考力度和气声、沿用原参数和同格式另存。'

    def __init__(self, data, *, stop_check=None):
        root, version, self._runs, _ = _parsed(data, stop_check)
        names = _NAMES[version]
        ids = _CONTROL_IDS[version]
        tempos, meters, origin, self.step, self.measure_prefix = _tempo(root, names)
        self.native_origin = origin
        self._native_tracks = tuple(_elements(root, 'vsTrack'))
        if len(self._native_tracks) > MAX_TRACKS:
            raise ValueError('VSQX 轨道超过安全上限。')
        self._native_parts = {}
        self._native_media = tuple((part, _text(_child(part, 'filePath')))
                                  for part in root.iter(_namespace(root) + 'wavPart'))
        tracks = []
        total_notes = 0
        for track_index, track in enumerate(self._native_tracks):
            parts = []
            for part_index, part in enumerate(_elements(track, names['part'])):
                position, length = _integer(part, names['tick']), _integer(part, 'playTime')
                singers = sorted((_integer(row, names['tick']), _integer(row, names['bank']))
                                 for row in _elements(part, 'singer'))
                singer_ticks = [tick for tick, _ in singers]
                nodes = _elements(part, 'note')
                self._native_parts[track_index, part_index] = part, nodes
                total_notes += len(nodes)
                if len(parts) >= MAX_GROUPS or total_notes > MAX_NOTES:
                    raise ValueError('VSQX 片段或音符超过安全上限。')
                notes = []
                for index, node in enumerate(nodes):
                    if stop_check is not None and not index & 2047:
                        _check(stop_check)
                    notes.append(_note(node, names, singers, singer_ticks))
                runs = self._runs if version == 4 else ()
                controllers, _, unknown = _control_rows(part, names, ids, length, stop_check=stop_check, runs=runs)
                singer_changes = bool(singer_ticks and singer_ticks != [0])
                parts.append({'pos': position - origin, 'duration': length, 'notes': notes,
                              'controllers': controllers,
                              'timingProtected': unknown or singer_changes or bool(_elements(part, 'sCtrl'))})
            if len(tracks) >= MAX_TRACKS:
                raise ValueError('VSQX 轨道超过安全上限。')
            tracks.append({'type': 0, 'name': _text(_child(track, names['name'])), 'parts': parts})
        self.sequence = {'version': {'major': version, 'minor': 0, 'revision': 0},
                         'tempos': tempos, 'meters': meters, 'tracks': tracks}
        super().__init__(self.sequence)
        self.version = str(version)

    def analysis_controllers(self, track, index):
        """Read in-part automation without relaxing the edit lock on trailing events."""
        raw = self.sequence['tracks'][track]['parts'][index]
        if all(c['events'] is not None for c in raw['controllers']):
            return raw['controllers']
        version = int(self.version)
        part, _ = self._native_parts[track, index]
        rows, _, _ = _control_rows(part, _NAMES[version], _CONTROL_IDS[version],
                                   2**31 - 1, runs=self._runs if version == 4 else ())
        for row in rows:
            if row['events'] is not None:
                row['events'] = [e for e in row['events'] if e['pos'] <= raw['duration']]
        return rows


    @cached_property
    def native_tracks(self):
        return tuple(_unpack(track, self._runs) for track in self._native_tracks)

    @cached_property
    def native_parts(self):
        return _NativeParts(self._native_parts, self._runs)

    @cached_property
    def native_media(self):
        return deepcopy(self._native_media)


class _NativeParts:
    """Copy each native part only when its XML is requested."""

    def __init__(self, parts, runs):
        self._parts = parts
        self._runs = runs
        self._copies = {}

    def __getitem__(self, key):
        if key not in self._copies:
            part, notes = self._parts[key]
            clone = _unpack(part, self._runs)
            self._copies[key] = clone, clone.findall(_namespace(clone) + 'note') if notes else []
        return self._copies[key]


def _unpack(node, runs):
    clone = deepcopy(node)
    if not runs:
        return clone
    for parent in clone.iter():
        if not any(child.tag.rpartition('}')[2] == _PACKED_TAG for child in parent):
            continue
        children = []
        for child in parent:
            if child.tag.rpartition('}')[2] != _PACKED_TAG:
                children.append(child)
                continue
            namespace = _namespace(child)
            controls = []
            for position, identity, value in _PLAIN_CONTROL.findall(runs[int(child.get('i'))]):
                control = ET.Element(namespace + 'cc')
                ET.SubElement(control, namespace + 't').text = position
                ET.SubElement(control, namespace + 'v', id=identity).text = value
                controls.append(control)
            controls[-1].tail = child.tail
            children.extend(controls)
        parent[:] = children
    return clone



_TAG = re.compile(rb"""<[^\s/<>]+(?:[^>"']|"[^"]*"|'[^']*')*>""")
_NAME = re.compile(rb'<([^\s/<>]+)')
_NON_TEXT = re.compile(rb'<!--.*?-->|<\?.*?\?>|<!\[CDATA\[.*?\]\]>', re.DOTALL)


class _XmlEdits:
    """Index lexical spans only for writes so untouched XML stays byte-for-byte."""

    def __init__(self, data, root, runs, compact, stop_check):
        self.raw = data['xml'].encode('utf-8')
        self.runs = runs
        payload = self.raw if compact is None else compact.encode('utf-8')
        self.spans = {}
        self.changes = {}
        self.stop_check = stop_check
        marker_ends, offsets = [], [0]
        for marker in _PACKED_MARKER.finditer(payload) if runs else ():
            marker_ends.append(marker.end())
            offsets.append(offsets[-1] + len(runs[int(marker[1])]) - len(marker[0]))

        def original(position):
            return position + offsets[bisect_right(marker_ends, position)]

        nodes = iter(root.iter())
        stack = []
        parser = expat.ParserCreate('UTF-8')
        start_index = 0

        def start(_name, _attributes):
            stack.append((next(nodes), parser.CurrentByteIndex))

        def end(_name):
            node, start = stack.pop()
            close = parser.CurrentByteIndex
            empty = close > start and payload[close - 2:close] == b'/>' and _TAG.match(payload, start).end() == close
            end = close if empty else payload.index(b'>', close) + 1
            self.spans[node] = original(start), original(close), original(end)

        parser.StartElementHandler = start
        parser.EndElementHandler = end
        while start_index < len(payload):
            _check(stop_check)
            end_index = start_index + 65536
            parser.Parse(payload[start_index:end_index], end_index >= len(payload))
            start_index = end_index

    def add(self, start, end, replacement):
        self.changes.setdefault((start, end), []).append(replacement)

    def opening(self, node):
        start = self.spans[node][0]
        return _TAG.match(self.raw, start).group()

    def child_prefix(self, node):
        start = self.spans[node][0]
        name = _NAME.match(self.raw, start)[1]
        prefix, separator, _ = name.rpartition(b':')
        return prefix + separator

    def field(self, node, value):
        start, close, end = self.spans[node]
        opening = self.opening(node)
        escaped = _xml_text(value)
        if close == end:
            name = _NAME.match(opening)[1]
            return opening[:-2] + b'>' + escaped + b'</' + name + b'>'
        body_start = start + len(opening)
        body = self.raw[body_start:close]
        text, markup, cursor = [], [], 0
        for token in _NON_TEXT.finditer(body):
            left, right = token.span()
            if cursor < left:
                text.append((cursor, left, False))
            if token.group().startswith(b'<![CDATA['):
                text.append((left, right, True))
            else:
                markup.append(token.group())
            cursor = right
        if cursor < len(body):
            text.append((cursor, len(body), False))
        if len(text) == 1:
            left, right, cdata = text[0]
            if cdata:
                native = str(value).encode('utf-8')
                if b']]>' not in native and b'\r' not in native:
                    escaped = b'<![CDATA[' + native + b']]>'
            updated = body[:left] + escaped + body[right:]
        else:
            updated = b''.join(markup) + escaped
        return opening + updated + self.raw[close:end]

    def write_field(self, node, value):
        start, _, end = self.spans[node]
        self.add(start, end, self.field(node, value))

    def render(self, start, end, changes=None):
        changes = self.changes if changes is None else changes
        chunks = []
        for index, ((left, right), replacement) in enumerate(sorted(changes.items())):
            if not index & 2047:
                _check(self.stop_check)
            chunks.extend((self.raw[start:left], *replacement))
            start = right
        chunks.append(self.raw[start:end])
        return b''.join(chunks)

    def payload(self):
        return {'xml': self.render(0, len(self.raw)).decode('utf-8')}


def _xml_text(value):
    return escape(str(value), {'\r': '&#13;'}).encode('utf-8')


def _tag(prefix, name, content, attrs=b''):
    key = prefix + name.encode('ascii')
    return b'<' + key + attrs + b'>' + content + b'</' + key + b'>'


def _edit_packed_controls(edit, part, names, operations):
    """Patch existing control runs from the end so duplicate ticks keep their last owner."""
    namespace = _namespace(part)
    controller_tag = namespace + names['controller']
    packed_tag = namespace + _PACKED_TAG
    missing = object()
    for child in reversed(part):
        _check(edit.stop_check)
        if child.tag == packed_tag:
            run = edit.runs[int(child.get('i'))]
            end = len(run)
            chunks = []
            for match in reversed(list(_PLAIN_CONTROL.finditer(run))):
                changes = operations.get(match[2])
                if changes is None or (value := changes.pop(match[1], missing)) is missing:
                    continue
                left, right = match.span() if value is None else match.span(3)
                chunks.append(run[right:end])
                if value is not None:
                    chunks.append(str(value))
                end = left
            if chunks:
                chunks.append(run[:end])
                start, _, finish = edit.spans[child]
                edit.add(start, finish, ''.join(reversed(chunks)).encode('ascii'))
        elif child.tag == controller_tag:
            try:
                field = _child(child, names['value'])
                changes = operations.get(field.get('id')) if field is not None else None
                if not changes:
                    continue
                tick = str(_integer(child, names['tick']))
                _integer(child, names['value'])
            except ValueError:
                continue
            value = changes.pop(tick, missing)
            if value is None:
                start, _, finish = edit.spans[child]
                edit.add(start, finish, b'')
            elif value is not missing:
                edit.write_field(field, value)
    if any(operations.values()):
        raise ValueError('VSQX 音符或控制事件回读不一致。')


def _merge_controls(edit, part, names, ids, old, updated, *, remove_missing=False):
    before = {row['name']: row for row in old['controllers']}
    after = {row['name']: row for row in updated['controllers']}
    changes = []
    for identity, name in ids.items():
        stream = after.get(name)
        if stream != before.get(name):
            source = {row['pos']: row['value'] for row in before.get(name, {}).get('events') or ()}
            events = (stream.get('events') or ()) if stream else ()
            changes.append((identity, source, events))
    if edit.runs and not any(event['pos'] not in source for _, source, events in changes for event in events):
        operations = {}
        for identity, source, events in changes:
            current = {row['pos']: row['value'] for row in events}
            operations[identity] = {str(tick): current.get(tick) for tick, value in source.items()
                                    if (tick in current or remove_missing) and current.get(tick) != value}
        _edit_packed_controls(edit, part, names, operations)
        return

    runs = edit.runs if names['controller'] == 'cc' else ()
    _, nodes, _ = _control_rows(part, names, ids, old['duration'], index_nodes=True,
                                stop_check=edit.stop_check, runs=runs)
    pending = []
    removed = set()
    removed_offsets = set()
    for identity, source, events in changes:
        if remove_missing:
            for index, position in enumerate(source.keys() - {row['pos'] for row in events}):
                if not index & 2047:
                    _check(edit.stop_check)
                control, field = nodes[identity, position]
                if isinstance(field, ET.Element):
                    removed.add(control)
                else:
                    offset = edit.spans[control][0]
                    left, right = field.span()
                    edit.add(offset + left, offset + right, b'')
                    removed_offsets.add(offset + left)
        for index, event in enumerate(events):
            if not index & 2047:
                _check(edit.stop_check)
            position, value = event['pos'], event['value']
            if position not in source:
                pending.append((position, identity, value))
            elif value != source[position]:
                control, field = nodes[identity, position]
                if isinstance(field, ET.Element):
                    edit.write_field(field, value)
                else:
                    left, right = field.span(3)
                    offset = edit.spans[control][0]
                    edit.add(offset + left, offset + right, _xml_text(value))

    namespace = _namespace(part)
    controller_tag = namespace + names['controller']
    packed_tag = namespace + _PACKED_TAG
    anchors = {namespace + name for name in ('sCtrl', 'note', 'plane')}
    pending.sort(reverse=True)
    prefix = edit.child_prefix(part) if pending else b''
    for index, anchor in enumerate(part):
        if not index & 2047:
            _check(edit.stop_check)
        start, _, end = edit.spans[anchor]
        if anchor in removed:
            edit.add(start, end, b'')
            continue
        if not pending:
            continue
        if runs and anchor.tag == packed_tag:
            for match in _PLAIN_CONTROL.finditer(runs[int(anchor.get('i'))]):
                at = start + match.start()
                if at not in removed_offsets:
                    _insert_controls(edit, at, int(match[1]), pending, prefix, names)
                if not pending:
                    break
            continue
        if anchor.tag in anchors:
            tick = float('inf')
        elif anchor.tag == controller_tag:
            try:
                tick = _integer(anchor, names['tick'])
            except ValueError:
                continue
        else:
            continue
        _insert_controls(edit, start, tick, pending, prefix, names)
    if pending:
        _insert_controls(edit, edit.spans[part][1], float('inf'), pending, prefix, names)


def _insert_controls(edit, start, tick, pending, prefix, names):
    while pending and pending[-1][0] < tick:
        if not len(pending) & 2047:
            _check(edit.stop_check)
        position, identity, value = pending.pop()
        content = _tag(prefix, names['tick'], _xml_text(position))
        content += _tag(prefix, names['value'], _xml_text(value), b' id="' + identity.encode('ascii') + b'"')
        edit.add(start, start, _tag(prefix, names['controller'], content))


_DEFAULT_NOTE_STYLE = (
    ('accent', 50),
    ('bendDep', 0),
    ('bendLen', 0),
    ('decay', 50),
    ('fallPort', 0),
    ('opening', 127),
    ('risePort', 0),
    ('vibLen', 0),
    ('vibType', 0),
)


def _merge_notes(edit, part, names, old, new, origins):
    fields = {'pos': 'tick', 'duration': 'duration', 'number': 'pitch', 'velocity': 'velocity',
              'lyric': 'lyric', 'phoneme': 'phoneme'}
    nodes = _elements(part, 'note')
    if origins is None:
        if len(old) != len(new):
            raise ValueError('VSQX 音符数量发生变化，请提供原生音符身份。')
        origins = range(len(old))
    kept = [index for index in origins if index is not None]
    if (len(nodes) != len(old) or len(origins) != len(new) or len(kept) != len(set(kept))
            or any(type(index) is not int or not 0 <= index < len(nodes) for index in kept)):
        raise ValueError('VSQX 轨道超过安全上限。')

    def note_bytes(node, previous, note):
        start, close, end = edit.spans[node]
        changes = {}
        for field, key in fields.items():
            if previous[field] == note[field]:
                continue
            name = names[key]
            native = _child(node, name)
            if native is None:
                anchor = _child(node, names['phoneme']) if field == 'lyric' else None
                if anchor is None:
                    anchor = _child(node, names['note_style'])
                at = edit.spans[anchor][0] if anchor is not None else close
                content = _tag(edit.child_prefix(node), name, _xml_text(note[field]))
                changes.setdefault((at, at), []).append(content)
            else:
                left, _, right = edit.spans[native]
                changes[left, right] = [edit.field(native, note[field])]
        return edit.render(start, end, changes)

    # Assign surviving notes to the surviving source slots in the requested order.
    surviving = set(kept)
    slots = iter(sorted(kept))
    prefix = edit.child_prefix(part)
    inserted = []
    for position, (index, note) in enumerate(zip(origins, new)):
        if not position & 2047:
            _check(edit.stop_check)
        if index is None:
            content = b''.join(_tag(prefix, names[key], _xml_text(note[field])) for field, key in fields.items())
            style_items = b''.join(
                _tag(prefix, names['value'], _xml_text(val), b' id="' + attr.encode('ascii') + b'"')
                for attr, val in _DEFAULT_NOTE_STYLE
            )
            inserted.append(_tag(prefix, 'note', content + _tag(prefix, names['note_style'], style_items)))
            continue
        slot = next(slots)
        start, _, end = edit.spans[nodes[slot]]
        if inserted:
            edit.add(start, start, b''.join(inserted))
            inserted.clear()
        if index != slot or old[index] != note:
            edit.add(start, end, note_bytes(nodes[index], old[index], note))
    for index, node in enumerate(nodes):
        if not index & 2047:
            _check(edit.stop_check)
        if index not in surviving:
            start, _, end = edit.spans[node]
            edit.add(start, end, b'')
    if inserted:
        at = edit.spans[nodes[-1]][2] if nodes else edit.spans[part][1]
        edit.add(at, at, b''.join(inserted))


def merge_sequence(data, original, updated, *, remove_missing_controls=False, note_origins=None, stop_check=None):
    """Apply scalar/controller changes and identity-mapped note list changes to XML."""
    _check(stop_check)
    if original == updated and not note_origins:
        return data.copy()
    root, version, runs, compact = _parsed(data, stop_check)
    edit = _XmlEdits(data, root, runs, compact, stop_check)
    names = _NAMES[version]
    note_origins = note_origins or {}
    tracks = zip(_elements(root, 'vsTrack'), original['tracks'], updated['tracks'])
    for track_index, (track, before, after) in enumerate(tracks):
        if before == after and not any(index == track_index for index, _ in note_origins):
            continue
        parts = zip(_elements(track, names['part']), before['parts'], after['parts'])
        for part_index, (part, old, new) in enumerate(parts):
            origins = note_origins.get((track_index, part_index))
            if old == new and origins is None:
                continue
            if old['controllers'] != new['controllers']:
                _merge_controls(edit, part, names, _CONTROL_IDS[version], old, new, remove_missing=remove_missing_controls)
            if old['notes'] != new['notes'] or origins is not None:
                _merge_notes(edit, part, names, old['notes'], new['notes'], origins)
    return edit.payload()


def verify_sequence(data, expected, *, stop_check=None):
    actual = Layout(data, stop_check=stop_check).sequence
    def ordered(sequence):
        tracks = [{**track, 'parts': [
            {**part, 'controllers': sorted(part['controllers'], key=lambda row: row['name'])}
            for part in track['parts']]} for track in sequence['tracks']]
        return {**sequence, 'tracks': tracks}

    if ordered(actual) != ordered(expected):
        raise ValueError('VSQX 音符或控制事件回读不一致。')


def selected_indices(data, options, *, layout=None):
    layout = layout or Layout(data)
    return vocaloid.selected_indices(layout.sequence, options, layout=layout)


def process_project(data, options, *, cancel=lambda: None, progress=lambda text: None):
    from vwa.tuning.tuning_plan_core import digest

    layout = Layout(data, stop_check=cancel)
    sequence, report = vocaloid.process_project(layout.sequence, options, layout=layout, cancel=cancel, progress=progress)
    output = merge_sequence(data, layout.sequence, sequence, remove_missing_controls=True, stop_check=cancel)
    # Read back the projection before allowing the session transaction to write.
    verify_sequence(output, sequence, stop_check=cancel)
    report.update(source_content_sha256=digest(data), output_content_sha256=digest(output))
    return output, report


def relocate_media(data, original):
    """Bind relative WAV-part paths to the original companion directory."""
    root, version, runs, compact = _parsed(data)
    base = original.with_suffix('.wavparts')
    changes = []
    edit = None
    for index, part in enumerate(root.iter(f'{{{VSQX_NAMESPACES[version]}}}wavPart')):
        field = _child(part, 'filePath')
        name = _text(field)
        if not name or not name.strip():
            continue
        reference = Path(name)
        if reference.is_absolute():
            continue
        if reference.drive or '\0' in name or reference.root:
            raise ValueError('VSQX 包含无法准确定位的伴奏引用。')
        resolved = os.path.abspath(base / reference)
        if edit is None:
            edit = _XmlEdits(data, root, runs, compact, None)
        edit.write_field(field, resolved)
        changes.append({'wave_part_index': index, 'original_reference': name,
                        'output_reference': resolved, 'audio_modified': False})
    if edit is not None:
        data.update(edit.payload())
    return changes


def append_vocal_track(data, index, name, parts, pitch_damp):
    """Splice a new track and mixer strip without serializing any existing nodes."""
    from copy import deepcopy

    root, version, runs, compact = _parsed(data)
    edit = _XmlEdits(data, root, runs, compact, None)
    names = _NAMES[version]
    ns = _namespace(root)
    tracks = _elements(root, 'vsTrack')
    track = deepcopy(tracks[index])
    number = 'vsTrackNo' if version == 3 else 'tNo'
    track_no = max((_integer(t, number, i) for i, t in enumerate(tracks)), default=-1)+1

    def field(parent, key, value):
        node = _child(parent, key)
        if node is None:
            node = ET.Element(ns+key)
            parent.insert(0, node)
        node.text = str(value)

    def append_after(last, node):
        end = edit.spans[last][2]
        edit.add(end, end, ET.tostring(node, encoding='utf-8'))

    field(track, names['name'], name)
    field(track, number, track_no)
    for i, part in enumerate(_elements(track, names['part'])):
        if i not in parts:
            track.remove(part)
            continue
        source, rows = parts[i]
        notes = _elements(part, 'note')
        for node in list(part):
            if node.tag in (ns+names['controller'], ns+_PACKED_TAG):
                part.remove(node)
        at = list(part).index(notes[0])
        events = sorted((event['pos'], vocaloid.CONTROLLER_NAMES[channel['name']][version-2], event['value'])
                        for channel in source['controllers'] for event in channel['events'])
        for tick, identity, value in events:
            node = ET.Element(ns+names['controller'])
            field(node, names['tick'], tick)
            ET.SubElement(node, ns+names['value'], id=identity).text = str(value)
            part.insert(at, node)
            at += 1
        selected = {idx: note for (idx, _), note in zip(rows, source['notes'])}
        for j, node in enumerate(notes):
            if j not in selected:
                part.remove(node)
                continue
            note = selected[j]
            for key, native in (('tick', 'pos'), ('duration', 'duration'), ('pitch', 'number')):
                field(node, names[key], note[native])
            for attr in node.iter(ns+names['value']):
                if attr.get('id') == 'vibLen' and (attr.text or '').isdigit():
                    attr.text = str(round(int(attr.text)*pitch_damp))
    append_after(tracks[-1], track)
    mixer = _child(root, 'mixer')
    if mixer is not None:
        units = _elements(mixer, 'vsUnit')
        if index < len(units):
            unit = deepcopy(units[index])
            field(unit, number, track_no)
            append_after(units[-1], unit)
    return edit.payload()
