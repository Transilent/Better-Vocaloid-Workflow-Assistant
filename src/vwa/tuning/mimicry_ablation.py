"""M6B multi-language ablation harness for white-box vocal expression DSP."""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf

from vwa.app.common import atomic_json
from vwa.app.vwa_io import atomic_write_bytes
from vwa.tuning import vocal_expression as ve
from vwa.tuning import vocal_timbre as vt

_VOWELS = frozenset('a e i o u aa ae ah ao aw ay eh er ey ih iy ow oy uh uw n_syl'.split())
_UNVOICED = frozenset('p t k s sh ch ts f h cl th hh c q x'.split())


def classify_phone(phone: str) -> str:
    """Classify Japanese/ARPAbet/Mandarin phoneme symbol into VWA coarse kinds."""
    raw = str(phone or '').strip()
    if raw == 'N':
        return 'vowel'
    base = ''.join(ch for ch in raw if not ch.isdigit()).lower()
    if base in _VOWELS:
        return 'vowel'
    if base in _UNVOICED:
        return 'unvoiced_consonant'
    return 'voiced_consonant'


def parse_gtsinger_clip(json_path: Path) -> dict:
    """Parse a GTSinger per-clip JSON file into VWA notes, phonemes, and technique GT."""
    rows = json.loads(Path(json_path).read_text(encoding='utf-8'))
    notes, intervals, phonemes, gt_breaths, gt_falsetto = [], [], [], [], []
    for row in rows:
        word = str(row.get('word') or '')
        ph_list = row.get('ph') or []
        ph_start = row.get('ph_start') or []
        ph_end = row.get('ph_end') or []
        fal_list = row.get('falsetto') or []
        word_fal_start, word_fal_end = None, None
        for idx, (ph, start, end) in enumerate(zip(ph_list, ph_start, ph_end)):
            start, end = float(start), float(end)
            if end <= start:
                continue
            if ph in ('<AP>', 'AP'):
                gt_breaths.append((start, end))
            elif ph in ('<SP>', 'SP'):
                continue
            else:
                phonemes.append({'start': start, 'end': end, 'phone': ph, 'kind': classify_phone(ph)})
                if idx < len(fal_list) and str(fal_list[idx]) == '1':
                    word_fal_start = start if word_fal_start is None else min(word_fal_start, start)
                    word_fal_end = end if word_fal_end is None else max(word_fal_end, end)
        if word_fal_start is not None and word_fal_end is not None:
            gt_falsetto.append((word_fal_start, word_fal_end, word))
        for midi, start, end in zip(row.get('note') or [], row.get('note_start') or [], row.get('note_end') or []):
            midi, start, end = int(midi), float(start), float(end)
            if midi > 0 and end > start:
                notes.append((start, end, midi))
                intervals.append((start, end))
    return {'notes': notes, 'intervals': intervals, 'phonemes': phonemes,
            'gt_breaths': gt_breaths, 'gt_falsetto': gt_falsetto}


def overlap_f1(pred_spans, gt_spans, *, min_iou: float = 0.15) -> dict:
    """One-to-one greedy IoU span matching precision/recall/F1."""
    matched = set()
    tp = 0
    for pa, pb in pred_spans:
        best_i, best_iou = None, 0.0
        for i, (ga, gb) in enumerate(gt_spans):
            if i in matched:
                continue
            inter = max(0.0, min(pb, gb) - max(pa, ga))
            union = max(pb, gb) - min(pa, ga)
            iou = inter / union if union > 0 else 0.0
            if iou >= min_iou and iou > best_iou:
                best_i, best_iou = i, iou
        if best_i is not None:
            matched.add(best_i)
            tp += 1
    fp = len(pred_spans) - tp
    fn = len(gt_spans) - tp
    precision = tp / (tp + fp) if (tp + fp) else (1.0 if fn == 0 else 0.0)
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = 2.0 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {'tp': tp, 'fp': fp, 'fn': fn,
            'precision': round(precision, 4), 'recall': round(recall, 4), 'f1': round(f1, 4)}


def notes_from_pitch(pitch_result, *, min_duration: float = 0.14) -> list[tuple[float, float, int]]:
    """Derive contiguous voiced note intervals from an RMVPE PitchResult when no GT MIDI exists."""
    midi = np.asarray(pitch_result.midi_pitch, dtype=float)
    voiced = np.asarray(pitch_result.voiced_mask, dtype=bool) & np.isfinite(midi) & (midi > 0)
    step = float(pitch_result.time_step_seconds)
    runs = np.flatnonzero(np.diff(np.r_[False, voiced, False])).reshape(-1, 2)
    notes = []
    for left, right in runs:
        start, end = float(left * step), float(right * step)
        if end - start < min_duration:
            continue
        notes.append((round(start, 4), round(end, 4), int(round(float(np.median(midi[left:right]))))))
    return notes


def _loudness_metrics(raw_report: dict, comp_report: dict) -> dict:
    if raw_report.get('status') != 'applied' or comp_report.get('status') != 'applied':
        return {'status': raw_report.get('status', 'skipped'), 'applied': False,
                'min_db': 0.0, 'max_db': 0.0, 'rms_delta_db': 0.0, 'ptp_before_db': 0.0, 'ptp_after_db': 0.0}
    raw_vals = np.asarray([v for _, v in raw_report['points']], dtype=float)
    comp_vals = np.asarray([v for _, v in comp_report['points']], dtype=float)
    delta = comp_vals - raw_vals if len(comp_vals) == len(raw_vals) else np.zeros(0)
    info = comp_report.get('coupling_compensation', {})
    return {
        'status': 'applied',
        'applied': bool(info.get('applied', False)),
        'sample_count': int(info.get('sample_count', 0)),
        'min_db': round(float(info.get('min_db', 0.0)), 3),
        'max_db': round(float(info.get('max_db', 0.0)), 3),
        'rms_delta_db': round(float(np.sqrt(np.mean(delta ** 2))), 4) if len(delta) else 0.0,
        'ptp_before_db': round(float(np.ptp(raw_vals)), 3) if len(raw_vals) else 0.0,
        'ptp_after_db': round(float(np.ptp(comp_vals)), 3) if len(comp_vals) else 0.0,
    }


def evaluate_track(entry: dict, *, strength: float = 0.6, use_rmvpe: bool = True,
                   pitch_result=None, timbre_result=None) -> dict:
    """Evaluate all four M6B axes on one vocal audio track."""
    from vwa.analysis.expression_component import status as world_status
    from vwa.analysis.vocal_analyzer import _wetness, infer_pitch

    track_id = str(entry['id'])
    language = str(entry.get('language') or 'unknown')
    audio_path = Path(entry['audio'])
    audio, rate = sf.read(str(audio_path), dtype='float64', always_2d=True)
    duration_sec = round(len(audio) / max(1, rate), 3)
    wetness_db = round(float(_wetness(audio)), 2)

    gt = parse_gtsinger_clip(Path(entry['gtsinger_json'])) if entry.get('gtsinger_json') else None
    if pitch_result is None and use_rmvpe:
        pitch_result = infer_pitch(audio_path, lambda: None, lambda _msg: None)
    if gt is not None:
        notes, intervals, phonemes = gt['notes'], gt['intervals'], gt['phonemes']
    elif entry.get('notes'):
        notes = [tuple(row) for row in entry['notes']]
        intervals = [(float(r[0]), float(r[1])) for r in notes]
        phonemes = entry.get('phonemes')
    elif pitch_result is not None:
        notes = notes_from_pitch(pitch_result)
        intervals = [(a, b) for a, b, _ in notes]
        phonemes = None
    else:
        notes, intervals, phonemes = [], [], None

    # Axis 1: Auto-breath (without vs with RMVPE voiced exclusion)
    breaths_no_rmvpe = ve.detect_breaths(audio_path, intervals, rmvpe_pitch=None)
    breaths_with_rmvpe = ve.detect_breaths(audio_path, intervals, rmvpe_pitch=pitch_result)
    breath_row = {
        'count_no_rmvpe': len(breaths_no_rmvpe),
        'count_with_rmvpe': len(breaths_with_rmvpe),
        'events': breaths_with_rmvpe,
    }
    if gt is not None:
        last_note = max((end for _, end in intervals), default=0.0)
        mid_ap = [(a, b) for a, b in gt['gt_breaths'] if b <= last_note]
        breath_row['gt_mid_ap_count'] = len(mid_ap)
        breath_row['score_no_rmvpe'] = overlap_f1([(e['start'], e['end']) for e in breaths_no_rmvpe], mid_ap)
        breath_row['score_with_rmvpe'] = overlap_f1([(e['start'], e['end']) for e in breaths_with_rmvpe], mid_ap)

    # Axis 3: Phoneme timing
    timing = ve.estimate_phoneme_timing(notes, phonemes, strength=strength) if phonemes else {'notes': [], 'velc': []}
    durs = [row['phonemeDuration'][0] for row in timing['notes']]
    clamped = sum(1 for value in durs if value in (0.65, 1.45))
    timing_row = {
        'available': bool(phonemes),
        'note_count': len(notes),
        'matched_notes': len(durs),
        'coverage_ratio': round(len(durs) / max(1, len(notes)), 4) if phonemes else 0.0,
        'clamped_notes': clamped,
        'clamped_ratio': round(clamped / max(1, len(durs)), 4) if durs else 0.0,
        'duration_std': round(float(np.std(durs)), 4) if durs else 0.0,
        'duration_min': min(durs, default=None),
        'duration_max': max(durs, default=None),
        'velc_nonzero_points': sum(1 for _, v in timing['velc'] if v != 0),
    }

    # Axis 2 & 4: Loudness compensation + Timbre / Falsetto
    dyn_raw = ve.analyze(audio_path, intervals, strength=strength, phonemes=phonemes)
    if timbre_result is None and world_status()['ready'] and notes:
        binding = (pitch_result, notes) if pitch_result is not None else None
        timbre_result = vt.analyze(
            audio_path, notes, strength=strength,
            chosen=('tension', 'breathiness', 'voicing', 'mouthOpening'),
            phonemes=phonemes, pitch_binding=binding,
        )
    dyn_comp = copy.deepcopy(dyn_raw)
    if dyn_comp.get('status') == 'applied' and timbre_result:
        dyn_comp['timbre'] = timbre_result
        ve._compensate_loudness(dyn_comp, strength)
    loudness_row = _loudness_metrics(dyn_raw, dyn_comp)

    falsetto = (timbre_result or {}).get('falsetto', {})
    fal_events = falsetto.get('events', [])
    fal_row = {
        'status': falsetto.get('status', 'unavailable'),
        'event_count': len(fal_events),
        'seconds': float(falsetto.get('seconds', 0.0)),
        'events': fal_events,
    }
    if gt is not None:
        gt_words = [(a, b) for a, b, _ in gt['gt_falsetto']]
        fal_row['gt_word_spans'] = len(gt_words)
        fal_row['score'] = overlap_f1([(e['start'], e['end']) for e in fal_events], gt_words, min_iou=0.10)

    return {
        'id': track_id,
        'language': language,
        'duration_sec': duration_sec,
        'wetness_db': wetness_db,
        'note_count': len(notes),
        'has_gt': gt is not None,
        'auto_breath': breath_row,
        'loudness_compensation': loudness_row,
        'phoneme_timing': timing_row,
        'falsetto': fal_row,
    }


def _render_markdown(payload: dict) -> str:
    lines = [
        '# VWA M6B 白盒模仿原声四轴消融报告',
        '',
        f"- 模式：`{payload['mode']}` | 轨数：`{len(payload['tracks'])}` | 强度：`{payload['strength']}`",
        '',
        '| Track | Lang | Notes | Breath (no-RMVPE / RMVPE) | Loudness Comp (dB) | Timing Matched / Clamped | Falsetto Events (s) |',
        '|---|---|---:|---|---|---|---|',
    ]
    for row in payload['tracks']:
        br = row['auto_breath']
        br_txt = f"{br['count_no_rmvpe']} / {br['count_with_rmvpe']}"
        if 'score_with_rmvpe' in br:
            sc = br['score_with_rmvpe']
            br_txt += f" (GT={br['gt_mid_ap_count']}, P={sc['precision']:.2f}, R={sc['recall']:.2f})"
        lc = row['loudness_compensation']
        lc_txt = f"[{lc['min_db']:+.2f}, {lc['max_db']:+.2f}] (rms={lc['rms_delta_db']:.3f})" if lc['applied'] else lc['status']
        pt = row['phoneme_timing']
        pt_txt = f"{pt['matched_notes']}/{pt['note_count']} (clamp={pt['clamped_notes']}, std={pt['duration_std']:.3f})" if pt['available'] else 'n/a'
        fal = row['falsetto']
        fal_txt = f"{fal['event_count']} ({fal['seconds']:.2f}s)"
        if 'score' in fal:
            sc = fal['score']
            fal_txt += f" (GT={fal['gt_word_spans']}, P={sc['precision']:.2f}, R={sc['recall']:.2f})"
        lines.append(f"| `{row['id']}` | {row['language']} | {row['note_count']} | {br_txt} | {lc_txt} | {pt_txt} | {fal_txt} |")
    lines.append('')
    summary = payload['summary']
    lines.extend([
        '## 汇总指标',
        f"- 气口（含 GT 轨）：`TP={summary['breath_gt']['tp']} FP={summary['breath_gt']['fp']} FN={summary['breath_gt']['fn']}` "
        f"(Precision=`{summary['breath_gt']['precision']:.3f}`, Recall=`{summary['breath_gt']['recall']:.3f}`, F1=`{summary['breath_gt']['f1']:.3f}`)",
        f"- 音素时长（含对齐音素轨）：`matched={summary['phoneme_timing']['matched_notes']}`，`clamped={summary['phoneme_timing']['clamped_notes']}` "
        f"(`{summary['phoneme_timing']['clamped_ratio'] * 100:.1f}%`)",
        f"- 响度补偿：触发轨 `{summary['loudness_compensation']['applied_tracks']}/{len(payload['tracks'])}`，"
        f"最大幅度 `{summary['loudness_compensation']['max_abs_db']:.3f} dB`",
        f"- 假声（含 GT 轨）：`TP={summary['falsetto_gt']['tp']} FP={summary['falsetto_gt']['fp']} FN={summary['falsetto_gt']['fn']}` "
        f"(Precision=`{summary['falsetto_gt']['precision']:.3f}`, Recall=`{summary['falsetto_gt']['recall']:.3f}`, F1=`{summary['falsetto_gt']['f1']:.3f}`)",
        '',
    ])
    return '\n'.join(lines)


def _aggregate(tracks: list[dict]) -> dict:
    def _tally(key: str, score_key: str) -> dict:
        tp = fp = fn = 0
        for row in tracks:
            sc = row[key].get(score_key)
            if sc:
                tp += sc['tp']
                fp += sc['fp']
                fn += sc['fn']
        prec = tp / (tp + fp) if (tp + fp) else (1.0 if fn == 0 else 0.0)
        rec = tp / (tp + fn) if (tp + fn) else 1.0
        f1 = 2.0 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        return {'tp': tp, 'fp': fp, 'fn': fn, 'precision': round(prec, 4), 'recall': round(rec, 4), 'f1': round(f1, 4)}

    matched = sum(r['phoneme_timing']['matched_notes'] for r in tracks)
    clamped = sum(r['phoneme_timing']['clamped_notes'] for r in tracks)
    applied_lc = [r['loudness_compensation'] for r in tracks if r['loudness_compensation']['applied']]
    max_abs_db = max((max(abs(r['min_db']), abs(r['max_db'])) for r in applied_lc), default=0.0)
    return {
        'breath_gt': _tally('auto_breath', 'score_with_rmvpe'),
        'falsetto_gt': _tally('falsetto', 'score'),
        'phoneme_timing': {
            'matched_notes': matched,
            'clamped_notes': clamped,
            'clamped_ratio': round(clamped / max(1, matched), 4) if matched else 0.0,
        },
        'loudness_compensation': {
            'applied_tracks': len(applied_lc),
            'max_abs_db': round(max_abs_db, 3),
        },
    }


def run_ablation(*, manifest: Path | None = None, synthetic_smoke: bool = False,
                 output_dir: Path = Path('build/vocal-mimicry-ablation'),
                 strength: float = 0.6, use_rmvpe: bool = True) -> dict:
    """Run M6B ablation on either a manifest of real vocal tracks or deterministic synthetic smoke."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if synthetic_smoke:
        from scipy.signal import butter, sosfiltfilt
        from vwa.analysis.vocal_analyzer import PitchResult

        with TemporaryDirectory(prefix='vwa-m6b-smoke-', ignore_cleanup_errors=True) as tmp:
            wav = Path(tmp) / 'smoke.wav'
            rate = 24000
            t = np.arange(3 * rate) / rate
            rng = np.random.default_rng(602)
            sos = butter(6, [1600, 5400], btype='bandpass', fs=rate, output='sos')
            noise = sosfiltfilt(sos, rng.standard_normal(len(t)))
            wave = np.zeros(len(t))
            notes = [(0.10, 0.70, 62), (1.25, 1.95, 64), (2.05, 2.75, 74)]
            for idx, (a, b, midi) in enumerate(notes):
                mask = (t >= a) & (t < b)
                hz = 440.0 * (2.0 ** ((midi - 69) / 12.0))
                amp = 0.08 if idx == 0 else 0.16 if idx == 1 else 0.10
                wave[mask] = amp * (np.sin(2 * np.pi * hz * t[mask]) + 0.35 * np.sin(4 * np.pi * hz * t[mask]))
            br = (t >= 0.82) & (t < 1.14)
            wave[br] = 0.07 * noise[br] * np.hanning(br.sum())
            sf.write(wav, wave, rate)
            # Construct matching RMVPE pitch where only sung notes are voiced
            pitch_midi = np.zeros(300, dtype=float)
            voiced = np.zeros(300, dtype=bool)
            for a, b, midi in notes:
                l, r = round(a * 100), round(b * 100)
                pitch_midi[l:r] = midi
                voiced[l:r] = True
            pitch = PitchResult(0.01, pitch_midi, voiced)
            phones = [
                {'start': 0.04, 'end': 0.10, 'phone': 's', 'kind': 'unvoiced_consonant'},
                {'start': 0.10, 'end': 0.70, 'phone': 'a', 'kind': 'vowel'},
                {'start': 1.18, 'end': 1.25, 'phone': 'n', 'kind': 'voiced_consonant'},
                {'start': 1.25, 'end': 1.95, 'phone': 'e', 'kind': 'vowel'},
                {'start': 1.96, 'end': 2.05, 'phone': 'k', 'kind': 'unvoiced_consonant'},
                {'start': 2.05, 'end': 2.75, 'phone': 'i', 'kind': 'vowel'},
            ]
            # Synthetic timbre report so smoke does not require optional WORLD runtime.
            synth_timbre = {
                'parameters': {
                    'tension': {'status': 'applied', 'points': [[0.1, 0.0], [1.5, 0.18], [2.7, -0.05]]},
                    'breathiness': {'status': 'applied', 'points': [[0.1, 0.0], [1.5, 0.02], [2.7, 0.16]]},
                },
                'falsetto': {'status': 'detected', 'seconds': 0.60,
                             'events': [{'start': 2.10, 'end': 2.70, 'peak_probability': 0.9}]},
            }
            entry = {'id': 'synthetic_smoke', 'language': 'synthetic', 'audio': str(wav),
                     'notes': notes, 'phonemes': phones}
            results = [evaluate_track(entry, strength=strength, use_rmvpe=False,
                                      pitch_result=pitch, timbre_result=synth_timbre)]
        mode = 'synthetic_smoke'
    else:
        if manifest is None:
            raise ValueError('Either manifest or synthetic_smoke must be specified.')
        manifest_path = Path(manifest)
        spec = json.loads(manifest_path.read_text(encoding='utf-8'))
        base = manifest_path.parent
        results = []
        for raw_entry in spec.get('tracks', []):
            entry = dict(raw_entry)
            for key in ('audio', 'gtsinger_json'):
                if entry.get(key) and not Path(entry[key]).is_absolute():
                    entry[key] = str((base / entry[key]).resolve())
            results.append(evaluate_track(entry, strength=strength, use_rmvpe=use_rmvpe))
        mode = 'manifest'

    payload = {
        'schema_version': 1,
        'mode': mode,
        'strength': strength,
        'tracks': results,
        'summary': _aggregate(results),
    }
    atomic_json(output_dir / 'ablation_metrics.json', payload)
    atomic_write_bytes(output_dir / 'ablation_report.md', _render_markdown(payload).encode('utf-8'))
    return payload
