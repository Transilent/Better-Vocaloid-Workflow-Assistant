"""All-direction format conversion matrix and pitch/expression preservation tests."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

APP = Path(__file__).resolve().parents[1]


if str(APP / 'src') not in sys.path:
    sys.path.insert(0, str(APP / 'src'))

from vwa.formats.conversion_registry import SPECS_BY_ID
from vwa.formats.project_convert_worker import _bootstrap_libresvip, _handle_convert
from vwa.formats.project_io import read_source
from vwa.tuning.tuning_native import at_path
from vwa.tuning.tuning_native_pitch import _collect, sample_conversion_pitch

_BLICK_PER_TICK = 1470000


def setUpModule():
    (APP / 'work').mkdir(parents=True, exist_ok=True)


def _has_export_runtime() -> bool:
    try:
        _bootstrap_libresvip()
        return True
    except Exception:
        return False


def _make_sv2_with_pitch_and_expressions(path: Path) -> Path:
    """Create a SynthV Studio 2 project with cubic pitchDelta, SV2 pitchControls, and expressions."""
    # Notes starting in bar 0 (0..1920 ticks) and bar 1 (1920..3840 ticks)
    # to specifically catch first_bar_tick misalignment bugs.
    b = _BLICK_PER_TICK
    svp = {
        'version': 152,
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': 128.0}],
        },
        'library': [],
        'tracks': [{
            'name': 'Lead',
            'dispColor': 'ff7db235',
            'dispOrder': 0,
            'renderEnabled': True,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {
                'name': 'main',
                'uuid': '00000000-0000-0000-0000-000000000001',
                'parameters': {
                    'pitchDelta': {
                        'mode': 'cubic',
                        'points': [
                            480 * b, 0.0,
                            720 * b, 85.0,
                            960 * b, 0.0,
                            1920 * b, 0.0,
                            2160 * b, -70.0,
                            2400 * b, 0.0,
                        ],
                    },
                    'loudness': {'mode': 'linear', 'points': [480 * b, 3.0, 960 * b, 6.0, 2400 * b, -3.0]},
                    'breathiness': {'mode': 'linear', 'points': [480 * b, 0.25, 1920 * b, 0.5]},
                    'tension': {'mode': 'linear', 'points': [480 * b, 0.3, 1920 * b, -0.2]},
                    'gender': {'mode': 'linear', 'points': [480 * b, 0.15, 1920 * b, -0.15]},
                },
                'pitchControls': [
                    {'type': 'point', 'pos': 480 * b, 'pitch': 60.0},
                    {'type': 'point', 'pos': 720 * b, 'pitch': 61.2},
                    {'type': 'point', 'pos': 960 * b, 'pitch': 60.0},
                    {'type': 'point', 'pos': 1920 * b, 'pitch': 62.0},
                    {'type': 'point', 'pos': 2160 * b, 'pitch': 63.0},
                    {'type': 'point', 'pos': 2400 * b, 'pitch': 62.0},
                ],
                'notes': [
                    {'onset': 480 * b, 'duration': 480 * b, 'lyrics': 'あ', 'pitch': 60, 'phonemes': ''},
                    {'onset': 960 * b, 'duration': 480 * b, 'lyrics': '-', 'pitch': 60, 'phonemes': ''},
                    {'onset': 1920 * b, 'duration': 480 * b, 'lyrics': 'い', 'pitch': 62, 'phonemes': ''},
                    {'onset': 2400 * b, 'duration': 480 * b, 'lyrics': 'う', 'pitch': 64, 'phonemes': ''},
                ],
            },
            'mainRef': {
                'groupID': '00000000-0000-0000-0000-000000000001',
                'blickOffset': 0,
                'pitchOffset': 0,
                'isInstrumental': False,
                'database': {'name': 'Demo', 'language': 'japanese', 'phoneset': 'romaji'},
                'voice': {},
            },
            'groups': [],
        }],
    }
    path.write_text(json.dumps(svp, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def _make_midi_with_continuations(path: Path) -> Path:
    import mido
    from vwa.formats.midi_io import new_midi, write_midi

    mid = new_midi()
    t0 = mido.MidiTrack()
    t0.append(mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(120), time=0))
    t0.append(mido.MetaMessage('time_signature', numerator=4, denominator=4, time=0))
    t1 = mido.MidiTrack()
    t1.append(mido.MetaMessage('track_name', name='Lead', time=0))
    notes = [(480, 480, 60, 'あ'), (960, 480, 60, '-'), (1440, 480, 62, 'い')]
    cursor = 0
    for onset, dur, pitch, lyr in notes:
        t1.append(mido.MetaMessage('lyrics', text=lyr, time=onset - cursor))
        t1.append(mido.Message('note_on', note=pitch, velocity=90, time=0))
        t1.append(mido.Message('note_off', note=pitch, velocity=0, time=dur))
        cursor = onset + dur
    mid.tracks.extend([t0, t1])
    write_midi(mid, path)
    return path


def _convert(src: Path, src_fmt: str, dst: Path, dst_fmt: str, *, use_hf: bool = False,
             pitch_mode: str = 'keep', lyric_mode: str = 'adapt') -> dict:
    payload = {
        'source_path': str(src),
        'source_format': src_fmt,
        'target_format': dst_fmt,
        'selected_vocal_indices': [0],
        'planned_outputs': [{'path': str(dst)}],
        'output_dir': str(dst.parent),
        'use_high_fidelity_reader': use_hf,
        'options': {
            'pitch_mode': pitch_mode,
            'lyric_mode': lyric_mode,
            'include_instrumental': False,
            'split_tracks': False,
        },
    }
    # Include the source digest normally supplied by the public conversion service.
    if src_fmt in ('ustx', 'mid'):
        from hashlib import sha256
        digest_key = 'source_ustx_sha256' if src_fmt == 'ustx' else 'source_midi_sha256'
        payload[digest_key] = sha256(src.read_bytes()).hexdigest()
        if src_fmt == 'ustx':
            payload['selected_ustx_track_indices'] = [0]
    from vwa.formats.project_convert_service import _run_conversion_batch
    return _run_conversion_batch(payload, runner=lambda _command, request, **_kw: _handle_convert(request))


def _native_has_pitch(path: Path, fmt: str) -> bool:
    import numpy as np
    snap = read_source(path)
    _, layout = snap.score.geometry
    curve_data = layout.sequence if fmt == 'vsqx' else snap.data
    step_native = getattr(layout, 'step', _BLICK_PER_TICK) or _BLICK_PER_TICK
    for row in layout.tracks:
        if row.instrumental:
            continue
        for placement in row.placements:
            part_ref = layout.native.parts.get((row.index, placement.key))
            if part_ref is None:
                continue
            part_obj = at_path(curve_data, part_ref.path)
            curves = _collect(curve_data, fmt, part_obj)
            if not curves:
                continue
            for note in placement.notes:
                if note.pitch is None:
                    continue
                if fmt == 'svp':
                    ls, le = float(note.data['onset']), float(note.data['onset'] + note.data['duration'])
                else:
                    ls = note.data['onset'] / step_native
                    le = (note.data['onset'] + note.data['duration']) / step_native
                grid = np.linspace(ls, le, 20)
                cents, valid = sample_conversion_pitch(curves, grid, int(round(note.pitch)))
                if np.any(valid & (np.abs(cents - note.pitch * 100.0) > 10.0)):
                    return True
    return False


@unittest.skipUnless(_has_export_runtime(), 'LibreSVIP export runtime not available in this sandbox')
class FormatConversionMatrixTests(unittest.TestCase):
    def test_01_sv2_high_fidelity_preserves_pitch_and_expressions_across_targets(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='fmt-sv2-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            sv2 = _make_sv2_with_pitch_and_expressions(root / 'source_sv2.svp')

            # Convert SV2 (with cubic pitchDelta + SV2 pitchControls + 4 expressions) to all pitch targets
            for target_fmt, ext in (
                ('svp', '.svp'), ('ustx', '.ustx'), ('vpr', '.vpr'),
                ('vsqx', '.vsqx'), ('ufdata', '.ufdata'), ('acep', '.acep'),
                ('ust', '.ust'), ('svip', '.svip'), ('ccs', '.ccs'), ('dspx', '.dspx'),
            ):
                with self.subTest(target=target_fmt):
                    out = root / f'out_{target_fmt}{ext}'
                    res = _convert(sv2, 'svp', out, target_fmt, use_hf=True)
                    self.assertTrue(out.is_file() and out.stat().st_size > 0)
                    self.assertTrue(res['outputs'][0]['verified'], (target_fmt, res))
                    if target_fmt in ('svp', 'ustx', 'vpr', 'vsqx', 'ufdata', 'acep'):
                        self.assertTrue(_native_has_pitch(out, target_fmt),
                                        f'SV2 pitch lost when converting to {target_fmt}')
                    if target_fmt == 'ustx':
                        curves = read_source(out).data['voice_parts'][0]['curves']
                        self.assertTrue({'dyn', 'brec', 'tenc'} <= {c['abbr'] for c in curves})
                    if target_fmt == 'acep':
                        data = read_source(out).data
                        self.assertEqual(data['container'], 'acep2')
                        params = data['project']['tracks'][0]['patterns'][0]['parameters']
                        for channel in ('pitchDelta', 'energy', 'breathiness', 'tension', 'gender'):
                            self.assertTrue(params[channel][0]['points'], channel)
                    if target_fmt == 'svp':
                        data = json.loads(out.read_text(encoding='utf-8').rstrip('\x00'))
                        params = data['tracks'][0]['mainGroup']['parameters']
                        self.assertTrue(len(params.get('loudness', {}).get('points', [])) >= 4, 'loudness lost')
                        self.assertTrue(len(params.get('breathiness', {}).get('points', [])) >= 4, 'breathiness lost')
                        self.assertTrue(len(params.get('tension', {}).get('points', [])) >= 4, 'tension lost')
                        self.assertTrue(len(params.get('gender', {}).get('points', [])) >= 4, 'gender lost')

            # Also verify non-pitch targets (mid, musicxml, lrc, srt)
            for target_fmt, ext in (('mid', '.mid'), ('musicxml', '.musicxml'), ('lrc', '.lrc'), ('srt', '.srt')):
                with self.subTest(target=target_fmt):
                    out = root / f'out_{target_fmt}{ext}'
                    res = _convert(sv2, 'svp', out, target_fmt, use_hf=True)
                    self.assertTrue(out.is_file() and out.stat().st_size > 0)
                    self.assertTrue(res['outputs'][0]['verified'], (target_fmt, res))

    def test_02_all_core_bidirectional_conversion_matrix_preserves_notes_and_pitch(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='fmt-matrix-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            sv2 = _make_sv2_with_pitch_and_expressions(root / 'seed.svp')
            mid = _make_midi_with_continuations(root / 'seed.mid')

            # Generate canonical source seeds for each core format with real pitch curves
            seeds = {'svp': sv2, 'mid': mid}
            for fmt in ('ustx', 'vpr', 'vsqx', 'ufdata', 'acep'):
                seed_path = root / f'seed.{fmt}'
                _convert(sv2, 'svp', seed_path, fmt, use_hf=True)
                seeds[fmt] = seed_path
                self.assertTrue(_native_has_pitch(seed_path, fmt), f'Seed {fmt} missing pitch')

            core_targets = ('acep', 'svp', 'ustx', 'vpr', 'vsqx', 'ufdata', 'mid')
            for src_fmt, src_path in seeds.items():
                for dst_fmt in core_targets:
                    if src_fmt == dst_fmt:
                        continue
                    with self.subTest(direction=f'{src_fmt}->{dst_fmt}'):
                        out = root / f'{src_fmt}_to_{dst_fmt}.{dst_fmt}'
                        res = _convert(src_path, src_fmt, out, dst_fmt, use_hf=(src_fmt in ('svp', 'acep')))
                        self.assertTrue(res['outputs'][0]['verified'], f'{src_fmt}->{dst_fmt} failed verification')
                        if SPECS_BY_ID[src_fmt].supports_pitch and SPECS_BY_ID[dst_fmt].supports_pitch:
                            self.assertTrue(_native_has_pitch(out, dst_fmt),
                                            f'Pitch dropped in {src_fmt}->{dst_fmt}')
                        if src_fmt == 'mid' and dst_fmt == 'svp':
                            data = json.loads(out.read_text(encoding='utf-8').rstrip('\x00'))
                            lyrics = [n['lyrics'] for n in data['tracks'][0]['mainGroup']['notes']]
                            self.assertIn('-', lyrics, f'MIDI->SVP lost continuation marker: {lyrics}')
                            self.assertNotIn('la', lyrics, f'MIDI->SVP turned - into la: {lyrics}')

    def test_03_pitch_strip_clears_pitch_on_targets(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='fmt-strip-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            sv2 = _make_sv2_with_pitch_and_expressions(root / 'seed.svp')
            for dst_fmt in ('svp', 'ustx', 'vpr', 'vsqx', 'ufdata', 'acep'):
                with self.subTest(strip_target=dst_fmt):
                    out = root / f'stripped.{dst_fmt}'
                    res = _convert(sv2, 'svp', out, dst_fmt, use_hf=True, pitch_mode='strip')
                    self.assertTrue(res['outputs'][0]['verified'])
                    self.assertFalse(_native_has_pitch(out, dst_fmt), f'Pitch not stripped for {dst_fmt}')
                    if dst_fmt == 'acep':
                        params = read_source(out).data['project']['tracks'][0]['patterns'][0]['parameters']
                        self.assertFalse(params['pitchDelta'])
                        self.assertTrue(params['tension'])

    def test_04_tuning_multiformat_sessions_preserve_notes_and_pitch(self):
        from vwa.tuning import style_presets, tuning_workflow as tw
        preset_key = next(k for k in style_presets.PRESETS if k != 'none')

        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='fmt-tune-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            # Clean SV1 seed (no pitchControls) so tuning pitch/style applies across all 5 writable formats
            sv1_path = root / 'clean_sv1.svp'
            sv2_path = _make_sv2_with_pitch_and_expressions(root / 'raw_sv2.svp')
            _convert(sv2_path, 'svp', sv1_path, 'svp', use_hf=True, pitch_mode='strip')

            for fmt in ('svp', 'ustx', 'vpr', 'vsqx', 'ufdata'):
                with self.subTest(tuning_format=fmt):
                    src = sv1_path if fmt == 'svp' else root / f'tune_src.{fmt}'
                    if fmt != 'svp':
                        _convert(sv1_path, 'svp', src, fmt, use_hf=False, pitch_mode='strip')
                    sess = tw.create_session(src, root / f'sess_{fmt}')
                    result = tw.run_session(sess, {'performance_style': preset_key, 'style_strength': 0.8, 'style_pitch': True, 'track_indices': [0]})
                    out = root / f'tuned_{fmt}.{fmt}'
                    tw.export_verified_copy(result, out)
                    self.assertTrue(out.is_file() and out.stat().st_size > 0)
                    snap = read_source(out)
                    _, layout = snap.score.geometry
                    self.assertEqual(sum(t.note_count for t in layout.tracks if not t.instrumental), 4)
                    self.assertTrue(_native_has_pitch(out, fmt), f'Tuning output missing pitch for {fmt}')


if __name__ == '__main__':
    unittest.main()
