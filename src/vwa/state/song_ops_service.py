"""Song inspection and native score operations. Only publication holds the state lock."""
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
from statistics import median
from uuid import uuid4

from vwa.formats import project_io
from vwa.formats.host_capabilities import inspect_project_capabilities, requested_expression
from vwa.state.project_state import PREPARATION_SCORE_SUFFIXES, job_state_lock, read_project, resolve_paths
from vwa.state.song_commands import commit_song_mutation, prepare_mutation, read_journal
from vwa.tuning.tuning_clock import SV_QUARTER
from vwa.tuning.tuning_pitch_math import simplify
from vwa.tuning.note_field_specs import SPECS
from .song_edit_service import SongEditService


def prepare_song(scope, *, source=None, project=None, imported_stems=None, language='zh',
                 lyrics='', separation_only=False, **options):
    from vwa.app.common import extract_bv
    from vwa.preparation.pipeline import create_job, run
    from vwa.preparation.preparation_commands import graph_for
    from vwa.preparation.source_contract import reject_unsupported_bilibili_subpage
    from vwa.state.project_state import read_preparation_status

    if sum(x is not None for x in (source, project, imported_stems)) != 1:
        raise ValueError('Specify exactly one of source, project or imported_stems.')
    if project is not None:
        job = scope.job(project)
    else:
        if imported_stems is not None:
            if (not isinstance(imported_stems, dict)
                    or imported_stems.keys() - {'lead', 'vocals', 'backing', 'instrumental'}
                    or len(imported_stems.keys() & {'lead', 'vocals'}) != 1):
                raise ValueError('Expected lead or vocals and optional backing and instrumental.')
            stems = {('lead' if voice == 'vocals' else voice): str(scope.asset(path))
                     for voice, path in imported_stems.items()}
            options.update(voice_mode='import', imported_stems=stems, local_music=stems['lead'])
        else:
            reject_unsupported_bilibili_subpage(source)
            try:
                options['source'] = extract_bv(source)
            except ValueError:
                options['local_music'] = str(scope.asset(source))
        job = create_job(lyrics=lyrics, language=language, parent=scope.jobs_dir, remember=False,
                         workflow_graph=graph_for('separation') if separation_only else None, **options)
    executed = run(job, until='separation' if separation_only else None)
    status = read_preparation_status(job)
    if status.get('state') in ('failed', 'cancelled'):
        raise RuntimeError('Preparation failed or was cancelled. Check the project history.')
    steps = status.get('steps', {})
    stages = {key: dict(status='executed' if ran else 'skipped', state=steps.get(key, {}).get('state'))
              for key, ran in (executed or {}).items()}
    return dict(project=str(job), state=status.get('state', ''), stage=status.get('current_step', ''),
                stages=stages, artifact_changed=any(row['status'] == 'executed' for row in stages.values()))


def _assets(job, doc):
    prep = doc['preparation']
    stems = dict(prep['stems'])
    for voice in ('lead', 'vocals', 'instrumental', 'backing'):
        path = Path(job) / 'audio' / (voice + '.wav')
        if path.is_file():
            stems.setdefault(voice, str(path))
    folder = Path(job) / 'exports'
    report = folder / 'report.json'
    data = json.loads(report.read_text(encoding='utf-8-sig')) if report.is_file() else {}
    projects = data.get('projects', {})
    outputs = projects.get('outputs', []) if isinstance(projects, dict) else projects
    files = [*prep['projects'], *outputs, *sorted(folder.glob('*'))]
    scores = []
    for item in files:
        if isinstance(item, dict):
            item = item.get('file') or item.get('path')
        if not item or Path(item).suffix.lower() not in PREPARATION_SCORE_SUFFIXES:
            continue
        path = Path(item)
        if not path.is_absolute():
            path = (folder if len(path.parts) == 1 else Path(job)) / path
        if path.is_file() and str(path) not in scores:
            scores.append(str(path))
    receipts = {}
    for key in ('capability_negotiation', 'expression_proposal'):
        value = projects.get(key) if isinstance(projects, dict) else None
        receipts[key] = value or data.get(key) or {
            Path(row['file']).suffix[1:]: row[key] for row in outputs
            if isinstance(row, dict) and row.get('file') and key in row}
    receipts['exported_files'] = [row['file'] for row in (*outputs, *data.get('audio', []))
                                  if isinstance(row, dict) and row.get('file')]
    return {k: v for k, v in stems.items() if v and Path(v).is_file()}, scores, receipts


def inspect_song(job):
    with job_state_lock(job):
        doc = resolve_paths(job, read_project(job))
        history = read_journal(job, limit=5)
    stems, scores, receipts = _assets(job, doc)
    tuning = doc['tuning']
    tuned = Path(tuning['active_project_path']).is_file()
    mixed = Path(doc['mixdown']['last_export_path']).is_file()
    delivered = any(doc['delivery'].get(k) and Path(doc['delivery'][k]).exists()
                    for k in ('last_pack_dir', 'last_mp4_path'))
    dry = any(Path(p).is_file() for p in doc['chorus']['last_export_paths']) or any(
        row.get('id') != 'instrumental' and Path(row.get('path') or '').is_file()
        for row in doc['mixdown']['tracks'])
    steps = []

    def add(action, stage, title, reason):
        steps.append(dict(action_id=action, stage=stage, title_zh=title, reason_zh=reason,
                          priority=len(steps) + 1))

    if mixed and not delivered:
        add('render_pv', 'delivery', '合成视频', '混音已导出，可检查画面与对齐。')
        add('package_delivery', 'delivery', '生成发布包', '整理成品和发布资料。')
    elif not mixed and (tuned or dry):
        add('update_mixdown_and_render', 'mixdown', '对齐并导出混音', '请核对干声与伴奏的起点。')
    elif scores and not tuned:
        if receipts['capability_negotiation']:
            add('review_negotiation', 'tuning', '检查表现力回执', '确认宿主实际写入的参数。')
        add('inspect_tuning', 'tuning', '检查并精调唱腔', '已有可编辑乐谱。')
        add('export_to_host', 'tuning', '在宿主导出干声', '用目标声库试听。')
    elif stems and not mixed:
        add('transcribe', 'preparation', '继续转谱', '已有分轨，可生成乐谱。')
        add('import_chorus', 'chorus', '导入修音', '可直接修正人声。')
        add('inspect_mixdown', 'mixdown', '导入混音', '可使用已有分轨。')
    elif not mixed:
        add('run_preparation', 'preparation', '准备歌曲', '尚无分轨或乐谱。')
    return dict(history, title=doc.get('title', Path(job).name), stems=stems, projects=scores,
                preparation_status=doc['preparation']['status'], active_project_path=tuning['active_project_path'],
                tuning_receipt=tuning.get('capability_negotiation', {}),
                last_export_path=doc['mixdown']['last_export_path'],
                readiness=dict(separated=bool(stems), prepared=bool(scores), tuned=tuned,
                               dry_vocal=dry, mixed=mixed, delivered=delivered),
                next_steps=steps, **receipts)


def _source(job, doc, source, asset):
    if source:
        return project_io.read_source(asset(source))
    active = doc['tuning']['active_project_path']
    if active and Path(active).is_file():
        return project_io.read_source(asset(active))
    scores = _assets(job, doc)[1]
    if not scores:
        raise ValueError('请先准备或指定乐谱工程。')
    return project_io.read_source(asset(scores[0]))


_editor = SongEditService(_source)


def edit_notes(job, **args):
    return _editor.execute(job, 'edit_notes', **args)


def edit_curves(job, **args):
    return _editor.execute(job, 'edit_curves', **args)


def batch(job, **args):
    return _editor.execute(job, 'batch', **args)


def preview_edits(job, **args):
    return _editor.execute(job, 'preview_edits', **args)


def _preview(points, maximum):
    if len(points) <= maximum:
        return points
    return [points[round(i * (len(points) - 1) / (maximum - 1))] for i in range(maximum)]


def _track_curves(score, index, placements=None):
    """Expose native controller units where the common score has no projected curves."""
    track = score.tracks[index]
    if score.format_id == 'svp':
        if placements is None:
            placements = score.to_editable_score().tracks[index].placements
        for part in placements:
            for lane in part.curves:
                yield lane.parameter, ((point.time, point.native_coord.raw_value)
                                       for segment in lane.segments for point in segment.anchors)
        return
    yield from (('pitchDelta', track.pitch_points), ('loudness', track.dynamics_points),
                ('tension', track.tension_points), ('breathiness', track.breathiness_points))
    layout = score.geometry[1]
    step = layout.clock.step
    for part in layout.tracks[index].placements:
        raw = layout.native.parts[index, part.key].raw
        if score.format_id == 'vsqx':
            raw = layout.sequence['tracks'][index]['parts'][part.index]
        if score.format_id in ('vpr', 'vprx', 'vsqx'):
            for control in raw.get('controllers') or ():
                yield control['name'], ((part.offset + step * event['pos'], event['value'])
                                        for event in control.get('events') or ())
        elif score.format_id == 'acep':
            from vwa.formats.project_convert_compat import _parse_acep_anchor_runs
            for name, spans in (raw.get('parameters') or {}).items():
                if not isinstance(spans, list):
                    continue
                for span in spans:
                    if not isinstance(span, dict):
                        continue
                    for run in _parse_acep_anchor_runs(span.get('points')):
                        yield name, ((part.offset + step * x, y) for x, y in run)
                    if isinstance(span.get('values'), list):
                        yield name, ((part.offset + step * x, y)
                                     for x, y in enumerate(span['values'], span.get('offset', 0))
                                     if type(y) in (int, float))


def _note_targets(score, index, placements):
    return {f'{index}:{part.key}:{n.binding.native_path[-1]}': n
            for part, placement in zip(score.geometry[1].tracks[index].placements, placements)
            for n in placement.notes}


def _curve_stats(score, index, placements, note_count, start=-float('inf'), end=float('inf'), preview=False):
    clock = score.geometry[1].clock
    lanes = {}
    for name, raw in _track_curves(score, index, placements):
        lanes.setdefault(name, []).extend((t, v) for x, v in raw if start <= (t := clock.to_seconds(x)) <= end)
    if not preview and score.format_id != 'svp':
        # Include native lanes without a common projection, e.g. USTX expression curves.
        native = {}
        for part in placements:
            for lane in part.curves:
                native.setdefault(lane.parameter, []).extend(
                    (t, point.native_coord.raw_value) for segment in lane.segments for point in segment.anchors
                    if start <= (t := clock.to_seconds(point.time)) <= end)
            for segment in part.pitch_segments:
                if segment.kind == 'note_pitch':
                    native.setdefault('note.pitch.data', []).extend(
                        (t, point.native_coord.raw_value) for point in segment.anchors
                        if start <= (t := clock.to_seconds(segment.origin_time + point.time)) <= end)
        lanes.update({name: points for name, points in native.items() if points})
    for name, points in lanes.items():
        if not points:
            continue
        points.sort()
        values = [v for _, v in points]
        gaps = [(b[0] - a[0]) * 1000 for a, b in zip(points, points[1:])]
        row = dict(track_index=index, parameter=name, point_count=len(points),
                   pts_per_note=round(len(points) / max(1, note_count), 3),
                   median_dt_ms=round(median(gaps), 3) if gaps else None,
                   min=min(values), max=max(values), mean=sum(values) / len(values),
                   variation=max(values) != min(values))
        if preview:
            row['preview'] = _preview(simplify(_preview(list(dict(points).items()), 1024)), 32)
        yield row


def inspect_tuning(job, *, source=None, track_index=None, start_s=None, end_s=None,
                   offset=0, limit=50, include_curves=True, anchor_offset=None, anchor_limit=None,
                   compact=False, curve_summary_only=False, _asset=Path):
    doc = resolve_paths(job, read_project(job))
    snap = _source(job, doc, source, _asset)
    score = snap.score
    clock = score.geometry[1].clock
    start = float('-inf') if start_s is None else start_s
    end = float('inf') if end_s is None else end_s
    if start > end or offset < 0 or not 1 <= limit <= 500 or (
            track_index is not None and not 0 <= track_index < len(score.tracks)):
        raise ValueError('轨道、时间窗口或分页范围无效。')
    caps = inspect_project_capabilities(snap.data, snap.format, track_index=track_index)
    ir = score.to_editable_score()
    anchor_offset = offset if anchor_offset is None else anchor_offset
    anchor_limit = limit if anchor_limit is None else anchor_limit
    if anchor_offset < 0 or not 1 <= anchor_limit <= 500:
        raise ValueError("Invalid anchor page.")
    editable = [key for (host, key), spec in SPECS.items() if host == snap.format
                and caps.note_field_status(key, spec.capability_status) == 'direct']
    tracks, notes, curves, page = [], [], [], []
    count = 0
    for index, track in enumerate(score.tracks):
        tracks.append(dict(track_index=index, name=track.name, role=track.role, note_count=len(track.notes)))
        placements = ir.tracks[index].placements if index < len(ir.tracks) else ()
        tracks[-1]['placement_ids'] = [p.placement_id for p in placements]
        if track_index is not None and track_index != index:
            continue
        identities = _note_targets(score, index, placements)
        first = len(notes)
        for n in track.notes:
            if n.start_sec > end or n.end_sec < start:
                continue
            target = identities.get(n.id)
            notes.append(dict(track_index=index, onset_s=n.start_sec, end_s=n.end_sec,
                              duration_s=n.end_sec - n.start_sec, pitch=n.pitch, lyric=n.lyric,
                              note_id=target.note_id if target else None, editable_fields=editable if target else [],
                              placement_id=target.placement_id if target else None))
            if compact:
                notes[-1].pop('end_s')
                notes[-1].pop('editable_fields')
        if not include_curves:
            continue
        for placement in placements:
            for curve in placement.curves:
                for segment in curve.segments:
                    for point in segment.anchors:
                        seconds = clock.to_seconds(point.time)
                        if not start <= seconds <= end:
                            continue
                        if not curve_summary_only and anchor_offset <= count < anchor_offset + anchor_limit:
                            page.append(dict(track_index=index, placement_id=placement.placement_id,
                                             curve_id=curve.curve_id, channel=curve.parameter, value_basis=curve.basis,
                                             anchor_id=point.anchor_id, time_s=seconds,
                                             time=point.time - placement.time_offset,
                                             native_tick=point.native_coord.native_tick,
                                             value=point.native_coord.raw_value))
                        count += 1
            for segment in placement.pitch_segments:
                if segment.kind != 'note_pitch':
                    continue
                for point in segment.anchors:
                    seconds = clock.to_seconds(segment.origin_time + point.time)
                    if not start <= seconds <= end:
                        continue
                    if not curve_summary_only and anchor_offset <= count < anchor_offset + anchor_limit:
                        page.append(dict(track_index=index, placement_id=placement.placement_id,
                                         note_id=segment.owner_ids[0], channel='note.pitch.data',
                                         anchor_id=point.anchor_id, time_s=seconds, time_unit='ms',
                                         time=point.native_coord.native_tick, value=point.native_coord.raw_value,
                                         shape=point.role))
                    count += 1
        curves.extend(_curve_stats(score, index, placements, len(notes) - first, start, end,
                                   preview=not curve_summary_only))
    singing = [track.name for track in score.tracks if track.notes]
    name = score.tracks[track_index].name if track_index is not None else singing[0] if len(singing) == 1 else None
    bpm = clock.bpms[0]
    notes.sort(key=lambda row: row['onset_s'])
    return dict(source=str(snap.path), format=snap.format, host_variant=caps.host_variant,
                source_sha256=snap.sha256, anchors=page, total_anchors=count,
                anchor_offset=anchor_offset, anchor_limit=anchor_limit,
                bpm=bpm, ticks_per_second=SV_QUARTER * bpm / (60 * clock.step), track_name=name,
                editable_fields=editable, tracks=tracks, notes=notes[offset:offset + limit],
                **({} if compact else {'host_capabilities': asdict(caps)}),
                offset=offset, limit=limit, total_notes=len(notes), curves=curves,
                song_revision=doc.get('song_revision', 0))


def compare_lyrics(job, *, reference_text, source=None, track_index=0, compare_mode='auto',
                   write_mode='reference', limit=200, _asset=Path):
    """Compare a track's score lyrics against reference text using banded DP (read-only)."""
    from vwa.tuning.lyric_alignment_diff import compare_score_lyrics

    if not isinstance(reference_text, str) or not reference_text.strip():
        raise ValueError('请提供非空的参考歌词文本。')
    doc = resolve_paths(job, read_project(job))
    snap = _source(job, doc, source, _asset)
    score = snap.score
    if not 0 <= track_index < len(score.tracks):
        raise ValueError('轨道索引无效。')
    track = score.tracks[track_index]
    note_rows = [
        {'id': f'{track_index}:{idx}', 'start': n.start_sec, 'end': n.end_sec,
         'pitch': n.pitch, 'lyric': n.lyric}
        for idx, n in enumerate(track.notes)
    ]
    diff = compare_score_lyrics(note_rows, reference_text, compare_mode=compare_mode, write_mode=write_mode)
    rows = diff['rows']
    return dict(
        source=str(snap.path), format=snap.format, track_index=track_index, track_name=track.name,
        stats=diff['stats'], rows=rows[:max(1, min(int(limit), 500))],
        total_rows=len(rows), rows_truncated=len(rows) > max(1, min(int(limit), 500)),
        suggested_edits=diff['suggested_edits'], song_revision=doc.get('song_revision', 0),
    )


def _reference(snap, stems, audio, params, asset):
    from vwa.tuning.tuning_sources import apply_native_source
    from vwa.tuning.vocal_expression import apply_project

    _, layout = project_io.score_layout(snap.data, snap.format)
    indices = [t.index for t in layout.tracks if t.instrumental is False]
    if not indices or snap.path.suffix.lower() not in PREPARATION_SCORE_SUFFIXES:
        raise ValueError('请指定可写入参考演唱的乐谱和演唱轨。')
    sources = []
    for pos, index in enumerate(indices):
        voice = 'backing' if pos else 'lead' if stems.get('lead') else 'vocals'
        path = audio if not pos and audio else stems.get(voice)
        if not path or not Path(path).is_file() or pos > 1:
            raise ValueError('请为各演唱轨准备对应的参考人声。')
        sources.append(dict(track_index=index, voice=voice, path=str(asset(path))))
    options = {'reference_' + key: value for key, value in params.items()}
    wanted = requested_expression(options)
    if snap.format == 'svp':
        timbre = ['mouthOpening' if k == 'mouth_opening' else k
                  for k in ('tension', 'breathiness', 'voicing', 'mouth_opening') if params[k]]
        return apply_project(snap.data, sources, params['strength'], dynamics=params['dynamics'],
                             timbre=timbre, phoneme_timing=params['phoneme_timing'],
                             auto_breath=params['auto_breath'], requested_features=wanted,
                             loudness_compensation=params['loudness_compensation'],
                             calibration_applied=params['calibration_applied'])
    options.update(expression_mode='reference', dynamics_strength=params['strength'], reference_sources=sources)
    output, _, _, report = apply_native_source(snap.data, snap.format, layout, indices, options,
                                               cancel=lambda: None, progress=lambda _: None)
    return output, report


def _destination(job, folder, stem, suffix, explicit):
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    path = Path(explicit).absolute() if explicit else Path(job) / folder / f'{stem}-{stamp}{suffix}'
    if not path.resolve().is_relative_to(Path(job).resolve()):
        raise ValueError('Output must be inside the song directory.')
    if path.suffix.lower() != suffix.lower():
        raise ValueError('请使用对应的输出格式。')
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path, path.with_name(f'.vwa-{uuid4().hex}{suffix}')


def _request(args):
    return {k: value for k, value in args.items()
            if k not in ('job', 'actor', 'command_id', 'if_revision', '_asset')}


def create_checkpoint(job, *, asset_paths=(), **kwargs):
    from vwa.state import song_commands
    with job_state_lock(job):
        doc = resolve_paths(job, read_project(job))
        paths = [doc['tuning']['active_project_path'], doc['mixdown']['last_export_path'],
                 *_assets(job, doc)[1]]
        owned = [p for p in paths if p and Path(p).resolve().is_relative_to(Path(job).resolve())]
        return song_commands.create_checkpoint(job, asset_paths=[*asset_paths, *owned], **kwargs)


def apply_tuning(job, *, source=None, output=None, mode='reference', strength=.6, style_path=None,
                 source_audio=None, dynamics=True, tension=True, breathiness=True, voicing=True,
                 falsetto=False, mouth_opening=False, phoneme_timing=False, auto_breath=False,
                 loudness_compensation='auto', calibration_applied=False, actor='agent',
                 if_revision=None, command_id=None, note='', _asset=Path):
    payload = _request(locals())
    from vwa.mixdown.mixdown_export import publish_without_overwrite
    from vwa.tuning import tuning_workflow
    from vwa.tuning.preset_documents import freeze_recipe
    from vwa.tuning.style_patch import recipe_has_pitch

    doc, replay = prepare_mutation(job, actor, command_id, if_revision,
                                   action='apply_tuning', request_payload=payload)
    if replay:
        return replay
    doc = resolve_paths(job, doc)
    snap = _source(job, doc, source, _asset)
    if mode not in ('style', 'reference', 'preserve') or not 0 <= strength <= 1:
        raise ValueError('调音模式或强度无效。')
    path, staged = _destination(job, 'exports', 'tuning', snap.path.suffix, output)
    if snap.format in ('acep', 'ufdata') and path.parent != snap.path.parent:
        raise ValueError('请将工程保存到原目录以保留音频引用。')
    params = dict(strength=strength, dynamics=dynamics, tension=tension, breathiness=breathiness,
                  voicing=voicing, falsetto=falsetto, mouth_opening=mouth_opening, auto_breath=auto_breath,
                  phoneme_timing=phoneme_timing, loudness_compensation=loudness_compensation,
                  calibration_applied=calibration_applied)
    report = {}
    try:
        if mode == 'reference':
            data, report = _reference(snap, _assets(job, doc)[0], source_audio, params, _asset)
            tuning_workflow.export_processed_project(snap, data, staged)
        else:
            options = {}
            if mode == 'style':
                recipe = freeze_recipe(Path(style_path).read_bytes())
                options = dict(expression_mode='preserve', style_recipe=recipe, style_strength=strength,
                               style_pitch=recipe_has_pitch(recipe))
            tuning_workflow.export_current_project(snap.path, snap.sha256, options, staged,
                                                   dict.fromkeys(('loudness', 'tension', 'breathiness'), 1.))
        receipts = {key: report.get(key, {}) for key in ('capability_negotiation', 'expression_proposal')}

        def apply(current):
            current['tuning'].update(active_project_path=str(path), mode=mode, params=params, **receipts)
            publish_without_overwrite(staged, path)

        return commit_song_mutation(job, action='apply_tuning', actor=actor, command_id=command_id,
                                    request_payload=payload, asset_paths=[path] if staged else [],
                                    if_revision=doc.get('song_revision', 0), mutate_fn=apply, note=note,
                                    summary_zh='已导出调音工程', result=dict(file=str(path), **receipts))
    finally:
        staged.unlink(missing_ok=True)


def inspect_mixdown(job, *, _asset=Path):
    from vwa.mixdown.mixdown_metrics_diff import analyze_audio_metrics

    doc = resolve_paths(job, read_project(job))
    mix = doc['mixdown']
    path = Path(mix['last_export_path'])
    return dict(mixdown=mix, stems=_assets(job, doc)[0], last_export_path=mix['last_export_path'],
                song_revision=doc.get('song_revision', 0),
                metrics=analyze_audio_metrics(_asset(path)) if path.is_file() else None)


def _mix_request(doc, stems, request, updates, master):
    mix = doc['mixdown']
    params = dict(instrumental_path=stems.get('instrumental'), instrumental_db=0.,
                  eq_low_cut_hz=0., eq_presence_db=0., compression_strength=0., reverb_mix=0.)
    params.update(mix.get('request', {}))
    if any(value is not None and not isinstance(value, dict) for value in (request, master)):
        raise ValueError('混音请求与总线设置必须是对象。')
    params.update(request or {})
    if 'vocals' not in params:
        rows = mix['tracks'] or [dict(path=p, id=str(i)) for i, p in enumerate(doc['chorus']['last_export_paths'])]
        if not rows:
            rows = [dict(id=k, path=stems[k]) for k in ('lead', 'vocals', 'backing')
                    if k in stems and not (k == 'vocals' and 'lead' in stems)]
        params['vocals'] = [dict(row) for row in rows if row.get('id') != 'instrumental' and row.get('path')]
        for row in rows:
            if row.get('id') == 'instrumental':
                params.update(instrumental_path=row['path'], instrumental_db=row.get('gain', 0.),
                              instrumental_mute=row.get('muted', False), instrumental_pan=row.get('pan', 0.),
                              instrumental_solo=row.get('solo', False), instrumental_offset_seconds=row.get('offset', 0.))
    params.update(master or {})
    if not isinstance(params['vocals'], list) or not all(isinstance(row, dict) for row in params['vocals']):
        raise ValueError('人声轨必须是对象数组。')
    vocals = params['vocals'] = [dict(row) for row in params['vocals']]
    if isinstance(updates, dict):
        if not all(isinstance(change, dict) for change in updates.values()):
            raise ValueError('请按轨道标识提供混音参数。')
        updates = [dict(change, id=key) for key, change in updates.items()]
    for pos, patch in enumerate(updates or []):
        if not isinstance(patch, dict):
            raise ValueError('音轨设置必须是对象。')
        key = patch.get('id', patch.get('track_id', patch.get('track_index', patch.get('index', pos))))
        changes = {k: v for k, v in patch.items() if k not in ('id', 'track_id', 'track_index', 'index')}
        if 'offset_ms' in changes:
            changes['offset_seconds'] = changes.pop('offset_ms') / 1000
        if 'deess' in changes:
            changes['deess_strength'] = float(changes.pop('deess'))
        if key == 'instrumental':
            for name, value in changes.items():
                params['instrumental_' + ('db' if name == 'gain_db' else name)] = value
            continue
        row = next((row for i, row in enumerate(vocals)
                    if str(key) in (str(i), row.get('id'), row.get('name'))), None)
        if row is None:
            raise ValueError('找不到指定混音轨道。')
        row.update(changes)
    for row in vocals:
        row.setdefault('gain_db', row.get('gain', 0.))
        row.setdefault('mute', row.get('muted', False))
        row.setdefault('offset_seconds', row['offset_ms'] / 1000 if 'offset_ms' in row else row.get('offset', 0.))
        row.setdefault('reverb_send', row.get('send', 1.))
    return params


def update_mixdown_and_render(job, *, request=None, track_updates=None, master_updates=None,
                              render=True, output_path=None, keep_audition=False, actor='agent',
                              if_revision=None, command_id=None, note='', _asset=Path):
    payload = _request(locals())
    from vwa.mixdown.mixdown_export import publish_without_overwrite, render_wav
    from vwa.mixdown.mixdown_metrics_diff import analyze_audio_metrics, diff_audio_metrics
    from vwa.mixdown.mixdown_request import export_guard_warnings

    doc, replay = prepare_mutation(job, actor, command_id, if_revision,
                                   action='update_mixdown_and_render', request_payload=payload)
    if replay:
        return replay
    doc = resolve_paths(job, doc)
    mix = doc['mixdown']
    params = _mix_request(doc, _assets(job, doc)[0], request, track_updates, master_updates)
    for row in params['vocals']:
        row['path'] = str(_asset(row['path']))
    if params.get('instrumental_path'):
        params['instrumental_path'] = str(_asset(params['instrumental_path']))
    explicit = params.pop('output_path', None)
    mix.update(request=params, tracks=params['vocals'])
    mix['master'].update(master_updates or {})
    if 'target_lufs' in params:
        mix['master']['target_lufs'] = params['target_lufs']
    staged = diff = None
    result = {}
    try:
        if render:
            if any(export_guard_warnings(params).values()) and not keep_audition:
                raise ValueError('混音正在独奏或对比原声，请先恢复完整混音。')
            path, staged = _destination(job, 'mixdown', 'mixdown', '.wav', output_path or explicit)
            render_wav(dict(params, output_path=str(staged)))
            before = Path(mix['last_export_path'])
            if before.is_file():
                diff = diff_audio_metrics(_asset(before), staged)
            else:
                result['metrics'] = analyze_audio_metrics(staged)
            mix['last_export_path'] = result['output_path'] = str(path)

        def apply(current):
            current['mixdown'] = mix
            if staged:
                publish_without_overwrite(staged, path)

        return commit_song_mutation(job, action='update_mixdown_and_render', actor=actor,
                                    request_payload=payload, asset_paths=[path] if staged else [],
                                    if_revision=doc.get('song_revision', 0), command_id=command_id,
                                    summary_zh='已导出混音' if render else '已更新混音设置',
                                    metrics_diff=diff, note=note, result=result, mutate_fn=apply)
    finally:
        if staged:
            staged.unlink(missing_ok=True)
