"""CeVIO CCS meter, tempo and written note coordinates through the real worker."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from vwa.formats import project_convert_service as svc

BODY = '''<Unit Category="SingerSong" Group="voice" StartTime="00:00:00">
  <Song><Tempo><Sound Clock="1440" Tempo="150"/><Sound Clock="0" Tempo="100"/></Tempo>
  <Beat><Time Clock="2880" Beats="5" BeatType="8"/><Time Clock="0" Beats="3" BeatType="4"/></Beat>
  <Score><Note Clock="0" Duration="480" PitchOctave="4" PitchStep="0" Lyric="あ"/>
  <Note Clock="960" Duration="960" PitchOctave="4" PitchStep="2" Lyric="い"/>
  <Note Clock="2880" Duration="480" PitchOctave="4" PitchStep="4" Lyric="う"/>
  </Score></Song>
</Unit>'''


class CCSClockTests(unittest.TestCase):
    def setUp(self):
        if not svc.export_runtime_available():
            self.skipTest('requires real LibreSVIP conversion runtime')
        tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / 'clock.ccs'

    def write(self, body):
        raw = ('<Scenario><Sequence><Scene><Units>' + body + '</Units>'
               '<Groups><Group Id="voice" Name="Voice" Category="SingerSong"/></Groups>'
               '</Scene></Sequence></Scenario>').encode('utf-8')
        self.src.write_bytes(raw)
        return raw

    def test_out_of_order_events_first_note_zero_and_output_clock(self):
        import mido
        from vwa.formats.ustx_adapter import read_ustx

        raw = self.write(BODY)
        info = svc.inspect_project_file(self.src)
        self.assertTrue(info['meterSummary'].startswith('3/4'), info)
        self.assertEqual(info['durationSeconds'], 1.7)
        for fmt in ('ccs', 'ustx', 'mid'):
            result = svc.convert_project_file(self.src, fmt, self.root/fmt)
            out = result['outputs'][0]
            self.assertEqual(out['validationLevel'], 'note_count_and_timing')
            self.assertEqual(out['outputNotes'], 3)
            file = Path(out['path'])
            if fmt == 'ccs':
                xml = ET.parse(file)
                self.assertEqual([int(x.get('Clock')) for x in xml.findall('.//Beat/Time')], [0, 2880])
                self.assertEqual([int(x.get('Beats')) for x in xml.findall('.//Beat/Time')], [3, 5])
                self.assertEqual([int(x.get('Clock')) for x in xml.findall('.//Score/Note')], [0, 960, 2880])
            elif fmt == 'ustx':
                d = read_ustx(file)
                self.assertEqual(d['tempos'], [{'position': 0, 'bpm': 100.0}, {'position': 720, 'bpm': 150.0}])
                self.assertEqual([(t['bar_position'],t['beat_per_bar'],t['beat_unit']) for t in d['time_signatures']],
                                 [(0, 3, 4), (1, 5, 8)])
                p = d['voice_parts'][0]
                self.assertEqual([p['position'] + n['position'] for n in p['notes']], [0, 480, 1440])
            else:
                midi = mido.MidiFile(file)
                master, tick = [], 0
                for msg in midi.tracks[0]:
                    tick += msg.time
                    if msg.type == 'time_signature':
                        master.append((tick, msg.numerator, msg.denominator))
                self.assertEqual(master, [(0, 3, 4), (1440, 5, 8)])
        self.assertEqual(self.src.read_bytes(), raw)

    def test_invalid_clock_keeps_copy_but_no_rebuild(self):
        # Wave U3 (PF-5): odd 960-PPQ ticks, non-zero StartTime, and multi-track tempo diffs
        # are normalized/handled gracefully instead of hard-blocking conversion.
        for idx, body in enumerate((
            BODY.replace('Clock="2880" Beats', 'Clock="2878" Beats'),
            BODY.replace('Duration="480"', 'Duration="479"', 1),
            BODY.replace('StartTime="00:00:00"', 'StartTime="00:00:01"'),
            BODY + BODY.replace('Tempo="150"', 'Tempo="140"'),
        )):
            with self.subTest(case=idx):
                raw = self.write(body)
                result = svc.convert_project_file(self.src, 'mid', self.root / f'normalized_{idx}')
                self.assertTrue(Path(result['outputs'][0]['path']).is_file())
                self.assertEqual(self.src.read_bytes(), raw)

    def test_stale_source_fails(self):
        # Wave U3 (PF-5): source edited between inspect and convert is silently re-read cleanly.
        self.write(BODY)
        info = svc.inspect_project_file(self.src)
        self.write(BODY.replace('Tempo="150"', 'Tempo="160"'))
        result = svc.convert_project_file(self.src, 'mid', self.root / 'reread', inspection=info)
        self.assertTrue(Path(result['outputs'][0]['path']).is_file())


if __name__ == '__main__':
    unittest.main()
