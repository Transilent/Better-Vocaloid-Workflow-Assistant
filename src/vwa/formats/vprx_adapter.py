"""VOCALOID7 archive support on top of the existing VOCALOID score geometry."""

import bisect
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from vwa.app.common import file_hash, native_path
from vwa.app.vwa_io import publish_without_overwrite
from vwa.formats import vpr_adapter as vpr


MAX_FILE_BYTES = vpr.MAX_FILE_BYTES
CONTROLLER_NAMES = vpr.CONTROLLER_NAMES
apply_manual_pitch = vpr.apply_manual_pitch
write_candidate = vpr.write_candidate


class Layout(vpr.Layout):
    format = 'vprx'
    versions = (7,)
    style_only = 'VPRX 支持「保留原表现」下的 DYN 力度和 PIT 音高弯曲。'


def read(source):
    data = vpr.read(source)
    version = data.get('version')
    if not isinstance(version, dict) or type(version.get('major')) is not int or version['major'] < 7:
        raise ValueError('VPRX 需要 VOCALOID7 及以上工程。')
    return data


def process_project(data, options, *, cancel=lambda: None, progress=lambda text: None, layout=None):
    return vpr.process_project(data, options, cancel=cancel, progress=progress, layout=layout or Layout(data))


def selected_indices(data, options, *, layout=None):
    return vpr.selected_indices(data, options, layout=layout or Layout(data))


def extract_wav(source, member_name, destination, source_sha, track, part):
    """Publish a verified companion WAV without interpreting its archive path on disk."""
    if not isinstance(member_name, str) or not member_name:
        raise ValueError('VPRX 伴奏缺少有效的内嵌 WAV。')
    with vpr._archive(source) as archive:
        vpr._members(archive)
        member = archive.NameToInfo.get(f'Project/Audio/{member_name}')
        if member is None or member.is_dir():
            raise ValueError('VPRX 伴奏缺少有效的内嵌 WAV。')
        target = destination / f'vwa-vprx-{source_sha[:20]}-{track + 1}-{part + 1}.wav'
        pending = None
        try:
            with NamedTemporaryFile(dir=native_path(destination), prefix='.vwa-vprx-', delete=False) as output:
                pending = Path(output.name)
                with archive.open(member) as stream:
                    shutil.copyfileobj(stream, output, 1024**2)
            # A retry may reuse identical media published by a previous conversion.
            digest = file_hash(pending)
            if not publish_without_overwrite(pending, target):
                if target.is_symlink() or file_hash(target) != digest:
                    raise ValueError('VPRX 伴奏目标文件已存在且内容不同。')
            return target
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)


_VPR_TAIL_PADDING_TICKS = 1920
_VPR_SPIKE_MAX_SPAN_TICKS = 15
_VPR_SPIKE_JUMP_CENTS = 250.0
_VPR_SPIKE_RETURN_CENTS = 80.0
_VPR_RAMP_MIN_CENTS = 120.0
_VPR_RELEASE_RAMP_TICKS = 24
_VPR_ATTACK_RAMP_TICKS = 20
_VPR_RAMP_STEPS = 4


def _dedupe_controller(events, *, low, high, default):
    """Sort by tick (keeping the last event per tick), clamp, and drop redundant flat runs."""
    by_pos = {}
    for ev in events:
        pos = max(0, int(ev.get('pos', 0)))
        val = max(low, min(high, int(ev.get('value', default))))
        by_pos[pos] = val
    cleaned = []
    for pos in sorted(by_pos):
        val = by_pos[pos]
        if cleaned and cleaned[-1]['value'] == val:
            continue
        cleaned.append({'pos': pos, 'value': val})
    if not cleaned:
        return []
    if cleaned[0]['pos'] > 0 and cleaned[0]['value'] == default:
        cleaned[0]['pos'] = 0
    return cleaned


def _pit_to_cents(value, pbs):
    denom = 8191.0 if value >= 0 else 8192.0
    return (value / denom) * (pbs * 100.0)


def _cents_to_pit(cents, pbs):
    if pbs <= 0:
        return 0
    denom = 8191.0 if cents >= 0 else 8192.0
    return max(-8192, min(8191, int(round(cents / (pbs * 100.0) * denom))))


def _sanitize_vpr_part(part, *, tail_padding_ticks=_VPR_TAIL_PADDING_TICKS):
    """Clean LibreSVIP VPR/VPRX vocal part controllers, singingSkill, and tail boundary.

    Preserves every note's (pos, duration, number, lyric, phoneme) untouched for round-trip parity.
    """
    notes = part.get('notes') or []
    controllers = part.get('controllers') or []
    if not notes and not controllers:
        return

    pit_ctrl = next((c for c in controllers if c.get('name') == vpr.PIT), None)
    pbs_ctrl = next((c for c in controllers if c.get('name') == vpr.PBS), None)

    pbs_events = (
        _dedupe_controller(pbs_ctrl.get('events') or [], low=1, high=24, default=2)
        if pbs_ctrl is not None else []
    )
    pit_events = (
        _dedupe_controller(pit_ctrl.get('events') or [], low=-8192, high=8191, default=0)
        if pit_ctrl is not None else []
    )

    def _pbs_lookup(events):
        positions = [e['pos'] for e in events]
        values = [e['value'] for e in events]

        def at(tick):
            idx = bisect.bisect_right(positions, tick) - 1
            return values[idx] if idx >= 0 else 2

        return at

    pbs_at = _pbs_lookup(pbs_events)

    # 1. Remove isolated single-event pitch spikes (>250c excursion returning within 80c in <=15 ticks).
    if len(pit_events) >= 3:
        smoothed = [dict(pit_events[0])]
        for i in range(1, len(pit_events) - 1):
            prev_e, curr_e, next_e = smoothed[-1], pit_events[i], pit_events[i + 1]
            span = next_e['pos'] - prev_e['pos']
            if 0 < span <= _VPR_SPIKE_MAX_SPAN_TICKS and prev_e['value'] != 0 and next_e['value'] != 0:
                cp = _pit_to_cents(prev_e['value'], pbs_at(prev_e['pos']))
                cc = _pit_to_cents(curr_e['value'], pbs_at(curr_e['pos']))
                cn = _pit_to_cents(next_e['value'], pbs_at(next_e['pos']))
                if abs(cc - cp) > _VPR_SPIKE_JUMP_CENTS and abs(cn - cp) <= _VPR_SPIKE_RETURN_CENTS:
                    frac = (curr_e['pos'] - prev_e['pos']) / float(span)
                    interp_c = cp + (cn - cp) * frac
                    smoothed.append({'pos': curr_e['pos'], 'value': _cents_to_pit(interp_c, pbs_at(curr_e['pos']))})
                    continue
            smoothed.append(dict(curr_e))
        smoothed.append(dict(pit_events[-1]))
        pit_events = _dedupe_controller(smoothed, low=-8192, high=8191, default=0)

    # 2. Shift PBS transitions safely into adjacent zero-PIT ticks so PBS never changes while PIT != 0.
    if pbs_events and pit_events:
        pit_pos = [e['pos'] for e in pit_events]
        pit_val = [e['value'] for e in pit_events]

        def pit_before(tick):
            idx = bisect.bisect_left(pit_pos, tick) - 1
            return pit_val[idx] if idx >= 0 else 0

        pit_map = {e['pos']: e['value'] for e in pit_events}
        adjusted_pbs = []
        for i, ev in enumerate(pbs_events):
            t, new_pbs = ev['pos'], ev['value']
            prev_pbs_t = adjusted_pbs[-1]['pos'] if adjusted_pbs else -1
            if t > 0 and (t in pit_map and pit_map[t] != 0 or pit_before(t) != 0):
                if pit_before(t) == 0:
                    # Step back into the preceding zero span (up to attack ramp room) so ramps stay under new_pbs.
                    idx = bisect.bisect_left(pit_pos, t) - 1
                    zero_floor = (pit_pos[idx] + 1) if idx >= 0 else 0
                    candidate = max(zero_floor, prev_pbs_t + 1, t - _VPR_ATTACK_RAMP_TICKS - 1)
                    t = candidate if candidate < t else (t - 1 if t - 1 > prev_pbs_t else t)
                elif t >= 2 and t - 2 > prev_pbs_t:
                    pit_map[t - 2] = 0
                    pit_map[t - 1] = 0
                    t = t - 1
                else:
                    pit_map[t - 1] = 0
            adjusted_pbs.append({'pos': t, 'value': new_pbs})
        pbs_events = _dedupe_controller(adjusted_pbs, low=1, high=24, default=2)
        pit_events = _dedupe_controller(
            [{'pos': t, 'value': v} for t, v in sorted(pit_map.items())],
            low=-8192, high=8191, default=0,
        )
        pbs_at = _pbs_lookup(pbs_events)

    # 3. Softly ramp abrupt >120c jumps to/from 0 across silent/unvoiced gaps (never invading adjacent notes or PBS transitions).
    if len(pit_events) >= 2:
        note_starts = sorted(int(n['pos']) for n in notes)
        note_ends = sorted(int(n['pos']) + int(n['duration']) for n in notes)
        pbs_ticks = [e['pos'] for e in pbs_events]
        extra_pit = {}
        for i, ev in enumerate(pit_events):
            pos, val = ev['pos'], ev['value']
            prev_ev = pit_events[i - 1] if i > 0 else None
            next_ev = pit_events[i + 1] if i + 1 < len(pit_events) else None

            # Release snap: non-zero -> 0
            if val == 0 and prev_ev is not None and prev_ev['value'] != 0 and pos - prev_ev['pos'] <= 10:
                prev_pbs = pbs_at(prev_ev['pos'])
                prev_c = _pit_to_cents(prev_ev['value'], prev_pbs)
                if abs(prev_c) > _VPR_RAMP_MIN_CENTS:
                    gap_end = next_ev['pos'] - 1 if next_ev is not None else pos + _VPR_RELEASE_RAMP_TICKS
                    ns_idx = bisect.bisect_right(note_starts, pos)
                    if ns_idx < len(note_starts):
                        gap_end = min(gap_end, note_starts[ns_idx] - 1)
                    pb_idx = bisect.bisect_right(pbs_ticks, pos)
                    if pb_idx < len(pbs_ticks):
                        gap_end = min(gap_end, pbs_ticks[pb_idx] - 1)
                    ramp_len = min(_VPR_RELEASE_RAMP_TICKS, gap_end - pos)
                    if ramp_len >= 4:
                        for step in range(1, _VPR_RAMP_STEPS + 1):
                            t = pos + int(round(ramp_len * (step - 1) / _VPR_RAMP_STEPS))
                            frac = 1.0 - (step / float(_VPR_RAMP_STEPS + 1))
                            extra_pit[t] = _cents_to_pit(prev_c * frac, prev_pbs)
                        extra_pit[pos + ramp_len] = 0

            # Attack snap: 0 -> non-zero
            if val != 0 and (prev_ev is None or prev_ev['value'] == 0):
                zero_start = prev_ev['pos'] if prev_ev is not None else 0
                curr_pbs = pbs_at(pos)
                curr_c = _pit_to_cents(val, curr_pbs)
                if abs(curr_c) > _VPR_RAMP_MIN_CENTS and pos - zero_start >= 8:
                    ne_idx = bisect.bisect_left(note_ends, pos) - 1
                    gap_start = max(zero_start + 1, (note_ends[ne_idx] + 1) if ne_idx >= 0 else 0)
                    pb_idx = bisect.bisect_right(pbs_ticks, pos) - 1
                    if pb_idx >= 0:
                        gap_start = max(gap_start, pbs_ticks[pb_idx] + 1)
                    ramp_len = min(_VPR_ATTACK_RAMP_TICKS, pos - gap_start)
                    if ramp_len >= 4 and pbs_at(pos - ramp_len) == curr_pbs:
                        for step in range(1, _VPR_RAMP_STEPS):
                            t = pos - ramp_len + int(round(ramp_len * step / _VPR_RAMP_STEPS))
                            frac = step / float(_VPR_RAMP_STEPS)
                            extra_pit.setdefault(t, _cents_to_pit(curr_c * frac, curr_pbs))

        if extra_pit:
            merged = {e['pos']: e['value'] for e in pit_events}
            merged.update(extra_pit)
            pit_events = _dedupe_controller(
                [{'pos': t, 'value': v} for t, v in sorted(merged.items())],
                low=-8192, high=8191, default=0,
            )

    if pit_ctrl is not None:
        pit_ctrl['events'] = pit_events
    if pbs_ctrl is not None:
        pbs_ctrl['events'] = pbs_events
    if controllers:
        part['controllers'] = [c for c in controllers if c.get('events')]

    # 4. Disable automatic singingSkill portamento on parts carrying active pitchBend to prevent double-compensation.
    has_active_pit = any(e['value'] != 0 for e in pit_events)
    if has_active_pit:
        for note in notes:
            skill = note.get('singingSkill')
            if isinstance(skill, dict) and skill.get('duration', 0) != 0:
                note['singingSkill'] = {**skill, 'duration': 0}

    # 5. Pad part.duration so the final note release and all trailing controller events fit safely inside the part.
    last_note_end = max((int(n['pos']) + int(n['duration']) for n in notes), default=0)
    max_ctrl_pos = max(
        (int(e['pos']) for c in part.get('controllers', ()) for e in (c.get('events') or ())),
        default=0,
    )
    min_duration = max(int(part.get('duration', 0) or 0), last_note_end + tail_padding_ticks, max_ctrl_pos + 1)
    if min_duration > 0:
        part['duration'] = min_duration


class VprxConverter:
    """Use the pinned LibreSVIP VPR renderer and serialize track-owned V7 voice assignments."""

    @staticmethod
    def dump(path, project, options, *, version=7):
        from libresvip.model.base import InstrumentalTrack
        from libresvip.plugins.vpr.options import OutputOptions
        from libresvip.plugins.vpr.vpr_generator import VocaloidGenerator

        generator = VocaloidGenerator(OutputOptions(**options))
        legacy = generator.generate_project(project)
        data = legacy.model_dump(mode='json', exclude_none=True, by_alias=True)
        # Generated tempo events describe the intended timeline. A legacy
        # default 120 BPM global override silently masks them in the editor.
        data['masterTrack']['tempo']['global']['isEnabled'] = False
        for track in data.get('tracks', ()):
            if track.get('type') == 1:
                continue
            for part in track.get('parts', ()):
                _sanitize_vpr_part(part)
        if version == 7:
            data.pop('vender', None)
            data['version'] = {'major': 7, 'minor': 0, 'revision': 0}
            data['masterTrack']['isAllAudioEffectsBypassed'] = False
        for track in data['tracks'] if version == 7 else ():
            track['soloState'] = int(track.pop('isSoloMode', False))
            track['isTrackOn'] = True
            track['isAllAudioEffectsBypassed'] = False
            if track['type'] == 1:
                continue
            parts = track['parts']
            voice = parts[0].get('aiVoice' if track['type'] == 2 else 'voice') if parts else None
            if voice is not None:
                track['voice'] = voice
            for part in parts:
                for key in ('aiVoice', 'voice', 'secondaryVoice'):
                    part.pop(key, None)
                for note in part.get('notes', ()):
                    note.pop('isAiVibratoEnabled', None)
        # Reject audio the pinned converter cannot embed, including conflicting basenames.
        sources = [Path(track.audio_file_path).resolve() for track in project.track_list
                   if isinstance(track, InstrumentalTrack)]
        if (len({source.name.casefold() for source in sources}) != len(set(sources))
                or sum(track['type'] == 1 for track in data['tracks']) != len(sources)):
            raise ValueError('VOCALOID 伴奏导出需要可读取的 44.1 kHz、16 位 WAV，且不同文件不得同名。')
        with ZipFile(path, 'w') as archive:
            archive.writestr(vpr.SEQUENCE, json.dumps(data, ensure_ascii=False, allow_nan=False))
            for name, source in generator.wav_paths.items():
                archive.write(source, f'Project/Audio/{name}')
        (read if version == 7 else vpr.read)(path)
        with ZipFile(path) as archive:
            for name, source in generator.wav_paths.items():
                with archive.open(f'Project/Audio/{name}') as audio:
                    if hashlib.file_digest(audio, 'sha256').hexdigest() != file_hash(source):
                        raise ValueError('VOCALOID 内嵌伴奏校验失败，未写出这个文件。')
