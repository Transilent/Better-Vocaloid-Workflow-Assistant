"""Bounded MusicXML/MXL score loading and a conservative conversion preflight."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from io import BytesIO
import re
from pathlib import Path
import stat
from xml.etree.ElementTree import Element, SubElement, TreeBuilder
from xml.parsers import expat
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

_XML_LIMIT = 24 * 1024 * 1024
_CONTAINER = 'META-INF/container.xml'
_SCORE_MEDIA = 'application/vnd.recordare.musicxml+xml'
_SCORE_TYPES = {'score-partwise', 'score-timewise'}
_UNSAFE_MXL = 'MXL 容器无效或超过读取上限，未读取主谱。'
_INVALID_XML = '无法安全读取 MusicXML 主谱。'
_BRIDGE_BLOCKED = '当前跨格式路线无法可靠转换这份 MusicXML 的声部或时值；请保留原谱。'
_BRIDGE_MISMATCH = 'MusicXML 导入的音符、键位或时间与原谱不一致，未生成转换文件。'


@dataclass(frozen=True)
class ScoreDocument:
    raw: bytes
    score: bytes
    root: Element
    extra_members: bool = False

    @property
    def has_references(self):
        return any(
            node.tag in ('link', 'image', 'credit-image', 'part-link')
            or any(key.rsplit('}', 1)[-1] in ('href', 'source', 'base') for key in node.attrib)
            for node in self.root.iter()
        )


def _parse(data):
    """Accept external DTD declarations used by real scores, but never load a DTD."""
    parser = expat.ParserCreate(namespace_separator='}')
    tree = TreeBuilder()
    depth = count = 0

    def start(name, attrs):
        nonlocal depth, count
        depth += 1
        count += 1
        if depth > 96 or count > 400_000:
            raise ValueError(_INVALID_XML)
        tree.start(name.rsplit('}', 1)[-1], attrs)

    def end(name):
        nonlocal depth
        tree.end(name.rsplit('}', 1)[-1])
        depth -= 1

    def doctype(_name, _system, _public, internal):
        if internal:
            raise ValueError(_INVALID_XML)

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = tree.data
    parser.StartDoctypeDeclHandler = doctype
    parser.ExternalEntityRefHandler = lambda *_: 0
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        parser.Parse(data, True)
        return tree.close()
    except (expat.ExpatError, LookupError, UnicodeError) as exc:
        raise ValueError(_INVALID_XML) from exc


def _member_name_ok(name):
    return (
        bool(name)
        and not re.search(r'[\x00-\x1f\\:]', name)
        and all(part not in ('', '.', '..') for part in name.removesuffix('/').split('/'))
    )


def _read_mxl(raw):
    try:
        with ZipFile(BytesIO(raw)) as pack:
            members = pack.infolist()
            by_name = {info.filename: info for info in members}
            if (len(members) > 512 or len(by_name) != len(members)
                    or len({name.rstrip('/').casefold() for name in by_name}) != len(members)
                    or any(info.orig_filename != info.filename or not _member_name_ok(info.filename)
                           or info.flag_bits & 1 or stat.S_ISLNK(info.external_attr >> 16)
                           for info in members)):
                raise ValueError(_UNSAFE_MXL)

            def item(name, limit):
                info = by_name.get(name)
                if (info is None or info.is_dir() or info.file_size > limit
                        or info.compress_type not in (ZIP_DEFLATED, ZIP_STORED)):
                    raise ValueError(_UNSAFE_MXL)
                with pack.open(info) as reader:
                    data = reader.read(limit + 1)
                if len(data) > limit or len(data) != info.file_size:
                    raise ValueError(_UNSAFE_MXL)
                return data

            if 'mimetype' in by_name and item('mimetype', 64) != b'application/vnd.recordare.musicxml':
                raise ValueError(_UNSAFE_MXL)
            container = _parse(item(_CONTAINER, 128 * 1024))
            refs = container.findall('./rootfiles/rootfile')
            if container.tag != 'container' or not refs or len(container.findall('rootfiles')) != 1:
                raise ValueError(_UNSAFE_MXL)
            # W3C: only the first rootfile is the score. Others may be PDF or audio.
            name = refs[0].get('full-path', '')
            if (not _member_name_ok(name) or name in (_CONTAINER, 'mimetype')
                    or refs[0].get('media-type', _SCORE_MEDIA) != _SCORE_MEDIA):
                raise ValueError(_UNSAFE_MXL)
            extras = any(not info.is_dir() and info.filename not in {name, _CONTAINER, 'mimetype'}
                         for info in members)
            return item(name, _XML_LIMIT), extras or len(refs) > 1
    except (BadZipFile, EOFError, RuntimeError, NotImplementedError, OSError) as exc:
        raise ValueError(_UNSAFE_MXL) from exc


def read_score_document(path):
    path = Path(path)
    with path.open('rb') as file:
        raw = file.read(_XML_LIMIT + 1)
    if not raw or len(raw) > _XML_LIMIT:
        raise ValueError(_INVALID_XML)
    score, extras = _read_mxl(raw) if path.suffix.lower() == '.mxl' else (raw, False)
    root = _parse(score)
    if root.tag not in _SCORE_TYPES:
        raise ValueError(_INVALID_XML)
    return ScoreDocument(raw, score, root, extras)


def part_data(root):
    """Return MusicXML parts in document order, including silent parts."""
    names = {row.get('id'): row.findtext('part-name') for row in root.findall('./part-list/score-part')}
    if root.tag == 'score-partwise':
        return [(row.get('id'), names.get(row.get('id')), row.findall('measure')) for row in root.findall('part')]
    by_id = {key: [] for key in names}
    for measure in root.findall('measure'):
        for part in measure.findall('part'):
            by_id.setdefault(part.get('id'), []).append(part)
    return [(key, names.get(key), measures) for key, measures in by_id.items()]


def _positive_decimal(node, path):
    raw = node.findtext(path, '').strip()
    # Limit numerals before constructing fractions from untrusted XML.
    if not re.fullmatch(r'[+]?[0-9]{1,9}(?:\.[0-9]{1,9})?', raw):
        raise ValueError(_BRIDGE_BLOCKED)
    value = Fraction(raw)
    if value <= 0:
        raise ValueError(_BRIDGE_BLOCKED)
    return value


def _tick_amount(node, path, divisions):
    value = _positive_decimal(node, path) * 480 / divisions
    if value.denominator != 1:
        raise ValueError(_BRIDGE_BLOCKED)
    return int(value)


def _quarter_bpm(node):
    sound = node if node.tag == 'sound' else node.find('sound')
    raw = sound.get('tempo') if sound is not None else None
    if raw is not None:
        factor = Fraction(1)  # sound tempo is already per quarter note.
    else:
        marks = node.findall('./direction-type/metronome')
        if not marks:
            return None
        if len(marks) != 1:
            raise ValueError(_BRIDGE_BLOCKED)
        mark = marks[0]
        raw = mark.findtext('per-minute', '').strip()
        units = {'whole': 4, 'half': 2, 'quarter': 1, 'eighth': Fraction(1, 2),
                 '16th': Fraction(1, 4), '32nd': Fraction(1, 8)}
        unit = mark.findtext('beat-unit', '').strip()
        dots = len(mark.findall('beat-unit-dot'))
        if unit not in units or dots > 3:
            raise ValueError(_BRIDGE_BLOCKED)
        factor = units[unit] * (2 - Fraction(1, 2**dots))
    if not re.fullmatch(r'[+]?[0-9]{1,5}(?:\.[0-9]{1,9})?', raw.strip()):
        raise ValueError(_BRIDGE_BLOCKED)
    bpm = factor * Fraction(raw)
    if bpm <= 0:
        raise ValueError(_BRIDGE_BLOCKED)
    return bpm


def bridge_score(root, *, repair_cursor=False):
    """Independent signed-off subset: single voice/staff per part, exact 480 PPQ.

    Preserve ties only when tied pitches match and their endpoints touch.
    Complex scores remain eligible for native save. Repair only the worker's private XML tree.
    """
    if root.tag != 'score-partwise':
        raise ValueError(_BRIDGE_BLOCKED)
    result = []
    tempos = {}
    for _ident, _name, measures in part_data(root):
        divisions = 1
        measure_start = 0
        rows = []
        active = None
        voices, staves = set(), set()
        for measure in measures:
            tick = high_water = measure_start
            for node in measure:
                if node.tag == 'attributes':
                    for staves_tag in node.findall('staves'):
                        if staves_tag.text and staves_tag.text.strip() != '1':
                            raise ValueError(_BRIDGE_BLOCKED)
                    if node.find('transpose') is not None:
                        raise ValueError(_BRIDGE_BLOCKED)
                    if node.find('divisions') is not None:
                        divisions = _positive_decimal(node, 'divisions')
                elif node.tag in ('backup', 'forward'):
                    offset = _tick_amount(node, 'duration', divisions)
                    tick += offset if node.tag == 'forward' else -offset
                    if tick < measure_start:
                        raise ValueError(_BRIDGE_BLOCKED)
                    high_water = max(tick, high_water)
                elif node.tag in ('direction', 'sound'):
                    bpm = _quarter_bpm(node)
                    if bpm is None:
                        continue
                    sound = node.find('sound') if node.tag == 'direction' else node
                    offset = sound.find('offset') if sound is not None else None
                    if offset is None:
                        offset = node.find('offset')
                        if offset is not None and offset.get('sound') == 'no':
                            offset = None
                    tempo_tick = tick
                    if offset is not None:
                        raw = (offset.text or '').strip()
                        if not re.fullmatch(r'[+-]?[0-9]{1,9}(?:\.[0-9]{1,9})?', raw):
                            raise ValueError(_BRIDGE_BLOCKED)
                        pos = tick + Fraction(raw) * 480 / divisions
                        if pos < 0 or pos.denominator != 1:
                            raise ValueError(_BRIDGE_BLOCKED)
                        tempo_tick = int(pos)
                    if tempo_tick in tempos and tempos[tempo_tick] != bpm:
                        raise ValueError(_BRIDGE_BLOCKED)
                    tempos[tempo_tick] = bpm
                elif node.tag == 'note':
                    if any(node.find(tag) is not None for tag in ('chord', 'grace', 'unpitched')):
                        raise ValueError(_BRIDGE_BLOCKED)
                    voices.add(node.findtext('voice', '1').strip())
                    staves.add(node.findtext('staff', '1').strip())
                    length = _tick_amount(node, 'duration', divisions)
                    if node.find('rest') is not None:
                        if active:
                            raise ValueError(_BRIDGE_BLOCKED)
                    else:
                        pitch = node.find('pitch')
                        if pitch is None:
                            raise ValueError(_BRIDGE_BLOCKED)
                        step = pitch.findtext('step', '').strip()
                        octave = pitch.findtext('octave', '').strip()
                        alter = pitch.findtext('alter', '0').strip()
                        offsets = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}
                        if (step not in offsets or not re.fullmatch(r'[0-9]', octave)
                                or not re.fullmatch(r'[+-]?[0-9]{1,2}(?:\.0{1,9})?', alter)):
                            raise ValueError(_BRIDGE_BLOCKED)
                        key = (int(octave) + 1) * 12 + offsets[step] + int(Fraction(alter))
                        if not 0 <= key <= 127:
                            raise ValueError(_BRIDGE_BLOCKED)
                        ties = [tag.get('type') for tag in node.findall('tie')]
                        if len(ties) != len(set(ties)) or set(ties) - {'start', 'stop'}:
                            raise ValueError(_BRIDGE_BLOCKED)
                        identity = (step, int(octave), key)
                        if 'stop' in ties:
                            if active != identity or rows[-1][0] + rows[-1][1] != tick:
                                raise ValueError(_BRIDGE_BLOCKED)
                            rows[-1][1] += length
                        else:
                            if active or (rows and tick < rows[-1][0] + rows[-1][1]):
                                raise ValueError(_BRIDGE_BLOCKED)
                            rows.append([tick, length, key])
                        active = identity if 'start' in ties else None
                    tick += length
                    high_water = max(tick, high_water)
            if repair_cursor and tick < high_water:
                # A terminal backup may place a direction inside the measure.
                # It must not shift the next measure back in LibreSVIP's cursor.
                duration = Fraction(high_water - tick, 480) * divisions
                if duration.denominator != 1:
                    raise ValueError(_BRIDGE_BLOCKED)
                SubElement(SubElement(measure, 'forward'), 'duration').text = str(int(duration))
            measure_start = high_water
        if active or len(voices) > 1 or len(staves) > 1:
            raise ValueError(_BRIDGE_BLOCKED)
        result.append(rows)
    return result, [(pos, float(bpm)) for pos, bpm in sorted(tempos.items())]
