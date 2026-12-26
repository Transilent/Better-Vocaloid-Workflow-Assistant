"""Offline chorus, expression, native export and MCP regression receipt."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT.parents[1] / 'work'
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]


def synthetic_vocal():
    rate = 44100
    t = np.arange(8 * rate) / rate
    phase = np.cumsum(220 + 4 * np.sin(2 * np.pi * 5 * t)) * (2 * np.pi / rate)
    wave = (.15 + .08 * np.sin(4 * t)) * (np.sin(phase) + .2 * np.sin(2 * phase))
    return np.column_stack((wave, wave)).astype('float32'), rate


def chorus(audio, rate, fixture):
    if fixture:
        sys.path.append(str(ROOT.parent / 'tools'))
        from golden_check import run_golden_check
        return run_golden_check(ROOT, fixture)
    from vwa.chorus.chorus_audio import _shift_pitch
    from vwa.chorus.chorus_project import Edit
    outputs = []
    for manual in (False, True):
        result = audio.copy()
        _shift_pitch(result, rate, (Edit('vocal', 'pitch', .2, 1.2, 45., manual=manual),),
                     lambda: None, engine='auto')
        outputs.append(result)
    same = np.array_equal(*outputs)
    changed = not np.array_equal(outputs[0], audio)
    return {'passed': bool(same and changed and np.isfinite(outputs[0]).all()),
            'auto_equals_manual': same, 'changed': changed}


def curves(audio, rate):
    from vwa.tuning.tuning_clock import SV_QUARTER
    from vwa.tuning.tuning_expression_helpers import finalize_expression
    from vwa.tuning.vocal_expression import curve_statistics

    # Scale the dry vocal RMS envelope into the weak modulation range of PM-041.
    size = round(rate * .005)
    frames = audio[:len(audio) // size * size].reshape(-1, size, audio.shape[1])
    envelope = np.sqrt(np.mean(frames.astype(float) ** 2, axis=(1, 2)))
    if not np.ptp(envelope) > 0:
        raise ValueError('Flat vocal envelope')
    envelope = (envelope - envelope.min()) / np.ptp(envelope)
    x = np.rint(np.arange(len(frames)) * size / rate * 2 * SV_QUARTER).astype(np.int64)
    raw = {'voicing': 1 - .025 * envelope, 'tension': .022 * envelope, 'loudness': -.30 * envelope}
    params = {name: {'mode': 'linear', 'points': [v for pair in zip(x.tolist(), y.tolist()) for v in pair]}
              for name, y in raw.items()}
    notes = [dict(onset=i, duration=SV_QUARTER, pitch=60, lyrics='a')
             for i in range(0, int(x[-1]), SV_QUARTER)]
    data = {'version': 135, 'library': [], 'time': {'tempo': [{'position': 0, 'bpm': 120.}]},
            'tracks': [{'name': 'Lead', 'mainGroup': {'notes': notes, 'parameters': params}}]}
    report = finalize_expression(data, mode='editable')
    metrics = {}
    for name, y in raw.items():
        stats = curve_statistics(params, name, require_variation=True)
        points = params[name]['points']
        metrics[name] = dict(raw_points=len(y), editable_points=stats['point_count'],
                             raw_range=float(np.ptp(y)), editable_range=float(np.ptp(points[1::2])))
    passed = report['status'] == 'editable' and all(
        3 <= m['editable_points'] < m['raw_points'] and m['editable_range'] >= .5 * m['raw_range']
        for m in metrics.values())
    return {'passed': passed, 'channels': metrics}


def roundtrip(folder, fmt):
    from tests.factories import structural_note_fixture, NOTES, BLICK
    from vwa.tuning.tuning_timeline import ProjectNotes
    from vwa.tuning.tuning_workflow import export_current_project

    source = structural_note_fixture(folder / f'in.{fmt}', 'vsqx4' if fmt == 'vsqx' else fmt)
    project = ProjectNotes.load(source)
    target = folder / f'out.{fmt}'
    edits = [{'note_id': list(project.notes)[1], 'deleted': True}]
    export_current_project(source, project.sha256, {'note_edits': edits}, target, {})
    rows = ProjectNotes.load(target).score_editor.context['notes']
    actual = [(r['project_onset_tick'], r['duration_tick'], r['pitch'], r['lyric']) for r in rows]
    expected = [(a * BLICK, b * BLICK, c, 'a') for a, b, c in (NOTES[0], NOTES[2])]
    return {'passed': actual == expected, 'input_notes': len(project.notes), 'output_notes': len(rows),
            'bytes': target.stat().st_size}


def mcp(folder):
    messages = [
        dict(jsonrpc='2.0', id=1, method='initialize', params={'protocolVersion': '2025-06-18'}),
        dict(jsonrpc='2.0', method='notifications/initialized'),
        dict(jsonrpc='2.0', id=2, method='tools/list', params={}),
        dict(jsonrpc='2.0', id=3, method='tools/call', params={
            'name': 'song_ops', 'arguments': {'project': 'moon', 'action': 'describe_capabilities'}}),
    ]
    result = subprocess.run([sys.executable, '-B', str(ROOT / 'src/vwa/mcp/server.py'),
                             '--exchange-root', str(folder)], timeout=30, capture_output=True, check=True,
                            input=b''.join(json.dumps(m).encode() + b'\n' for m in messages))
    init, listing, caps = [json.loads(line)['result'] for line in result.stdout.splitlines()]
    names = sorted(tool['name'] for tool in listing['tools'])
    ok = (init['protocolVersion'] == '2025-06-18' and 'song_ops' in names and not caps['isError']
          and 'edit_notes' in caps['structuredContent']['actions'])
    return {'passed': ok, 'tools': names, 'protocol': init['protocolVersion']}


def run(out, fixture=None):
    audio, rate = (sf.read(fixture / 'hhz-golden.wav', always_2d=True, dtype='float32')
                   if fixture else synthetic_vocal())
    checks = {}

    def record(name, fn, *args):
        try:
            checks[name] = fn(*args)
        except Exception as exc:
            checks[name] = {'passed': False, 'error': f'{type(exc).__name__}: {exc}'}

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        record('chorus', chorus, audio, rate, fixture)
        record('curves', curves, audio, rate)
        for fmt in ('svp', 'vsqx', 'vpr', 'ustx', 'acep'):
            record(fmt, roundtrip, folder, fmt)
        record('mcp', mcp, folder)
    receipt = dict(schema_version=1, tier='L2', created=datetime.now(timezone.utc).isoformat(),
                   material='hhz-golden.wav' if fixture else 'synthetic', sample_rate=rate,
                   passed=all(c['passed'] for c in checks.values()), checks=checks)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(receipt, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--synthetic', action='store_true')
    args = parser.parse_args()
    fixture = WORK / 'fixtures/golden'
    path = args.out or WORK / 'runs' / datetime.now().strftime('golden-l2-%Y%m%d-%H%M%S-%f.json')
    report = run(path, None if args.synthetic or not (fixture / 'hhz-golden.wav').is_file() else fixture)
    print(json.dumps(report))
    print('Evidence:', path, file=sys.stdout if report['passed'] else sys.stderr)
    sys.exit(0 if report['passed'] else 1)
