"""Clipboard adapter for https://github.com/ExpressiveLabs/commonnote#fields
and https://github.com/ExpressiveLabs/commonnote/blob/main/src/lib.rs.

The identifier is literal, start is absolute and length is in header.resolution
units per quarter. No standard tempo, meter or version field exists. Host extra
data is opaque. VWA applies its own project clock at each note boundary.
"""
from __future__ import annotations

import json

_MAX_BYTES = 4 * 1024 * 1024
_MAX_NOTES = 4096


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate JSON key')
    return result


def _integer(value, field, low=1, high=2**63 - 1):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'Invalid commonnote {field}')
    return value


def parse_commonnote(raw: str | dict) -> dict:
    """Validate an untrusted clipboard value within the editor's note budget."""
    try:
        if isinstance(raw, str):
            if len(raw) > _MAX_BYTES or len(raw.encode()) > _MAX_BYTES:
                raise ValueError('Clipboard too large')
            raw = json.loads(raw, object_pairs_hook=_object)
        if not isinstance(raw, dict) or raw.get('identifier') != 'commonnote':
            raise ValueError('Missing commonnote identifier')
        header, notes = raw.get('header'), raw.get('notes')
        if not isinstance(header, dict):
            raise ValueError('Missing commonnote header')
        _integer(header.get('resolution'), 'resolution')
        for key in ('language', 'origin'):
            if header.get(key) is not None and not isinstance(header[key], str):
                raise ValueError(f'Invalid commonnote {key}')
        if not isinstance(notes, list) or not 1 <= len(notes) <= _MAX_NOTES:
            raise ValueError('Invalid commonnote note count')
        for row in notes:
            if not isinstance(row, dict) or not isinstance(row.get('label'), str) or len(row['label']) > 4096:
                raise ValueError('Invalid commonnote note or label')
            _integer(row.get('start'), 'start', -(2**63))
            _integer(row.get('length'), 'length')
            _integer(row.get('pitch'), 'pitch', 0, 127)
        if len(json.dumps(raw, ensure_ascii=False, allow_nan=False).encode()) > _MAX_BYTES:
            raise ValueError('Clipboard too large')
    except (RecursionError, TypeError, OverflowError, UnicodeError) as error:
        raise ValueError('Invalid commonnote JSON') from error
    return raw


def export_commonnote(notes, *, resolution=480) -> dict:
    """Export VWA onset/duration ticks at the supplied PPQ."""
    rows = [{'start': n['onset'], 'length': n['duration'], 'pitch': n['pitch'], 'label': n['lyric']}
            for n in notes]
    return parse_commonnote({'identifier': 'commonnote', 'header': {'resolution': resolution, 'origin': 'VWA'},
                             'notes': rows})


def dumps_commonnote(notes, *, resolution=480) -> str:
    data = parse_commonnote(notes) if isinstance(notes, dict) else export_commonnote(notes, resolution=resolution)
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def from_tuning_notes(notes, clock) -> dict:
    """Convert timeline seconds using a VWA TempoMap, including tempo changes."""
    from vwa.tuning.tuning_clock import SV_QUARTER

    rows = []
    for note in notes:
        onset = clock.to_position(note['start'])
        rows.append(dict(note, onset=onset, duration=clock.to_position(note['end']) - onset))
    return export_commonnote(rows, resolution=SV_QUARTER)


def to_tuning_notes(raw, *, resolution=480) -> list[dict]:
    """Round endpoints independently so adjacent notes stay adjacent."""
    data = parse_commonnote(raw)
    source = data['header']['resolution']
    _integer(resolution, 'resolution')

    def ticks(value):
        return (value * resolution + source // 2) // source

    result = []
    for note in data['notes']:
        start = ticks(note['start'])
        end = ticks(note['start'] + note['length'])
        result.append({'onset': start, 'duration': max(1, end - start),
                       'pitch': note['pitch'], 'lyric': note['label']})
    return result
