"""Shared non-destructive precision operations for the desktop, CLI and MCP."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import numpy as np

from vwa.chorus.chorus_audio import _comped_audio, _read_take, render_region
from vwa.chorus.chorus_comp import SilentCandidate, apply_take, fingerprint_take, plan_take, rank_takes
from vwa.chorus.chorus_gain import take_spans
from vwa.chorus.chorus_project import Edit, PITCH_ENGINES, Recording, number
from vwa.chorus.chorus_restoration import scan_damage

PRECISION_OPS = {
    'describe_capabilities': 'Optional action filter: name',
    'scan_recordings': 'path (folder), prefix?, limit=5. Cache local fingerprints, no project edits.',
    'find_takes': 'track,start,end,path? (folder) or imported takes,prefix?,limit=5,search_ms=70,context_s?,lyrics?,language=zh',
    'select_take': 'track,start,end,take (id) or path (file),source_start?,gain_db?,fade_ms=[in,out]?,search_ms?,refine?,clear_pitch=true',
    'repair_region': 'track,start,end,kind=declip|depop|declick,strength=1 (0..1)',
    'detect_artifacts': 'track,start,end,variant=original,limit=5',
    'measure_rendered': 'track,start,end,variant=processed,include_f0=false,downsample=2,compare_prediction=false',
    'nudge_pitch': 'track,time,width_ms=45 (sigma),offset_cents. Add a local Gaussian to existing edits.',
    'protect_region': 'track,start,end. Reset pitch and keep original expression.',
    'render_ab_matrix': 'start,end,output_dir,candidates=[{label,variant,engine,ops}],tracks?,match_lufs? or match_rms_db?',
    'render_clip': 'start,end,output,tracks?,variant=processed,match_rms_db?',
    'get_changes': 'limit=5,since? (revision hash)',
}
TRIAL_OPS = ('select_take', 'repair_region', 'nudge_pitch', 'protect_region', 'set_pitch_engine',
             'set_pitch_curve', 'set_gain_curve', 'set_timing_edit', 'clear_region')


def describe(name=''):
    return dict(engines=list(PITCH_ENGINES), stages=['raw', 'comp', 'original', 'pitch', 'timing', 'processed'],
                units='New actions use project seconds, source_start uses file seconds. Legacy pitch edits use take seconds.',
                revision='Pass if_revision from status to guard writes. A/B candidates accept engine and temporary ops.',
                candidate_actions=list(TRIAL_OPS),
                actions={k: v for k, v in PRECISION_OPS.items() if not name or k == name})


def source_times(project, track, grid):
    source = grid.copy()
    for edit in project.edits_for(track.id, 'timing'):
        hit = (grid >= edit.start) & (grid < edit.end)
        source[hit] = np.interp(grid[hit], *zip(*edit.points)) if edit.points else grid[hit] - edit.value
    return source - track.offset


def output_time(project, track, t):
    from vwa.chorus.chorus_review_service import display_time_for
    return display_time_for(track, t, project.edits_for(track.id, 'timing'))


def bounds(project, track, start, end):
    spans = take_spans(project, track, (start, end))
    return (spans[0][0], spans[-1][1]) if spans else (0., 0.)


def recordings(project, args):
    prefix = str(args.get('prefix', '')).casefold()
    if not args.get('path'):
        return [t for t in project.tracks if t.role == 'take' and t.name.casefold().startswith(prefix)]
    folder = Path(args['path']).resolve(strict=True)
    if not folder.is_dir():
        raise ValueError('请选择备选录音文件夹。')
    return [Recording.read(p, 'take', identity=p.name) for p in sorted(folder.iterdir())
            if p.suffix.lower() in ('.wav', '.flac', '.aif', '.aiff') and p.is_file()
            and p.resolve().parent == folder and p.name.casefold().startswith(prefix)]


def scan(project, args):
    rows = recordings(project, args)
    for row in rows:
        fingerprint_take(row, lambda: None)
    return dict(indexed=len(rows), names=[r.name for r in rows[:max(1, int(args.get('limit', 5)))]])


def selection(project, track, args):
    start, end = number(args['start']), number(args['end'])
    if args.get('source_clock') and track.role == 'vocal' and start < end:
        return start, end
    spans = take_spans(project, track, (start, end))
    if len(spans) != 1 or track.role != 'vocal':
        raise ValueError('请选择单条人声上连续的有效区间。')
    a, b = spans[0]
    return a + track.offset, b + track.offset


def _plan(track, take, dry, rate, a, b, args, check):
    ref = dry[round(a * rate) - round(track.offset * rate):round(b * rate) - round(track.offset * rate)]
    if 'source_start' in args:
        src = number(args['source_start'])
    else:
        origin = round(track.offset * rate)
        extra = min(12., max(0., number(args.get('context_s', 6.))))
        context = dry[round(a * rate) - origin:round((b + extra) * rate) - origin] if np.max(abs(ref), initial=0.) < 1e-6 else None
        hits = rank_takes(ref, rate, (take,), check, 1, context=context)
        if not hits:
            raise ValueError('此备选录音过短。')
        src = hits[0]['source_start']
    alt = _read_take(take, rate, check)
    edit, report = plan_take(track, take, dry, alt, rate, a, b, src,
                     search_ms=number(args.get('search_ms', 70)), refine=bool(args.get('refine', True)),
                     gain_db=number(args['gain_db']) if 'gain_db' in args else None)
    if 'fade_ms' in args:
        left, right = (number(v) / 1000. for v in args['fade_ms'])
        if max(left, right) > (edit.end - edit.start) / 2:
            raise ValueError('淡化超过选段的一半。')
        edit = replace(edit, fade_in=left, fade_out=right)
        report['fade_ms'] = [left * 1000., right * 1000.]
    return edit, report


def _compare_lyrics(plans, by_id, args, check):
    """Optional local ASR evidence only. Singing homophones make hard rejection unsafe."""
    from difflib import SequenceMatcher
    from tempfile import gettempdir
    from vwa.chorus.chorus_cache import _cache_root
    from vwa.chorus.chorus_speech import SpeechClip, normalized_lyrics, speech_batch
    language = args.get('language', 'zh')
    if language not in ('zh', 'yue', 'en', 'ja'):
        raise ValueError('不支持此歌词语言。')
    clips = []
    for info, edit in plans:
        take = by_id[edit.source]
        a = take.offset + edit.source_start
        clips.append(SpeechClip(take, max(take.offset, a - .12), a + edit.end - edit.start + 1.6, language))
    def clean(text):
        return ''.join(c for c in normalized_lyrics(text) if c.isalnum())
    wanted = clean(str(args['lyrics']))
    if not wanted:
        raise ValueError('请提供要匹配的歌词。')
    cache = _cache_root() or Path(gettempdir())
    cache.mkdir(exist_ok=True, parents=True)
    results = speech_batch(clips, 'asr', cache, check, lambda *_: None)
    for (info, _), reply in zip(plans, results):
        text = clean(reply.get('text', ''))
        match = SequenceMatcher(None, wanted, text, autojunk=False)
        fraction = sum(block.size for block in match.get_matching_blocks()) / len(wanted)
        info['transcript'] = reply.get('text', '')
        info['lyrics_coverage'] = round(fraction, 3)
        if reply.get('detail'):
            info['detail'] = reply['detail']
        info['review'] |= fraction < .75
        info['score'] = round(info['score'] + .15 * fraction, 5)


def audition_takes(project, track, takes, args, check=lambda: None):
    a, b = selection(project, track, args)
    rate = project.rate
    dry = _comped_audio(project, track, rate, check)
    origin = round(track.offset * rate)
    ref = dry[round(a * rate) - origin:round(b * rate) - origin]
    limit = max(1, min(50, int(args.get('limit', 5))))
    # Melody often repeats with different words. Use surrounding material
    # for retrieval, never to extend the edit or the returned audition.
    head = ref[:round(.16 * rate)]
    likely_gap = len(head) > 0 and a > track.offset + .2 and np.max(abs(head)) < .001
    seconds = np.clip(number(args.get('context_s', 6 if likely_gap or args.get('lyrics') else 0)), 0., 12.)
    extended = dry[round(a * rate) - origin:round((b + seconds) * rate) - origin] if seconds else None
    ranked = rank_takes(ref, rate, takes, check, max(10, 2 * limit), context=extended)
    by_id = {row.id: row for row in takes}
    plans = []
    for row in ranked:
        check()
        take = by_id[row['take']]
        try:
            edit, report = _plan(track, take, dry, rate, a, b, {**args, 'source_start': row['source_start']}, check)
        except SilentCandidate:
            continue
        risk = max(report['edge_risk'])
        damage = report['clipped_samples']
        acoustic = row['similarity']
        if extended is not None and len(extended) > len(ref) + rate * .5:
            longer = row['context_similarity']
            acoustic = (.45 * acoustic + .55 * longer) if longer is not None else .64 * acoustic
        # Long takes can have a clean opening followed by a damaged sustain.
        # Surface them for partial comping with exact damage windows.
        penalty = .035 * np.log1p(damage)
        if seconds and report['clipped_windows'] and report['clipped_windows'][0][0] - a >= .55:
            penalty *= .45
        score = acoustic - .085 * min(risk, 2.) - penalty
        if report['empty_reference']:
            score -= .75 * (1. - report['coverage'])
        spec = dict(track=track.id, start=args['start'], end=args['end'], source_start=row['source_start'],
                    search_ms=args.get('search_ms', 70), refine=args.get('refine', True))
        for key in ('gain_db', 'fade_ms', 'source_clock'):
            if key in args:
                spec[key] = args[key]
        if args.get('path'):
            spec['path'] = take.path
        else:
            spec['take'] = take.id
        info = dict(**row, score=round(float(score), 5), seam=report, select=spec,
                    review=bool(row['similarity'] < .58 or risk > .65 or damage or report['empty_reference']))
        plans.append((info, edit))
    if plans and args.get('lyrics'):
        _compare_lyrics(plans, by_id, args, check)
    plans.sort(key=lambda pair: -pair[0]['score'])
    return plans[:limit]


def change(project, track, action, args, check=lambda: None):
    if track.role != 'vocal':
        raise ValueError('请选择人声音轨。')
    if action == 'nudge_pitch':
        from vwa.chorus.chorus_gain import time_sections
        t = number(args['time'])
        section = next(time_sections(project, track, (t, t + 1.e-6)))[2]
        center = (section.source_time(t) if section else t) - track.offset
        width = number(args.get('width_ms', 45)) / 1000.
        value = number(args['offset_cents'])
        if not 0 <= center < track.duration or not .003 <= width <= .5 or abs(value) > 1200:
            raise ValueError('微调中心、宽度或偏移量无效。')
        a, b = max(0., center - 4 * width), min(track.duration, center + 4 * width)
        if value == 0.:
            return project, dict(take_window=[a, b], center=center, changed=False)
        edits = project.edits_for(track.id, 'pitch')
        spans = [e for e in edits if e.start < b and e.end > a]
        knots = {a, b, center, *np.arange(a, b, min(.005, width / 5)).tolist()}
        for e in spans:
            knots.update(t for t, _ in e.points if a < t < b)
            knots.update(t for t in (e.start, e.end) if a < t < b)
        bounds = sorted({a, b, *(t for e in spans for t in (e.start, e.end) if a < t < b)})
        out = []
        for l, r in zip(bounds, bounds[1:]):
            old = next((e for e in spans if e.start <= l and e.end >= r), None)
            if old and old.manual and not old.value and not any(y for _, y in old.points):
                out.append(old.clip(l, r))
                continue
            times = np.array(sorted(t for t in knots if l <= t <= r))
            base = (np.interp(times, *zip(*old.points)) if old and old.points else old.value if old else 0.)
            amp = np.exp(-.5 * ((times - center) / width) ** 2)
            amp = np.maximum(0., amp - np.exp(-8.)) / (1. - np.exp(-8.))
            pts = tuple(zip(times.tolist(), np.clip(amp * value + base, -1200., 1200.).tolist()))
            out.append(Edit(track.id, 'pitch', l, r, 0., pts, manual=True, basis='nudge'))
        return project.replace_region(track.id, 'pitch', a, b, out), dict(take_window=[a, b], center=center)
    a, b = selection(project, track, args)
    if action == 'protect_region':
        l, r = a - track.offset, b - track.offset
        edit = Edit(track.id, 'pitch', l, r, 0., manual=True, basis='protect')
        return project.replace_region(track.id, 'pitch', l, r, (edit,)), dict(locked=True, take_window=[l, r])
    if action == 'repair_region':
        edit = Edit(track.id, 'repair', a, b, number(args.get('strength', 1.)), manual=True, basis=args['kind'])
        if edit.basis == 'declick' and ((b - a) > .001 + 1e-6 or round(b * project.rate) - round(a * project.rate) > round(project.rate * .001) + 1):
            raise ValueError('单次脉冲修复区间需在 1 毫秒以内。')
        return project.replace_region(track.id, 'repair', a, b, (edit,)), dict(repair=edit.basis, window=[a, b])
    if args.get('path'):
        path = str(Path(args['path']).resolve(strict=True))
        take = next((t for t in project.tracks if t.path == path and t.role == 'take'), None)
        if take is None:
            take = Recording.read(path, 'take')
            project = project.add((take,))
    else:
        take = project.track(args['take'])
    if take is None or take.role != 'take':
        raise ValueError('未知备选录音。')
    dry = _comped_audio(project, track, project.rate, check)
    edit, report = _plan(track, take, dry, project.rate, a, b, args, check)
    return apply_take(project, track, edit, clear_pitch=bool(args.get('clear_pitch', True))), dict(
        take=take.id, seam=report)


def observe(project, track, action, args, infer):
    from vwa.chorus.chorus_model_worker import resilient_tempdir
    from vwa.chorus.chorus_cache import _cache_root
    from tempfile import gettempdir
    import soundfile as sf
    rate = project.rate
    a = max(project.first_frame, round(number(args['start']) * rate))
    b = min(project.first_frame + project.frames, round(number(args['end']) * rate))
    variant = args.get('variant', 'processed' if action == 'measure_rendered' else 'original')
    guard = round(.18 * rate) if action == 'measure_rendered' else 0
    left, right = max(project.first_frame, a - guard), min(project.first_frame + project.frames, b + guard)
    if a >= b:
        raise ValueError('无效观测区间。')
    audio = render_region(project, track, variant, left, right)
    data = audio[a - left:b - left]
    result = dict(track=track.id, stage=variant, frames=[a, b], rate=rate,
                  peak=float(np.max(abs(data))), pcm_sha=sha256(data.tobytes()).hexdigest())
    if action == 'detect_artifacts':
        result['events'] = scan_damage(data, rate, a / rate, max(1, int(args.get('limit', 5))))
        return result
    root = _cache_root() or Path(gettempdir())
    root.mkdir(exist_ok=True, parents=True)
    with resilient_tempdir(root, 'measured-') as temp:
        file = temp / 'rendered.wav'
        sf.write(file, audio, rate, subtype='FLOAT')
        pitch = infer(file, lambda: False, lambda *_: None)
    midi = np.asarray(pitch.midi_pitch)
    times = left / rate + np.arange(len(midi)) * pitch.time_step_seconds
    keep = np.isfinite(midi) & (midi > 0) & (times >= a / rate) & (times < b / rate)
    if hasattr(pitch, 'voiced_mask'):
        keep &= np.asarray(pitch.voiced_mask, bool)
    indices = np.flatnonzero(keep)
    result.update(measurement='rendered', voiced_frames=len(indices),
                  median_midi=round(float(np.median(midi[keep])), 4) if keep.any() else None)
    if args.get('compare_prediction') and len(indices):
        from vwa.chorus.chorus_audio import compiled_pitch_semitones, effective_recording
        source = effective_recording(project, track)
        base = infer(Path(source.path), lambda: False, lambda *_: None)
        clock = source_times(project, track, times) if variant in ('processed', 'timing') else times - track.offset
        if variant in ('raw', 'comp'):
            raise ValueError('请对合成修复后的阶段比较预计音高。')
        loc = np.rint(clock / base.time_step_seconds).astype(int)
        valid = keep & (loc >= 0) & (loc < len(base.midi_pitch))
        loc = np.clip(loc, 0, len(base.midi_pitch) - 1)
        prediction = np.asarray(base.midi_pitch)[loc].astype(float)
        valid &= np.isfinite(prediction) & (prediction > 0)
        if hasattr(base, 'voiced_mask'):
            valid &= np.asarray(base.voiced_mask, bool)[loc]
        if variant in ('processed', 'pitch'):
            prediction += compiled_pitch_semitones(project.edits_for(track.id, 'pitch'),
                np.clip(clock, 0., track.duration), duration=track.duration)
        error = np.abs(midi[valid] - prediction[valid]) * 100.
        result['prediction_check'] = dict(common_frames=len(error),
            median_abs_cents=round(float(np.median(error)), 2) if len(error) else None,
            p90_abs_cents=round(float(np.percentile(error, 90)), 2) if len(error) else None)
    if args.get('include_f0'):
        result['project_midi'] = [[round(float(times[i]), 6), round(float(midi[i]), 4)]
                                  for i in indices[::max(1, int(args.get('downsample', 2)))]]
    return result
