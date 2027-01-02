"""Separation measurements on unnormalized, time-aligned excerpts."""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
import sys
import tempfile

import numpy as np
from scipy.signal import find_peaks
import soundfile as sf

from vwa.preparation.separation_artifacts import PARTITION_POLICIES
from vwa.preparation.separation_audition import MODELS, RATE, read_stereo, run_separation_audition
from vwa.tuning.style_authoring import _yin_fallback_pitch
from vwa.tuning.vocal_partition import validate_raw_partition


def _peak_rss():
    """Process high-water mark, including earlier cells, excluding child workers."""
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes
        counters = (ctypes.c_size_t * 10)()
        handle = ctypes.c_void_p(-1)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(handle, counters, ctypes.sizeof(counters)):
            raise ctypes.WinError()
        offset = 2 * ctypes.sizeof(wintypes.DWORD)
        return ctypes.c_size_t.from_buffer(counters, offset).value / 2**20
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2**20 if sys.platform == 'darwin' else 1024)


def _db(ratio):
    return 20 * math.log10(max(1e-12, ratio))


def _norm(x):
    return float(np.linalg.norm(x))


def _features(audio):
    size = RATE // 50
    frames = np.pad(audio.mean(axis=1), (0, -len(audio) % size)).reshape(-1, size)
    power = np.mean(frames ** 2, axis=1)
    active = power > max(1e-6, power.max() * .001)
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(size))) ** 2 + 1e-14
    flatness = np.exp(np.log(spectrum).mean(axis=1)) / spectrum.mean(axis=1)
    left, right = audio.T
    stats = dict(spectral_flatness=float(flatness[active].mean()) if active.any() else None,
                 phase_coherence=float(left @ right) / max(1e-12, _norm(left) * _norm(right)),
                 crest_db=_db(float(np.abs(audio).max()) / max(1e-12, np.sqrt(np.mean(audio ** 2)))))
    rise = np.diff(np.sqrt(power), prepend=0.)
    peaks, _ = find_peaks(rise, distance=4, prominence=max(.001, rise.max() * .12))
    return stats, active, peaks * 20


def _stability(paths, duration):
    _, raw, a = _yin_fallback_pitch(paths['raw_lead'], (0, duration))
    _, lead, b = _yin_fallback_pitch(paths['lead'], (0, duration))
    mask = a & b
    before, after = [_features(sf.read(paths[k], always_2d=True)[0])[2] for k in ('raw_lead', 'lead')]
    distances = [int(np.min(abs(after - t))) for t in before] if len(after) else []
    return dict(f0_delta_cents=float(np.mean(abs(raw[mask] - lead[mask])) * 100) if mask.any() else None,
                voiced_ratio_delta=float(b.mean() - a.mean()) if len(a) else None,
                raw_onset_count=len(before), onset_count=len(after), onset_count_delta=len(after) - len(before),
                onset_jitter_ms=float(np.mean(distances)) if distances else None)


def _reference_scores(audio, refs, paths):
    scores = {}
    for key, ref in refs.items():
        # Zero-mean scale-invariant projection (Le Roux et al., 2019).
        x = audio[key].ravel() - audio[key].mean()
        y = ref.ravel() - ref.mean()
        if _norm(y) < 1e-10:
            continue
        target = y * ((x @ y) / (y @ y))
        scores[key + '_si_sdr_db'] = _db(_norm(target) / max(1e-12, _norm(x - target)))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            reference = Path(temp) / 'reference.wav'
            sf.write(reference, ref, RATE, subtype='FLOAT')
            interval = (0., len(ref) / RATE)
            active = _yin_fallback_pitch(reference, interval)[2]
            detected = _yin_fallback_pitch(paths[key], interval)[2]
        scores[key + '_recall'] = float(detected[active].mean()) if active.any() else None
        other = {'lead': 'backing', 'backing': 'lead'}.get(key)
        if other in refs:
            # Remove the desired direction before estimating interference in unison passages.
            noise = refs[other].ravel() - refs[other].mean()
            residual = noise - y * ((noise @ y) / (y @ y))
            energy = float(residual @ residual)
            scores[other + '_into_' + key] = (
                float((x @ residual) ** 2 / (energy * (x @ x))) if energy > 1e-10 and _norm(x) else None)
    return scores


def _measure(result, clip, base):
    window = result['window']
    paths = {k: Path(v['raw_path']) for k, v in result['stems'].items()}
    audio = {k: sf.read(paths[k], always_2d=True)[0] for k in ('lead', 'backing', 'vocals')}
    refs = {k: read_stereo(base / clip['ref_' + k], window['start_sec'], window['duration_sec']).astype(float)
            for k in audio if clip.get('ref_' + k)}
    lead, backing, vocals = audio['lead'], audio['backing'], audio['vocals']
    ratio = _norm(lead + backing - vocals) / max(1e-12, _norm(vocals))
    diagnostics = validate_raw_partition(paths['lead'].parent, detect_intervals=True)
    metrics, active = {}, {}
    for key, data in audio.items():
        metrics[key], active[key], _ = _features(data)
        metrics[key]['lufs'] = result['stems'][key]['lufs']
    overlap = active['lead'] & active['backing']
    quality = dict(stems=metrics, references=_reference_scores(audio, refs, paths),
                   energy_balance_db=_db(_norm(lead) / max(1e-12, _norm(backing))),
                   active_overlap_ratio=float(overlap.sum() / max(1, (active['lead'] | active['backing']).sum())),
                   intervals=diagnostics['intervals'])
    performance = dict(result['timings'], peak_rss_mb=_peak_rss(), device_telemetry=result['device_telemetry'],
                       rtf=result['timings']['total_sec'] / window['duration_sec'])
    return dict(clip=clip['id'], tags=clip.get('tags', []), window=window, model=result['separator_model'],
                policy=result['partition_policy'], complementarity=dict(residual_ratio=ratio, residual_db=_db(ratio)),
                quality_and_leakage=quality, downstream_stability=_stability(paths, window['duration_sec']),
                performance=performance)


def _markdown(cells):
    lines = ['# Separation ablation', '',
             'Complementarity measures mathematical consistency only. It cannot establish perceptual quality.',
             'Overlap and spectral flatness are proxies. Reference scores require aligned stems. — means unavailable.',
             'RTF includes cache hits. RSS is the parent process lifetime peak in MiB.', '']
    for heading in ('Model / policy', 'Tag'):
        groups = defaultdict(list)
        for c in cells:
            keys = [c['model'] + ' / ' + c['policy']] if heading != 'Tag' else c['tags'] or ['untagged']
            for key in keys:
                groups[key].append(c)
        lines.extend(['## ' + heading, '',
                      '| Group | N | Consistency residual dB | Lead SI-SDR dB | Backing SI-SDR dB | '
                      'Backing into lead | Overlap | F0 Δ cents | Onsets Δ | RTF | Peak RSS MiB |',
                      '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|'])
        for key, rows in sorted(groups.items()):
            values = []
            for c in rows:
                q = c['quality_and_leakage']
                ref = q['references']
                d = c['downstream_stability']
                values.append([c['complementarity']['residual_db'], ref.get('lead_si_sdr_db'),
                               ref.get('backing_si_sdr_db'), ref.get('backing_into_lead'), q['active_overlap_ratio'],
                               d['f0_delta_cents'], d['onset_count_delta'], c['performance']['rtf'],
                               c['performance']['peak_rss_mb']])
            means = []
            for column in zip(*values):
                valid = [x for x in column if x is not None]
                means.append(f'{np.mean(valid):.4g}' if valid else '—')
            lines.append('| ' + ' | '.join([key, str(len(rows)), *means]) + ' |')
        lines.append('')
    return '\n'.join(lines)


def _synthetic(output):
    t = np.arange(3 * RATE) / RATE
    lead = .2 * np.sin(2 * np.pi * 220 * t) * (t < 2.5)
    backing = .08 * np.sin(2 * np.pi * 330 * t) * (t > .5)
    for key, samples in [('lead', lead), ('backing', backing), ('mix', lead + backing)]:
        sf.write(output / f'synthetic-{key}.wav', samples, RATE, subtype='FLOAT')

    def simulate(source, directory, model):
        mix, _ = sf.read(source)
        for key, samples in [('lead', lead + .1 * backing), ('backing', .9 * backing), ('vocals', mix[:, 0])]:
            sf.write(directory / (key + '.wav'), np.column_stack((samples, samples)), RATE, subtype='FLOAT')
        return dict(provider='synthetic')

    simulate.cache_id = 'synthetic-v1'
    return [dict(id='synthetic', audio_path='synthetic-mix.wav', ref_lead='synthetic-lead.wav',
                 ref_backing='synthetic-backing.wav', tags=['synthetic'])], simulate


def run_ablation(manifest, output_dir, *, models=None, policies=PARTITION_POLICIES,
                 runner=None, synthetic_smoke=False, candidate_config=None, device='auto'):
    from vwa.preparation.separation_registry import load_candidate_specs

    if device not in ('auto', 'webgpu', 'cpu'):
        raise ValueError('Invalid ablation device')
    options = dict(roformer_device=device, separation_device='cpu' if device == 'cpu' else 'auto')
    registry = load_candidate_specs(candidate_config) if candidate_config else None
    if models is None:
        models = list(MODELS)
        if registry:
            models.extend(p.name for p in registry.presets.values() if p.candidate and all(
                registry.models[key].status != 'candidate' or registry.models[key].model_path
                for key in (p.pass1, p.pass2)))
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    if synthetic_smoke:
        clips, runner = _synthetic(output)
        base = output
    else:
        base = Path(manifest).parent
        clips = json.loads(Path(manifest).read_text(encoding='utf-8'))
    cells = []
    for clip in clips:
        for model in models:
            for policy in policies:
                result = run_separation_audition(base / clip['audio_path'], clip.get('start_sec', 0.),
                                                 clip.get('duration_sec', 15.), cache_dir=output / 'cache',
                                                 separator_model=model, partition_policy=policy, runner=runner,
                                                 registry=registry, options=options)
                cells.append(_measure(result, clip, base))
    report = dict(cells=cells, requested_device=device,
                  reference_recall='Fraction of YIN-voiced reference frames voiced in estimate',
                  leakage='Interference energy fraction after orthogonalizing the other reference',
                  complementarity_note='Mathematical consistency only, not perceptual quality.',
                  memory_scope='Parent process lifetime peak RSS, excluding child processes')
    (output / 'ablation_report.json').write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf-8')
    (output / 'ablation_report.md').write_text(_markdown(cells), encoding='utf-8')
    return report
