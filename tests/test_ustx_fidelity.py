"""USTX native clips, non-sung controls, and verified physical cross-format selection."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from vwa.formats import project_convert_service as svc
from vwa.formats.project_score_reader import read_score
from vwa.formats.ustx_adapter import read_ustx


def _note(pos, dur, key, lyric):
    return {'position': pos, 'duration': dur, 'tone': key, 'lyric': lyric}


def _fixture(path, *, graph=False, invalid=False):
    obj = {
        'name': 'USTX 0.10 controls and empty tracks',
        'ustx_version': '0.10', 'resolution': 480, 'bpm': 100,
        'tempos': [{'position': 0, 'bpm': 100}, {'position': 720, 'bpm': 150}],
        'time_signatures': [{'bar_position': 0, 'beat_per_bar': 3, 'beat_unit': 4}],
        'tracks': [{'track_name': name} for name in ('Empty', 'Only control', 'Voice', 'Harmony', 'WAV')],
        'voice_parts': [
            {'name': 'Empty', 'track_no': 0, 'position': 0, 'notes': []},
            {'name': 'Marker only', 'track_no': 1, 'position': 0, 'notes': [_note(0, 120, 42, 'R')]},
            {'name': 'Verse', 'track_no': 2, 'position': 480, 'notes': [
                _note(0, 120, 60, 'ah'), _note(120, 60, 48, 'SP'), _note(180, 60, 49, 'AP'),
                _note(240, 180, 62, 'sing'),
            ], 'curves': [{'abbr': 'pitd', 'xs': [0, 120], 'ys': [5, 15], 'mask': [1, 0]}]},
            {'name': 'Harmony', 'track_no': 3, 'position': 0, 'notes': [_note(0, 360, 67, 'oh')]},
        ],
        'wave_parts': [{'track_no': 4, 'position': 80, 'relative_path': 'media/test.wav',
                        'skip_ms': 12, 'trim_ms': 24, 'file_duration_ms': 100, 'name': 'Beat'}],
        'expressions': {'pitd': {'name': 'Pitch', 'abbr': 'pitd', 'type': 'MaskedCurve', 'is_flag': False,
                                 'min': -1200, 'max': 1200, 'default_value': 0}},
    }
    if graph:
        obj['expression_graphs'] = [{'name': 'custom', 'nodes': []}]
    if invalid:
        obj['voice_parts'][2]['notes'][0]['duration'] = 0
    path.write_text(yaml.safe_dump(obj, allow_unicode=True, sort_keys=False), encoding='utf-8-sig')
    return obj


class USTXFidelityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        wav = self.root / 'media' / 'test.wav'
        wav.parent.mkdir()
        with wave.open(str(wav), 'wb') as audio:
            audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            audio.writeframes(b'\0' * 1600)
        self.src = self.root / 'source.ustx'
        self.doc = _fixture(self.src)

    def test_exact_same_folder_and_path_rebase_without_runtime(self):
        with patch.object(svc, 'export_runtime_available', return_value=False):
            exact = svc.convert_project_file(self.src, 'ustx')
            new = svc.convert_project_file(self.src, 'ustx', self.root / 'elsewhere')
        output, = exact['outputs']
        self.assertEqual(output['outputNotes'], 6)
        self.assertEqual(output['validationLevel'], 'ustx_native')
        self.assertTrue(output['byteIdentical'])
        self.assertEqual(Path(output['path']).read_bytes(), self.src.read_bytes())
        relocated, = new['outputs']
        self.assertEqual(relocated['rebasedAudioRefs'], 1)
        path = Path(relocated['path'])
        actual = read_ustx(path)
        ref = actual['wave_parts'][0]['relative_path']
        self.assertEqual((path.parent / ref).read_bytes(), (self.root/'media'/'test.wav').read_bytes())
        actual['wave_parts'][0]['relative_path'] = self.doc['wave_parts'][0]['relative_path']
        self.assertEqual(actual, self.doc)
        self.assertEqual(read_ustx(self.src), self.doc)

    def test_selected_split_keeps_controls_masks_and_track_slots(self):
        result = svc.convert_project_file(self.src, 'ustx', self.root/'split', {
            'selected_tracks': [2, 3], 'split_tracks': True, 'include_instrumental': False,
        })
        one, two = result['outputs']
        self.assertEqual([one['outputNotes'], two['outputNotes']], [4, 1])
        for row, part_idx in zip((one, two), (2, 3), strict=True):
            output = read_ustx(row['path'])
            self.assertEqual(output['tracks'], self.doc['tracks'])
            self.assertEqual(output['voice_parts'], [self.doc['voice_parts'][part_idx]])
            self.assertEqual(output['wave_parts'], [])
            self.assertEqual(output['expressions'], self.doc['expressions'])

    def test_native_refuses_stale_source_graph_filter_and_pitch_strip(self):
        info = svc.inspect_project_file(self.src)
        # Wave U3 (PF-5): USTX -> USTX supports pitch_mode='strip' and silently re-reads edited sources.
        stripped = svc.convert_project_file(self.src, 'ustx', self.root / 'stripped', options={'pitch_mode': 'strip'}, inspection=info)
        self.assertTrue(Path(stripped['outputs'][0]['path']).is_file())
        _fixture(self.src, graph=True)
        reread = svc.convert_project_file(self.src, 'ustx', self.root / 'reread', inspection=info)
        self.assertTrue(read_ustx(reread['outputs'][0]['path']).get('expression_graphs'))
        # Wave T2 (A10): expression_graphs no longer blocks native track filtering; untouched graphs are preserved.
        split_res = svc.convert_project_file(self.src, 'ustx', self.root / 'graph-split', options={'selected_tracks': [2]})
        split_doc = read_ustx(split_res['outputs'][0]['path'])
        self.assertTrue(split_doc.get('expression_graphs'))
        self.assertEqual(len(split_doc['voice_parts']), 1)
        result = svc.convert_project_file(self.src, 'ustx')
        self.assertTrue(result['outputs'][0]['byteIdentical'])

    def test_cross_format_selects_physical_track_and_does_not_shift_tempo(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        result = svc.convert_project_file(self.src, 'mid', options={'selected_tracks': [2]})
        out, = result['outputs']
        self.assertEqual(out['validationLevel'], 'note_count_and_timing')
        self.assertEqual(out['outputNotes'], 2)
        self.assertIn('AP × 1, SP × 1', result['warnings'][0])
        score = read_score(out['path'])
        self.assertEqual([(n['onset_tick'], n['end_tick'], n['pitch']) for n in score['notes']],
                         [(480, 600, 60), (720, 900, 62)])
        self.assertEqual([(t['tick'], t['bpm']) for t in score['timing']['tempo_events']],
                         [(0, 100.0), (720, 150.0)])
        result = svc.convert_project_file(self.src, 'mid', self.root/'split-midi', {
            'selected_tracks': [1, 2, 3], 'split_tracks': True,
        })
        self.assertEqual([row['outputNotes'] for row in result['outputs']], [2, 1])
        self.assertIn('R × 1', result['warnings'][0])

    def test_unknown_invalid_note_is_not_treated_as_a_known_control(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        _fixture(self.src, invalid=True)
        with self.assertRaisesRegex(ValueError, '无法映射的音符'):
            svc.convert_project_file(self.src, 'mid')
        self.assertFalse(list(self.root.glob('*.mid')))


if __name__ == '__main__':
    unittest.main()
