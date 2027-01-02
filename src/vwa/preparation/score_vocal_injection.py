"""Transfer a performance to native curve lanes without rewriting any score notes."""
from dataclasses import dataclass
import json
from shutil import copyfile
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np

from vwa.analysis import score_matching as matching
from vwa.analysis.phrase_segmenter import segment_vocal_phrases
from vwa.analysis.vocal_analyzer import infer_pitch
from vwa.analysis.vocal_structure import segment_vocal_notes
from vwa.app.vwa_io import atomic_json, file_hash, replace_file
from vwa.formats.conversion_registry import FORMAT_SPECS
from vwa.formats.edit_ir import music_time_to_ticks
from vwa.formats.host_capabilities import inspect_project_capabilities, negotiate_expression, requested_expression
from vwa.formats.project_io import native_adapter, read_source
from vwa.formats.svp_adapter import visible_local_range
from vwa.formats.svp_curve_codec import DEFAULT_REGISTRY
from vwa.tuning.curve_fit import editable_budget, editable_tolerance, fit_editable_curve
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.expression_proposal import build_track_expression_proposal
from vwa.tuning.score_edit_engine import ScoreEditEngine
from vwa.tuning.tuning_expression_helpers import density_settings
from vwa.tuning.tuning_pitch_math import simplify


@dataclass(frozen=True)
class _Note:
    start: float
    end: float
    pitch: float
    lyric: str


def _signature(score):
    return tuple(tuple(tuple((n.start, n.end-n.start, n.pitch_cents, n.lyric) for n in p.notes)
                       for p in t.placements) for t in score.tracks)


def _pitch(path, provider):
    result = provider(path) if provider else infer_pitch(path, lambda: None, lambda _: None)
    if isinstance(result, tuple):
        midi, step = result
        mask = None
    else:
        if isinstance(result, dict):
            result = SimpleNamespace(**result)
        midi, step = result.midi_pitch, result.time_step_seconds
        mask = getattr(result, 'voiced_mask', None)
    midi = np.array(midi, dtype=float, copy=True)
    if mask is not None:
        midi[~np.asarray(mask, dtype=bool)] = np.nan
    midi[midi <= 0] = np.nan
    if not np.isfinite(step) or step <= 0 or midi.ndim != 1 or np.isfinite(midi).sum() < 20:
        raise ValueError('Insufficient voiced reference audio')
    return midi, float(step)


def _alignment(midi, step, lane):
    # Center the search on the observed register even for non-octave transpositions.
    delta = int(round(np.nanmedian(midi) - np.median([n.pitch for n in lane.notes])))
    fits = []
    for key in {0, (delta + 6) % 12 - 6}:
        fit = matching.estimate_score_offset_and_octave(midi-key, step, lane.notes)
        fits.append((fit, key))
    fit, key = max(fits, key=lambda row: (row[0]['confidence'] * row[0]['coverage'],
                                           -row[0]['median_err'], -abs(row[1])))
    offset, octave = fit['offset'], fit['octave']
    mismatch = matching.detect_track_key_mismatch(midi, step, lane.notes, score_offset=offset,
                                                  current_octave=octave)
    transpose = mismatch['shift_semitones'] if mismatch else -key
    if mismatch:
        octave = mismatch['target_octave']
    return dict(global_offset_s=offset, transpose_semitones=transpose, octave_shift=octave,
                confidence=fit['confidence'], coverage=fit['coverage'])


def _alignment_warnings(confidence, audio_seconds, score_seconds, score_coverage=None):
    # Coverage is measured on the audio side. A short unrelated clip can
    # score perfect coverage against a small fragment of a much longer song.
    short = audio_seconds < .1 * score_seconds
    warnings = []
    if confidence < (.8 if short else .6):
        warnings.append(
            f'Low alignment confidence ({confidence:.3f}). Review the reference and score alignment before use.'
        )
    elif confidence < .8:
        warnings.append('Low alignment confidence. Review the reference and score before use.')
    if score_coverage is not None and score_coverage < .35:
        warnings.append(f'Low score coverage ({score_coverage:.1%}). Review the matched score regions before use.')
    return warnings


def _warp(phrase, notes, midi, step, vocals, offset, lanes, lane):
    shifted = matching.shift_score_notes(notes, offset=offset)
    lag, _, _, _ = matching.estimate_phrase_score_shift(
        midi, step, shifted, phrase.start+offset-.3, phrase.end+offset+.3)
    local = [v for v in vocals if phrase.start+offset-lag <= (v.start+v.end)/2 < phrase.end+offset-lag]
    def project(a, b):
        return a+lag-offset, b+lag-offset
    matches = matching.match_vocal_to_score(local, notes, time_to_output=project)
    anchors = matching.midi_timing_anchors(local, notes, track_offset=-offset, coarse_shift=lag)
    harmony = matching.detect_harmony_phrases(local, lanes[0].notes, time_to_output=project) if lane != lanes[0] else {}
    score = SimpleNamespace(lanes=lanes, offset=offset-lag)
    hits = [matching.match_note_across_lanes(v, score) for v in local]
    pairs = []
    for _, onset, vocal in anchors:
        if not pairs or (onset > pairs[-1][0] and vocal > pairs[-1][1]):
            pairs.append((onset, vocal))
    def warp(times):
        if not pairs:
            return times + offset - lag
        x, y = np.transpose(pairs)
        return times + offset + np.interp(times, x, y-x)
    report = dict(phrase_id=phrase.phrase_id, track_id=lane.id, start=phrase.start, end=phrase.end,
                  source_tier=phrase.source_tier, shift_s=lag, anchors=pairs,
                  matched_notes=sum(m.score_note is not None for m in matches),
                  harmony_notes=len(harmony), lane_hits=sum(bool(h and h['laneId'] == lane.id) for h in hits))
    return warp, report


def _measure(path, notes, strength, options, analyzer, fmt):
    from vwa.tuning import vocal_expression, vocal_timbre
    intervals = [(a, b) for a, b, _ in notes]
    if analyzer:
        result = analyzer(path, intervals, strength)
        if hasattr(result, 'curves'):
            return {k: {'points': c.points()} for k, c in result.curves.items()}
        if 'points' in result:
            return {'dynamics': result}
        return result.get('parameters', result)
    if fmt == 'acep' and options.get('reference_falsetto'):
        # ACE reports falsetto separately from the ordinary timbre parameters.
        from vwa.tuning.tuning_sources import _analyze_reference
        return _analyze_reference({'path': path}, [(*note, {}) for note in notes],
                                  dict(options, dynamics_strength=strength), fmt, None,
                                  cancel=lambda: None, cache=None)
    measured = {}
    if options['reference_dynamics']:
        measured['dynamics'] = vocal_expression.analyze(path, intervals, strength, preserve_samples=True)
    chosen = vocal_timbre.settings(options)
    if chosen:
        measured.update(vocal_timbre.analyze(path, notes, strength, chosen, preserve_samples=True)['parameters'])
    return measured


def _native_values(fmt, channel, values, pitch):
    if channel == 'pitchDelta':
        return pitch + values/100 if fmt == 'acep' else values
    if fmt == 'ustx':
        from vwa.formats.ustx_adapter import CHANNELS, REFERENCE_CURVES
        _, scale, low, high = (CHANNELS | REFERENCE_CURVES)[channel]
        return np.clip(values*scale, low, high)
    if fmt in ('vpr', 'vprx', 'vsqx'):
        return np.clip(64+values*4 if channel == 'dynamics' else values*64, 0, 127)
    if fmt == 'acep':
        if channel == 'energy':
            return np.clip(10**(values/20), 0, 2)
        if channel == 'falsetto':
            return np.clip(values, 0, 1)
        low, high = (.7, 1.5) if channel == 'tension' else (.2, 2.5)
        return 1 + np.clip(values, -1, 1) * np.where(values >= 0, high-1, 1-low)
    return values


def _compile(fmt, clock, ppq, placement, note, times, channel, values, density):
    ticks = [music_time_to_ticks(clock.to_position(float(t))-placement.time_offset, ppq) for t in times]
    native = _native_values(fmt, channel, values, note.pitch_cents/100 - placement.pitch_offset)
    points = sorted({int(t): float(v) for t, v in zip(ticks, native) if t >= 0 and np.isfinite(v)}.items())
    if not points:
        return None
    if density == 'editable':
        tolerance = editable_tolerance(channel, fmt)
        budget = editable_budget(channel)
        # ACE stores linear gain. Measure the energy error in dB before encoding.
        samples = ([(x, 20*np.log10(max(y, 1e-12))) for x, y in points]
                   if fmt == 'acep' and channel == 'energy' else points)
        sparse = simplify(samples, tolerance)
        if len(sparse) > budget:
            fit = fit_editable_curve(*zip(*samples), channel=channel, mode='linear',
                                     tolerance=tolerance, max_anchors=budget, enforce_budget=True)
            keep = {k.time for k in fit.anchors}
        else:
            keep = {x for x, _ in sparse}
        points = [(x, y) for x, y in points if x in keep]
    payload = dict(placement_id=placement.placement_id, channel=channel, anchors=points)
    if fmt == 'acep' and channel == 'pitchDelta':
        payload['value_basis'] = 'absolute_pitch'
    return EditOperation('set_anchors', payload)


_EXPRESSION_OPTION_ALIASES = {
    'pitch': 'export_pitch',
    'loudness': 'reference_dynamics',
    'dynamics': 'reference_dynamics',
    'tension': 'reference_tension',
    'breathiness': 'reference_breathiness',
    'voicing': 'reference_voicing',
    'mouthOpening': 'reference_mouth_opening',
    'mouth_opening': 'reference_mouth_opening',
    'falsetto': 'reference_falsetto',
    'phoneme_timing': 'reference_phoneme_timing',
    'auto_breath': 'reference_auto_breath',
}


def _normalize_expression_options(raw):
    opts = {'reference_dynamics': True}
    if not raw:
        return opts
    for key, value in raw.items():
        mapped = _EXPRESSION_OPTION_ALIASES.get(key)
        if mapped and mapped not in raw:
            opts[mapped] = value
    opts.update(raw)
    return opts


def inject_reference_vocal_to_score(score_path, audio_path=None, output_path=None, *, voice_sources=None,
                                    target_format=None, strength=.6, expression_options=None,
                                    expression_density='editable', reference_cues=None, raw_lyrics='',
                                    pitch_provider=None, expression_analyzer=None, receipt_path=None,
                                    auto_harmony_mode='none'):
    """Return a verified receipt. Offset maps score to audio, transpose corrects the vocal.

    A pitch provider takes a path and returns PitchResult or (MIDI array, step).
    An expression analyzer takes (path, audio intervals, strength) and returns measurements.
    """
    source, output = Path(score_path).resolve(), Path(output_path).resolve()
    receipt = Path(receipt_path or output.with_name('injection_receipt.json')).resolve()
    if receipt in (source, output) or source == output:
        raise ValueError('Choose an output score path distinct from the source and receipt')
    if not 0 < strength <= 1:
        raise ValueError('Expected a positive strength up to one')
    density_settings({'expression_density': expression_density})
    snapshot = read_source(source)
    fmt = (target_format or output.suffix).lower().lstrip('.')
    if (fmt != snapshot.format or fmt not in DEFAULT_REGISTRY.list() or
            not any(s.id == fmt and output.suffix.lower() in s.extensions and s.can_write for s in FORMAT_SPECS)):
        raise ValueError('Exact preservation requires a same-format native curve codec')
    score = snapshot.score.to_editable_score()
    original = _signature(score)
    clock = snapshot.score.geometry[1].clock
    lanes = []
    for index, track in enumerate(score.tracks):
        bindings = [(p, n) for p in track.placements for n in p.notes if n.lyric.lower() != 'br']
        bindings.sort(key=lambda pair: pair[1].start)
        if bindings:
            notes = [_Note(clock.to_seconds(n.start), clock.to_seconds(n.end), n.pitch_cents/100, n.lyric)
                     for _, n in bindings]
            lanes.append(SimpleNamespace(id=str(index), name=track.name, notes=notes, bindings=bindings))
    sources = dict(voice_sources or {})
    if audio_path:
        sources.setdefault('lead', audio_path)
    if not sources or not lanes:
        raise ValueError('A singing track and a reference vocal are required')
    options = _normalize_expression_options(expression_options)
    ops, reports, alignments, used, written, extra_warnings = [], [], [], set(), set(), []
    caps = inspect_project_capabilities(snapshot.data, fmt, sv2_native=snapshot.score.geometry[1].sv2 if fmt == 'svp' else None)
    wanted = requested_expression(options)
    for voice, path in sorted(sources.items(), key=lambda pair: pair[0] != 'lead'):
        midi, step = _pitch(Path(path), pitch_provider)
        available = [lane for lane in lanes if lane.id not in used]
        if not available:
            if voice != 'lead' and alignments:
                extra_warnings.append('工程中只有 1 条演唱轨，已跳过和声注入并保留主唱曲线注入结果。')
                continue
            from vwa.app.i18n import tr
            raise ValueError(tr('工程中没有可用的演唱轨。'))
        preferred = [lane for lane in available if matching._part_bucket(lane.name) in
                     (('lead',) if voice in ('vocals', 'lead') else ('high', 'low', 'harmony'))]
        candidates = [(lane, _alignment(midi, step, lane)) for lane in preferred or available]
        lane, fit = max(candidates, key=lambda pair: (pair[1]['confidence'], pair[1]['coverage'],
                                                      -abs(pair[1]['transpose_semitones'])))
        duration = max(n.end for n in lane.notes) - lane.notes[0].start
        used.add(lane.id)
        covered = set()
        corrected = midi + fit['transpose_semitones'] - fit['octave_shift']
        vocals = segment_vocal_notes(corrected, step)
        phrases = segment_vocal_phrases(lane.notes, cues=reference_cues, raw_text=raw_lyrics,
                                        bpm=clock.bpms[0], track_id=lane.id)
        regions, intervals = [], []
        for phrase in phrases:
            notes = [lane.notes[i] for i in phrase.note_ids]
            warp, report = _warp(phrase, notes, corrected, step, vocals, fit['global_offset_s'], lanes, lane)
            reports.append(report)
            for i in phrase.note_ids:
                note = lane.notes[i]
                a, b = max(phrase.start, note.start), min(phrase.end, note.end)
                if b <= a:
                    continue
                intervals.append((float(warp(a)), float(warp(b)), note.pitch-fit['transpose_semitones']+fit['octave_shift']))
                regions.append((i, a, b, warp))
        measured = _measure(path, intervals, strength, options, expression_analyzer, fmt)
        proposal = build_track_expression_proposal(int(lane.id), lane.name, path, strength, measured)
        grid = np.arange(len(midi)) * step
        for i, a, b, warp in regions:
            place, binding = lane.bindings[i]
            times = np.arange(a, b, step)
            sample = warp(times)
            pitch = np.interp(sample, grid, corrected, left=np.nan, right=np.nan)
            delta = (pitch - lane.notes[i].pitch)*100
            valid = np.isfinite(delta) & (np.abs(delta) <= 250)
            if not valid.any():
                continue
            # Count score-side frames once, even when phrases or notes overlap.
            first_frame = round((a - lane.notes[0].start) / step)
            covered.update(first_frame + np.flatnonzero(valid))
            controls = {}
            if options.get('export_pitch', True):
                controls['pitchDelta'] = times[valid], delta[valid]*strength, 'pitch'
            for name, curve in proposal.curves.items():
                feature = caps.features.get(name)
                if (not wanted.get(name) or not feature or feature.status != 'direct' or not curve.times):
                    continue
                values = np.interp(sample, curve.times, curve.values, left=np.nan, right=np.nan)
                if np.any(np.isfinite(values)):
                    controls[feature.target_channel] = times, values, name
            for channel, (t, values, feature_name) in controls.items():
                op = _compile(fmt, clock, score.metadata['ppq'], place, binding, t, channel, values, expression_density)
                if op:
                    ops.append(op)
                    written.add(feature_name)
        fit['score_coverage'] = min(1., len(covered) * step / duration) if duration > 0 else 0.
        fit['warnings'] = _alignment_warnings(fit['confidence'], len(midi) * step, duration, fit['score_coverage'])
        alignments.append(dict(voice=voice, track_id=lane.id, **fit))
    if not ops:
        from vwa.app.i18n import tr
        raise ValueError(tr('未找到可写入的曲线，请检查干声与工程是否匹配。'))
    if fmt == 'svp':
        # Fit each cubic lane once. Separate note patches would change the
        # neighbouring tangents of the previously fitted note. Clear existing
        # lane points in the visible placement range first so re-injecting into
        # a score that already has curves never violates outside-boundary tangents.
        curves = {}
        for op in ops:
            key = op.payload['placement_id'], op.payload['channel']
            points = curves.setdefault(key, {})
            anchors = op.payload['anchors']
            if points and anchors[0][0] - max(points) > clock.to_position(.1):
                neutral = float(key[1] == 'voicing')
                points[max(points)+1] = neutral
                points[anchors[0][0]-1] = neutral
            points.update(anchors)
        compiled = []
        for (pid, name), points in curves.items():
            lo, hi = visible_local_range(score.placements[pid])
            compiled.append(EditOperation(
                'clear_region',
                dict(placement_id=pid, channel=name, start=lo, end=hi, clear_mode='reveal_underlay'),
            ))
            compiled.append(EditOperation(
                'set_anchors',
                dict(placement_id=pid, channel=name, anchors=sorted(points.items())),
            ))
        ops = compiled
    result = ScoreEditEngine.apply(snapshot.data, fmt, EditPlan(tuple(ops), timebase='native_ticks'))
    if not result.ok:
        raise ValueError(str(result.preview.conflicts[0]))
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, ignore_cleanup_errors=True) as folder:
        pending = Path(folder) / output.name
        adapter = native_adapter(fmt)
        if fmt in ('vpr', 'vprx'):
            with pending.open('w+b') as stream:
                adapter.write_candidate(source, stream, result.output_data, snapshot.data, cancel=lambda: None)
        else:
            pending.write_bytes(adapter.encode(result.output_data, source.read_bytes()))
        checked = read_source(pending)
        if _signature(checked.score.to_editable_score()) != original or file_hash(source) != snapshot.sha256:
            raise ValueError('Score verification failed')
        report = {**alignments[0], 'tracks': alignments, 'phrase_alignments': reports,
                  'warnings': sorted({*extra_warnings, *(w for track in alignments for w in track['warnings'])}),
                  'capability_negotiation': negotiate_expression(wanted, caps, written=written),
                  'pitch_written': 'pitch' in written, 'notes_preserved_exact': True, 'source_score_sha256': snapshot.sha256,
                  'output_score_sha256': checked.sha256, 'curve_operations': len(ops)}
        return _publish_injection(pending, output, receipt, report, auto_harmony_mode, source=source)


def _publish_injection(pending, output, receipt, report, mode, *, source=None):
    from vwa.app.common import preserve_changed_file

    if source is not None and Path(output).resolve() == Path(source).resolve():
        raise ValueError('Output score path must not overwrite the source score')
    if mode != 'none':
        from vwa.tuning.harmony_native import apply_auto_harmony
        report.update(apply_auto_harmony(pending, mode))
        report.update(injection_sha256=report['output_score_sha256'], output_score_sha256=file_hash(pending))
    if Path(output).is_file():
        preserved = preserve_changed_file(Path(output).parent, Path(output), None, file_hash(pending))
        if preserved:
            report['preserved_copy'] = preserved
    replace_file(pending, output)
    atomic_json(receipt, report)
    return report


def reuse_injected_score(previous, job, request):
    """Seed a harmony-only re-export with the verified pre-harmony injection."""
    from vwa.state.task_contract import requirements

    output, receipt = (previous / name for name in requirements('exports', request))
    report = json.loads(receipt.read_bytes())
    base = output
    if request.get('auto_harmony_mode', 'none') != 'none':
        base = previous / 'temp/injection' / output.name
    if not base.is_file() or file_hash(base) != report.get('injection_sha256', report['output_score_sha256']):
        return
    folder = job / 'temp/injection'
    folder.mkdir(parents=True, exist_ok=True)
    copyfile(base, folder / output.name)
    report = {key: value for key, value in report.items()
              if key != 'auto_harmony_mode' and not key.startswith('harmony_')}
    report['output_score_sha256'] = report.pop('injection_sha256', report['output_score_sha256'])
    atomic_json(folder / receipt.name, report)


def inject_prepared_vocals(job, request, *, cancel, progress):
    from vwa.app.i18n import tr
    from vwa.state.task_contract import requirements

    spec = request['injection']
    source = Path(spec['score_path'])
    if not source.is_file():
        raise FileNotFoundError(tr('找不到原工程文件，请重新选择工程。'))
    if spec.get('source_sha256') and file_hash(source) != spec['source_sha256']:
        print('提示：原工程在创建任务后有过修改，将基于当前磁盘版本继续注入。', flush=True)
    output, receipt = (job / name for name in requirements('exports', request))
    voice = 'vocals' if request['voice_mode'] == 'single' else 'lead'
    sources = {'lead': job / 'audio' / (voice + '.wav')}
    if spec['backing']:
        sources['backing'] = job / 'audio/backing.wav'
    cancel()
    mode = request.get('auto_harmony_mode', 'none')
    folder = job / 'temp/injection'
    base, metadata = folder / output.name, folder / receipt.name
    if metadata.is_file() and base.is_file():
        report = json.loads(metadata.read_bytes())
        if report['source_score_sha256'] != file_hash(source) or file_hash(base) != report['output_score_sha256']:
            report = inject_reference_vocal_to_score(
                source, output_path=base if mode != 'none' else output,
                receipt_path=metadata if mode != 'none' else receipt, voice_sources=sources,
                strength=spec['strength'], expression_options=spec['options'], expression_density=spec['density'],
                pitch_provider=lambda path: infer_pitch(path, cancel, progress))
            if mode == 'none':
                return
    else:
        report = inject_reference_vocal_to_score(
            source, output_path=base if mode != 'none' else output,
            receipt_path=metadata if mode != 'none' else receipt, voice_sources=sources,
            strength=spec['strength'], expression_options=spec['options'], expression_density=spec['density'],
            pitch_provider=lambda path: infer_pitch(path, cancel, progress))
        if mode == 'none':
            return
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, ignore_cleanup_errors=True) as scratch:
        pending = Path(scratch) / output.name
        copyfile(base, pending)
        cancel()
        _publish_injection(pending, output, receipt, report, mode, source=source)
