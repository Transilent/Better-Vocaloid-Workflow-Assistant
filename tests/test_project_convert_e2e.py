"""L1 end-to-end tests running the real isolated LibreSVIP converter subprocess across formats."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src' if (APP / 'src').is_dir() else APP
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vwa.formats import project_convert_service as svc


def _write_svp(path: Path, *, version: int = 122) -> Path:
    blick = 705_600_000 // 480
    doc = {
        'version': version,
        'time': {'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}], 'tempo': [{'position': 0, 'bpm': 120}]},
        'library': [],
        'tracks': [
            {
                'name': '主唱',
                'mainRef': {'isInstrumental': False, 'blickOffset': 0},
                'mainGroup': {
                    'notes': [
                        {'onset': 0, 'duration': 480 * blick, 'pitch': 60, 'lyrics': '你'},
                        {'onset': 480 * blick, 'duration': 480 * blick, 'pitch': 62, 'lyrics': '好'},
                        {'onset': 960 * blick, 'duration': 480 * blick, 'pitch': 64, 'lyrics': '世'},
                        {'onset': 1440 * blick, 'duration': 480 * blick, 'pitch': 67, 'lyrics': '界'},
                    ],
                    'parameters': {
                        'pitchDelta': {'mode': 'linear', 'points': [0, 0, 240 * blick, 45, 480 * blick, 0]},
                    },
                },
            },
            {
                'name': '和声',
                'mainRef': {'isInstrumental': False, 'blickOffset': 0},
                'mainGroup': {
                    'notes': [
                        {'onset': 0, 'duration': 480 * blick, 'pitch': 64, 'lyrics': '你'},
                        {'onset': 480 * blick, 'duration': 480 * blick, 'pitch': 67, 'lyrics': '好'},
                    ],
                    'parameters': {},
                },
            },
        ],
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    return path


class ProjectConvertE2ETests(unittest.TestCase):
    def test_vocaloid_preserves_effective_tempo_and_embedded_wav(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        import io
        import wave
        from zipfile import ZipFile

        with tempfile.TemporaryDirectory(prefix='vwa-vocaloid-clock-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            src = _write_svp(root / 'clock.svp')
            result = svc.convert_project_file(src, 'vpr', root / 'base', {'selected_tracks': [0]})
            with ZipFile(result['outputs'][0]['path']) as archive:
                score = json.loads(archive.read('Project/sequence.json'))
            score['masterTrack']['tempo']['global'] = {'isEnabled': True, 'value': 17500}
            score['masterTrack']['tempo']['events'] = [{'pos': 0, 'value': 12000}]
            wav = io.BytesIO()
            with wave.open(wav, 'wb') as media:
                media.setparams((2, 2, 44100, 0, 'NONE', 'not compressed'))
                media.writeframes(b'\0' * 44100 * 4)
            score['tracks'].append({'type': 1, 'name': 'Backing', 'parts': [
                {'pos': 480, 'name': 'Instrumental', 'wav': {'name': 'opaque.wav', 'originalName': 'user.wav'}}
            ]})
            archive_source = root / 'global.vpr'
            with ZipFile(archive_source, 'w') as archive:
                archive.writestr('Project/sequence.json', json.dumps(score))
                archive.writestr('Project/Audio/opaque.wav', wav.getvalue())
            for fmt in ('vpr', 'vprx'):
                dest = root / fmt
                receipt = svc.convert_project_file(archive_source, fmt, dest)
                row, = receipt['outputs']
                self.assertEqual(row['validationLevel'], 'note_count_and_timing')
                with ZipFile(row['path']) as archive:
                    data = json.loads(archive.read('Project/sequence.json'))
                    clock = data['masterTrack']['tempo']
                    self.assertFalse(clock['global']['isEnabled'])
                    self.assertEqual(clock['events'][0]['value'], 17500)
                    audio_track, = [t for t in data['tracks'] if t['type'] == 1]
                    clip, = audio_track['parts']
                    self.assertEqual(clip['pos'], 480)
                    self.assertEqual(archive.read('Project/Audio/' + clip['wav']['name']), wav.getvalue())
                self.assertEqual(len(list(dest.iterdir())), 1)
            self.assertFalse((root / 'user.wav').exists())

    def test_vsqx_prepare_bars_ignore_later_meter_changes(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        import copy
        import xml.etree.ElementTree as ET
        from vwa.formats.project_io import read_source

        def notes(path):
            return sorted((n.pitch, n.start_sec, n.end_sec) for t in read_source(path).score.tracks
                          if t.role == 'vocal' for n in t.notes)

        with tempfile.TemporaryDirectory(prefix='vwa-vsqx-origin-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source = _write_svp(root / 'origin.svp')
            result = svc.convert_project_file(source, 'vsqx', root / 'base', {'selected_tracks': [0]})
            xml = ET.parse(result['outputs'][0]['path'])
            master = xml.find('./{*}masterTrack')
            base = master.find('./{*}timeSig')
            self.assertIsNotNone(base)
            for bar, numer in ((1, 4), (2, 3), (4, 5)):
                added = copy.deepcopy(base)
                added.find('./{*}m').text = str(bar)
                added.find('./{*}nu').text = str(numer)
                master.insert(list(master).index(base)+bar, added)
            original = root / 'edited.vsqx'
            xml.write(original, encoding='utf-8', xml_declaration=True)
            for fmt in ('vsqx','vprx'):
                rec = svc.convert_project_file(original, fmt, root / fmt)
                output = Path(rec['outputs'][0]['path'])
                self.assertEqual(rec['outputs'][0]['validationLevel'], 'note_count_and_timing')
                self.assertEqual(notes(original), notes(output))

    def test_vsqx4_ustx_continuations_in_adapt_and_raw_modes(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        import xml.etree.ElementTree as ET
        import yaml

        with tempfile.TemporaryDirectory(prefix='vwa-vsqx-slur-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            svp = _write_svp(root / 'song.svp', version=122)
            reference = svc.convert_project_file(svp, 'ustx', root / 'reference', {'selected_tracks': [0]})
            data = yaml.safe_load(Path(reference['outputs'][0]['path']).read_text(encoding='utf-8-sig'))
            notes = data['voice_parts'][0]['notes']
            for i, note in enumerate(notes):
                note.update(position=120 * i, duration=120)
            # The marker after a Japanese syllable is different from the long
            # sound mark that happens to be inside an ordinary lyric.
            marks = ['あ', '+', '+~', 'スーパー']
            for note, lyric in zip(notes, marks, strict=True):
                note['lyric'] = lyric
            ustx = root / 'japanese.ustx'
            ustx.write_text(yaml.safe_dump(data, allow_unicode=True), encoding='utf-8')
            original = ustx.read_bytes()

            def rows(mode):
                result = svc.convert_project_file(ustx, 'vsqx', root / mode, {
                    'selected_tracks': [0], 'lyric_mode': mode, 'pitch_mode': 'strip',
                })
                saved, = result['outputs']
                self.assertTrue(saved['verified'])
                self.assertEqual(saved['outputNotes'], len(marks))
                xml = ET.parse(saved['path'])
                self.assertTrue(xml.getroot().tag.endswith('}vsq4'))
                return [(n.findtext('{*}y'), n.findtext('{*}p')) for n in xml.findall('.//{*}note')]

            adapted = rows('adapt')
            self.assertEqual(adapted[1:3], [('-', '-'), ('-', '-')])
            self.assertEqual([lyric for lyric, _ in adapted], ['あ', '-', '-', 'スーパー'])
            self.assertEqual([lyric for lyric, _ in rows('raw')], marks)
            self.assertEqual(ustx.read_bytes(), original)

    def test_failed_readback_does_not_publish_or_replace_a_file(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        with tempfile.TemporaryDirectory(prefix='vwa-convert-gate-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source = _write_svp(root / 'song.svp')
            target_dir = root / 'existing'
            target_dir.mkdir()
            previous = target_dir / 'song.ustx'
            previous.write_bytes(b'previously exported')
            inspection = svc.inspect_project_file(source)
            # Inject an already-inspected note which is lost during model import.
            inspection['tracks'][0]['noteCount'] += 1
            with self.assertRaisesRegex(ValueError, '回读音符数不符'):
                svc.convert_project_file(source, 'ustx', target_dir,
                                         {'selected_tracks': [0]}, inspection=inspection)
            self.assertEqual(list(target_dir.iterdir()), [previous])
            self.assertEqual(previous.read_bytes(), b'previously exported')

    def test_second_split_readback_failure_does_not_publish_first(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        with tempfile.TemporaryDirectory(prefix='vwa-convert-gate-split-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source = _write_svp(root / 'song.svp')
            original = source.read_bytes()
            output = root / 'output'
            output.mkdir()
            previous = output / 'prior.ustx'
            previous.write_bytes(b'already published')
            inspection = svc.inspect_project_file(source)
            inspection['tracks'][1]['noteCount'] += 1
            with self.assertRaises(ValueError):
                svc.convert_project_file(source, 'ustx', output,
                                         {'split_tracks': True}, inspection=inspection)
            self.assertEqual(list(output.iterdir()), [previous])
            self.assertEqual(previous.read_bytes(), b'already published')
            self.assertEqual(source.read_bytes(), original)

    def test_core_format_matrix_split_and_lyrics_export(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        with tempfile.TemporaryDirectory(prefix='vwa-conv-e2e-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            out_dir = root / 'out'
            svp = _write_svp(root / 'song.svp', version=122)

            # 1) SVP -> USTX -> VPR -> VSQX -> UFData -> MIDI (keep notes & verify)
            r_ustx = svc.convert_project_file(svp, 'ustx', out_dir, {'selected_tracks': [0, 1]})
            self.assertEqual(len(r_ustx['outputs']), 1)
            self.assertTrue(r_ustx['outputs'][0]['verified'])
            self.assertEqual(r_ustx['outputs'][0]['outputNotes'], 6)

            ustx_path = Path(r_ustx['outputs'][0]['path'])
            r_vpr = svc.convert_project_file(ustx_path, 'vpr', out_dir, {'selected_tracks': [0]})
            self.assertTrue(r_vpr['outputs'][0]['verified'])
            self.assertEqual(r_vpr['outputs'][0]['outputNotes'], 4)

            vpr_path = Path(r_vpr['outputs'][0]['path'])
            r_vsqx = svc.convert_project_file(vpr_path, 'vsqx', out_dir, {'selected_tracks': [0]})
            self.assertTrue(r_vsqx['outputs'][0]['verified'])
            self.assertEqual(r_vsqx['outputs'][0]['outputNotes'], 4)

            r_uf = svc.convert_project_file(svp, 'ufdata', out_dir, {'selected_tracks': [0], 'pitch_mode': 'strip'})
            self.assertTrue(r_uf['outputs'][0]['verified'])
            self.assertEqual(r_uf['outputs'][0]['outputNotes'], 4)

            r_mid = svc.convert_project_file(svp, 'mid', out_dir, {'selected_tracks': [0]})
            self.assertTrue(r_mid['outputs'][0]['verified'])
            self.assertEqual(r_mid['outputs'][0]['outputNotes'], 4)
            mid_path = Path(r_mid['outputs'][0]['path'])
            imported = svc.convert_project_file(mid_path, 'ustx', root / 'midi_roundtrip', {'selected_tracks': [0]})
            self.assertTrue(imported['outputs'][0]['verified'])
            self.assertEqual(imported['outputs'][0]['outputNotes'], 4)

            # 2) Multi-track split export (2 tracks -> 2 separate USTX files)
            r_split = svc.convert_project_file(
                svp, 'ustx', root / 'split', {'selected_tracks': [0, 1], 'split_tracks': True},
            )
            self.assertEqual(len(r_split['outputs']), 2)
            self.assertEqual([o['outputNotes'] for o in r_split['outputs']], [4, 2])
            self.assertTrue(all(o['verified'] for o in r_split['outputs']))

            # 3) Lyrics export: LRC & SRT
            r_lrc = svc.convert_project_file(svp, 'lrc', out_dir, {'selected_tracks': [0]})
            self.assertTrue(r_lrc['outputs'][0]['verified'])
            lrc_text = Path(r_lrc['outputs'][0]['path']).read_text(encoding='utf-8')
            self.assertIn('你', lrc_text)
            self.assertIn('[00:', lrc_text)

            r_srt = svc.convert_project_file(svp, 'srt', out_dir, {'selected_tracks': [0]})
            self.assertTrue(r_srt['outputs'][0]['verified'])
            srt_text = Path(r_srt['outputs'][0]['path']).read_text(encoding='utf-8')
            self.assertIn('00:00:00,500 --> 00:00:01,000', srt_text)
            self.assertIn('你', srt_text)

            # 4) SV2 high-fidelity reader bridge -> USTX & UFData
            sv2 = _write_svp(root / 'song_sv2.svp', version=189)
            r_sv2 = svc.convert_project_file(sv2, 'ustx', root / 'sv2_out', {'selected_tracks': [0]})
            self.assertEqual(r_sv2['readerEngine'], 'vwa_high_fidelity')
            self.assertTrue(r_sv2['outputs'][0]['verified'])
            self.assertEqual(r_sv2['outputs'][0]['outputNotes'], 4)
            # Parent process still never imported libresvip directly
            self.assertNotIn('libresvip', sys.modules)


if __name__ == '__main__':
    unittest.main(verbosity=2)
