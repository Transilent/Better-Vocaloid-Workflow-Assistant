"""Append an independent native vocal track while preserving source records."""
from bisect import bisect_right
from copy import deepcopy
from math import log10
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from vwa.app.common import file_hash
from vwa.formats import project_io
from vwa.tuning.harmony_generator import AUTO_HARMONY_MODES, plan_harmony
from vwa.tuning.tuning_native_pitch import _collect, sample_conversion_pitch

HOSTS = ('svp', 'ustx', 'acep', 'vpr', 'vprx', 'vsqx')


def _renew(row):
    for key in ('uuid', 'id'):
        if isinstance(row.get(key), str):
            row[key] = str(uuid4())
    return row


def _level(data, fmt, part):
    """Read native lead dynamics in dB on the unshifted part clock."""
    if fmt == 'acep':
        from vwa.formats.acep_adapter import _ace_curve
        runs = sorted(_ace_curve(part, 'energy') or (), key=lambda row: row['offset'])
        offsets = [row['offset'] for row in runs]

        def energy(x):
            i = bisect_right(offsets, x)-1
            if i >= 0 and x-offsets[i] < len(runs[i]['values']):
                value = runs[i]['values'][x-offsets[i]]
                if value is not None:
                    return 20*log10(max(.001, value))
            return 0.

        return energy
    if fmt in ('vpr', 'vprx', 'vsqx'):
        from vwa.formats.vpr_adapter import DYN, _curve
        _, lane = _curve(part, DYN)
        events = lane['events'] if lane else []
        xs = [row['pos'] for row in events]
        # Match the adapter's four DYN units per dB gesture and preserve silence.
        levels = [0.] + [(row['value']-64)/4 for row in events]
        return lambda x: levels[bisect_right(xs, x)]
    if fmt == 'ustx':
        from vwa.formats.ustx_adapter import _native_curve
        _, lane, _ = _native_curve(data, part, 'dyn')
        xs = lane['xs'] if lane else []
        ys = [v/10 for v in lane['ys']] if lane else []
    else:
        lane = part.get('parameters', {}).get('loudness') or {}
        points = lane.get('points', [])
        xs, ys = points[::2], points[1::2]

    def interpolate(x):
        if not xs or (fmt == 'ustx' and not xs[0] <= x <= xs[-1]):
            return 0.
        i = bisect_right(xs, x)
        if not i or i == len(xs):
            return ys[0 if not i else -1]
        return ys[i-1] + (ys[i]-ys[i-1])*(x-xs[i-1])/(xs[i]-xs[i-1])

    return interpolate


def _expression(data, fmt, part, placement, rows, step, options):
    """Resample the lead's local contour onto the shortened backing envelopes."""
    damp = options.get('pitch_damp', .65)
    db = options.get('loudness_db', -4.)
    pitch, loud, tension, air = {}, {}, {}, {}
    curves = _collect(data, fmt, part)
    level = _level(data, fmt, part)
    notes = []
    offset = placement.offset
    shift = placement.ref.get('pitchOffset', 0) if fmt == 'svp' else 0
    for index, row in sorted(rows, key=lambda item: item[1].start):
        a, b = (row.start-offset)//step, (row.end-offset)//step
        raw = _renew(deepcopy(part['notes'][index]))
        source = row.source
        old = (source.start_tick-offset)//step
        length = (source.end_tick-source.start_tick)//step
        count = max(2, min(b-a, 4096, max(3, round((source.end_sec-source.start_sec)*32))))
        positions = [old + round(i*(length-1)/(count-1)) for i in range(count)]
        absolute, valid = sample_conversion_pitch(curves, positions, source.pitch-shift)
        for i in range(count):
            fraction = i/(count-1)
            at = a + round(fraction*(b-a-1))
            delta = float(absolute[i]) - (source.pitch-shift)*100 if valid[i] else 0.
            pitch[at] = round(damp*delta, 4)
        for x, envelope in ((a, -1.), ((a+b)//2, 0.), (b-1, -1.5)):
            source_x = old + round((x-a)*(length-1)/max(1, b-a-1))
            loud[x] = max(-48., min(6., level(source_x) + db + envelope))
            if options.get('soften_backing', True):
                tension[x] = -.10 + envelope*.02
                air[x] = .08 - envelope*.02
        if fmt == 'svp':
            raw.update(onset=a, duration=b-a, pitch=row.pitch-shift)
            attrs = raw.get('attributes') or {}
            if isinstance(attrs.get('dF0Vbr'), (int, float)):
                attrs['dF0Vbr'] *= damp
        elif fmt == 'ustx':
            raw.update(position=a, duration=b-a, tone=row.pitch)
            for point in (raw.get('pitch') or {}).get('data', []):
                point['y'] *= damp
            if vib := raw.get('vibrato'):
                vib['depth'] = vib.get('depth', 0)*damp
        elif fmt == 'acep':
            raw.update(pos=a, dur=b-a, pitch=row.pitch)
        else:
            raw.update(pos=a, duration=b-a, number=row.pitch)
            if raw.get('directPitches'):
                direct = {}
                for point in raw['directPitches']:
                    pos = min(b-a-1, max(0, round(point['pos']*(b-a)/length)))
                    direct[pos] = dict(point, pos=pos, value=round(point['value']*damp))
                raw['directPitches'] = [direct[x] for x in sorted(direct)]
            vib = raw.get('vibrato')
            if isinstance(vib, dict) and 'duration' in vib:
                vib['duration'] = round(vib['duration']*damp)
        notes.append(raw)
    return notes, dict(pitchDelta=pitch, loudness=loud, tension=tension, breathiness=air)


def _controllers(channels):
    from vwa.formats.vpr_adapter import BRE, DYN, PIT, PBS, CONTROLLERS
    sensitivity = min(24, max(2, int(max(map(abs, channels['pitchDelta'].values()))/100)+1))
    values = {PBS: {0: sensitivity},
              PIT: {x: y*8192/(100*sensitivity) for x, y in channels['pitchDelta'].items()},
              DYN: {x: 64+4*y for x, y in channels['loudness'].items()},
              BRE: {x: y*127 for x, y in channels['breathiness'].items()}}
    result = []
    for name, points in values.items():
        _, low, high = CONTROLLERS[name]
        events = []
        for x, y in points.items():
            value = min(high, max(low, round(y)))
            if not events or events[-1]['value'] != value:
                events.append(dict(pos=x, value=value))
        if events:
            result.append(dict(name=name, events=events))
    return result


def _write_curves(data, fmt, part, channels):
    if fmt == 'svp':
        part.pop('pitchControls', None)
        part['parameters'] = {name: dict(mode='linear', points=[v for pair in points.items() for v in pair])
                              for name, points in channels.items() if points}
    elif fmt == 'ustx':
        from vwa.formats.ustx_adapter import CHANNELS, REFERENCE_CURVES, declare_reference_curve
        part['curves'] = []
        for abbr, (name, scale, low, high) in (CHANNELS | REFERENCE_CURVES).items():
            if points := channels.get(name):
                declare_reference_curve(data, abbr)
                part['curves'].append(dict(abbr=abbr, xs=list(points),
                                           ys=[min(high, max(low, round(y*scale))) for y in points.values()]))
    elif fmt == 'acep':
        if sum(n['dur'] for n in part['notes']) > 2_000_000:
            raise ValueError('ACEP part exceeds curve capacity')
        params = part['parameters'] = {}
        for name, points in channels.items():
            if not points:
                continue
            values = []
            for x, y in points.items():
                value = y/100 if name == 'pitchDelta' else 10**(y/20) if name == 'loudness' else 1+y
                values.append((x, value))
            # ACE data runs have one sample per tick. Interpolate only within sung notes.
            runs = params['energy' if name == 'loudness' else name] = []
            i = 0
            for note in part['notes']:
                start, length = note['pos'], note['dur']
                samples = []
                for x in range(start, start+length):
                    while i+1 < len(values) and values[i+1][0] <= x:
                        i += 1
                    a, y = values[i]
                    if i+1 < len(values):
                        b, z = values[i+1]
                        y += (z-y)*(x-a)/(b-a)
                    samples.append(round(y, 6))
                runs.append(dict(type='data', offset=start, values=samples))
    else:
        part['controllers'] = _controllers(channels)


class NoEligibleHarmonyNotes(ValueError):
    """The selected track contains no usable harmony notes."""


def apply_auto_harmony(path, mode):
    """Verify each addition before replacing a pending preparation output."""
    from vwa.app.vwa_io import replace_file

    if mode not in AUTO_HARMONY_MODES:
        raise ValueError('Invalid automatic harmony mode')
    if mode == 'none' or path.suffix[1:].lower() not in HOSTS:
        return {}
    modes = ('upper_3rd', 'lower_3rd') if mode == 'dual_3rd' else (mode,)
    names = []
    report = dict(auto_harmony_mode=mode, harmony_tracks=names, harmony_note_count=0)
    current = path
    with TemporaryDirectory(dir=path.parent, ignore_cleanup_errors=True) as folder:
        for interval in modes:
            candidate = Path(folder) / (interval + path.suffix)
            try:
                summary = write_harmony(project_io.read_source(current), candidate, track_index=0, mode=interval)
            except NoEligibleHarmonyNotes:
                report['harmony_warning'] = 'no_eligible_notes'
                break
            names.append(summary['track_name'])
            report['harmony_note_count'] += summary['note_count']
            current = candidate
        if names:
            replace_file(current, path)
    report['harmony_track_count'] = len(names)
    return report


def append_harmony(snapshot, **options):
    fmt = snapshot.format
    if fmt not in HOSTS:
        raise ValueError('Unsupported harmony host')
    planned, summary = plan_harmony(snapshot.score, **options)
    if not planned:
        raise NoEligibleHarmonyNotes('No eligible harmony notes')
    data = project_io.copy_project_data(snapshot.data)
    layout = snapshot.score.geometry[1]
    index = options.get('track_index', 0)
    number = summary['track_index']
    name = summary['track_name']
    selected = {n.source.id: n for n in planned}
    root = data['project'] if fmt == 'acep' else layout.sequence if fmt == 'vsqx' else data
    track = _renew(deepcopy(root['tracks'][index]))
    track['track_name' if fmt == 'ustx' else 'name'] = name
    if isinstance(track.get('id'), int):
        track['id'] = max(t['id'] for t in root['tracks'] if isinstance(t.get('id'), int)) + 1
    if 'dispOrder' in track:
        track['dispOrder'] = number
    if fmt == 'svp':
        track['groups'] = []
        track['mainGroup'] = dict(uuid=str(uuid4()), notes=[], parameters={})
        track.setdefault('mainRef', {})['groupID'] = track['mainGroup']['uuid']
    elif fmt != 'ustx':
        field = 'patterns' if fmt == 'acep' else 'parts'
        track[field] = []
    xml_parts = {}
    for place in layout.tracks[index].placements:
        rows = [(n.index, selected[identity]) for n in place.notes
                if (identity := f'{index}:{place.key}:{n.index}') in selected]
        if not rows:
            continue
        original = (layout.sequence['tracks'][index]['parts'][place.index] if fmt == 'vsqx'
                    else layout.native.parts[index, place.key].raw)
        part = _renew(deepcopy(original))
        if fmt in ('vpr', 'vprx'):
            part.pop('directPitches', None)
        part['notes'], channels = _expression(data, fmt, original, place, rows, layout.clock.step, options)
        _write_curves(data, fmt, part, channels)
        if fmt == 'svp':
            part['uuid'] = str(uuid4())
            ref = _renew(dict(place.ref, groupID=part['uuid']))
            if place.reference_index is None:
                track.update(mainGroup=part, mainRef=ref)
            else:
                data.setdefault('library', []).append(part)
                track['groups'].append(ref)
        elif fmt == 'ustx':
            part['track_no'] = number
            data['voice_parts'].append(part)
        elif fmt == 'vsqx':
            xml_parts[place.index] = (part, rows)
        else:
            track[field].append(part)
    if fmt == 'vsqx':
        from vwa.formats.vsqx_adapter import append_vocal_track
        data = append_vocal_track(data, index, name, xml_parts, options.get('pitch_damp', .65))
    else:
        root['tracks'].append(track)
    return data, summary


def write_harmony(snapshot, destination, **options):
    data, summary = append_harmony(snapshot, **options)
    adapter = project_io.native_adapter(snapshot.format)
    path = Path(destination)
    if file_hash(snapshot.path) != snapshot.sha256:
        raise ValueError('Source changed during harmony generation')
    with path.open('x+b') as stream:
        if snapshot.format in ('vpr', 'vprx'):
            adapter.write_candidate(snapshot.path, stream, data, snapshot.data, cancel=lambda: None)
        else:
            stream.write(adapter.encode(data, snapshot.path.read_bytes()))
    tracks = project_io.read_source(path).score.tracks
    if (tracks[:-1] != snapshot.score.tracks or len(tracks[-1].notes) != summary['note_count']
            or tracks[-1].name != summary['track_name'] or file_hash(snapshot.path) != snapshot.sha256):
        raise ValueError('Harmony round-trip validation failed')
    return summary
