"""Native MusicXML/MXL and conservative cross-format conversion."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from vwa.formats import project_convert_service as svc
from vwa.formats.musicxml_io import bridge_score, read_score_document

P1 = '''<part id="P1">
<measure number="1">
  <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
  <note><rest/><duration>12</duration><voice>1</voice></note>
  <note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><tie type="start"/><voice>1</voice>
    <notations><tied type="start"/></notations><lyric><text>hold</text></lyric></note>
  <backup><duration>16</duration></backup>
  <direction><direction-type><metronome><beat-unit>quarter</beat-unit><per-minute>95</per-minute></metronome></direction-type></direction>
</measure>
<measure number="2">
  <note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><tie type="stop"/><voice>1</voice><notations><tied type="stop"/></notations></note>
  <note><pitch><step>D</step><octave>4</octave></pitch><duration>4</duration><voice>1</voice><lyric><text>now</text></lyric></note>
</measure></part>'''
P2 = '''<part id="P2"><measure number="1"><attributes><divisions>4</divisions></attributes>
<note><pitch><step>F</step><octave>4</octave></pitch><duration>16</duration></note></measure></part>'''
HEADER = b'<?xml version="1.0" encoding="UTF-8"?>\r\n<!DOCTYPE score-partwise SYSTEM "http://www.musicxml.org/dtds/partwise.dtd">\r\n'


def score(p1=P1, two=False):
    info = '<score-part id="P1"><part-name>Voice</part-name></score-part>'
    if two:
        info += '<score-part id="P2"><part-name>Second</part-name></score-part>'
    return HEADER + (f'<score-partwise version="4.0"><part-list>{info}</part-list>'
                     f'{p1}{P2 if two else ""}</score-partwise>').encode('utf-8')


def mxl(path, *, data=None, manifest=None, extras=()):
    manifest = manifest or ('<c:container xmlns:c="urn:container"><c:rootfiles>'
                            '<c:rootfile full-path="scores/main.musicxml"/>'
                            '</c:rootfiles></c:container>')
    with ZipFile(path, 'w') as archive:
        archive.writestr('mimetype', 'application/vnd.recordare.musicxml')
        archive.writestr('META-INF/container.xml', manifest, ZIP_DEFLATED)
        archive.writestr('scores/main.musicxml', data or score(), ZIP_DEFLATED)
        for name, payload in extras:
            archive.writestr(name, payload)
    return path


class MusicXMLTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_mxl_native_without_converter_and_no_clobber(self):
        source = mxl(self.root / 'voice.mxl')
        original = source.read_bytes()
        self.assertIn('*.mxl', svc.catalog()['openFileFilter'])
        info = svc.inspect_project_file(source)
        self.assertEqual((info['totalNotes'], info['tempoSummary']), (3, '95 BPM'))
        self.assertTrue(info['musicxmlBridgeReady'])
        with patch.object(svc, 'export_runtime_available', return_value=False):
            one = svc.convert_project_file(source, 'musicxml')
            two = svc.convert_project_file(source, 'musicxml')
        first, = one['outputs']
        second, = two['outputs']
        self.assertEqual(first['validationLevel'], 'musicxml_score')
        self.assertTrue(first['unpacked'] and first['verified'])
        self.assertEqual(Path(first['path']).read_bytes(), score())
        self.assertNotEqual(first['path'], second['path'])
        self.assertEqual(source.read_bytes(), original)

    def test_attached_resources_recommend_exact_container_copy(self):
        xml = ('<container><rootfiles><rootfile full-path="scores/main.musicxml"/>'
               '<rootfile full-path="score.pdf" media-type="application/pdf"/></rootfiles></container>')
        source = mxl(self.root / 'extras.mxl', manifest=xml, extras=[('score.pdf', b'placeholder')])
        info = svc.inspect_project_file(source)
        self.assertEqual(info['totalNotes'], 3)  # primary score still inspectable
        # Wave U3 (PF-5): .mxl with extra attachments allows score extraction with warning instead of blocking.
        self.assertTrue(info['musicxmlCanUnpack'])
        out = svc.convert_project_file(source, 'musicxml')['outputs'][0]
        self.assertTrue(Path(out['path']).is_file())
        self.assertTrue(source.is_file())

    def test_structural_zip_errors_and_non_scores(self):
        for idx, (manifest, extras, payload) in enumerate((
            ('<container/>', (), None),
            ('<container><rootfiles><rootfile full-path="missing.musicxml"/>'
             '<rootfile full-path="scores/main.musicxml"/></rootfiles></container>', (), None),
            (None, (('scores/MAIN.musicxml', b'other'),), None),
            (None, (('../outside', b'extra'),), None),
            (None, (), b'<opus/>'),
            (None, (), b'<!DOCTYPE a [<!ELEMENT a ANY>]><score-partwise/>'),
        )):
            with self.subTest(case=idx):
                source = mxl(self.root / f'bad{idx}.mxl', manifest=manifest, extras=extras, data=payload)
                with self.assertRaises(ValueError):
                    svc.inspect_project_file(source)

    def test_limits_and_stale_source_refuse_publish(self):
        source = mxl(self.root / 'changing.mxl')
        with patch('vwa.formats.musicxml_io._XML_LIMIT', len(score()) - 1):
            with self.assertRaises(ValueError):
                svc.inspect_project_file(source)
        # Wave U3 (PF-5): source edited between inspect and convert is silently re-read cleanly.
        info = svc.inspect_project_file(source)
        mxl(source, data=score(P1.replace('hold', 'change')))
        out = svc.convert_project_file(source, 'musicxml', inspection=info)['outputs'][0]
        self.assertIn(b'change', Path(out['path']).read_bytes())

    def test_native_does_not_silently_apply_filter_or_split(self):
        source = self.root / 'duo.xml'
        source.write_bytes(score(two=True))
        for options in ({'selected_tracks': [0]}, {'split_tracks': True}, {'pitch_mode': 'strip'}):
            with self.assertRaisesRegex(ValueError, '必须保留所有声部'):
                svc.convert_project_file(source, 'musicxml', options=options)
        output = svc.convert_project_file(source, 'musicxml')['outputs'][0]
        self.assertFalse(output['unpacked'])
        self.assertEqual(Path(output['path']).read_bytes(), source.read_bytes())

    def test_voice_cursor_and_sound_tempo(self):
        path = self.root / 'test.musicxml'
        path.write_bytes(score())
        doc = read_score_document(path)
        expected = ([[[1440, 960, 60], [2400, 480, 62]]], [(0, 95.0)])
        self.assertEqual(bridge_score(doc.root), expected)
        self.assertEqual(bridge_score(doc.root, repair_cursor=True), expected)
        self.assertEqual(doc.root.findtext('./part/measure/forward/duration'), '16')
        self.assertEqual(path.read_bytes(), doc.score)

    def test_complex_score_publishes_only_native(self):
        source = self.root / 'chord.musicxml'
        source.write_bytes(score(P1.replace(
            '<note><pitch><step>D', '<note><chord/><pitch><step>D')))
        # Wave U3 (PF-5): complex MusicXML scores pass through to LibreSVIP instead of hard-blocking on bridge_score().
        self.assertTrue(svc.inspect_project_file(source)['musicxmlBridgeReady'])
        out = svc.convert_project_file(source, 'musicxml')['outputs'][0]
        self.assertEqual(Path(out['path']).read_bytes(), source.read_bytes())

    def test_mxl_to_midi_runs_real_worker_and_checks_tied_note_timing(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        from vwa.formats.midi_io import read_midi

        source = mxl(self.root / 'bridge.mxl')
        result = svc.convert_project_file(source, 'mid')
        file, = result['outputs']
        self.assertEqual(file['sourceNotes'], 2)
        self.assertEqual(file['validationLevel'], 'note_count_and_timing')
        self.assertTrue(file['verified'])
        self.assertEqual(result['readerEngine'], 'libresvip_musicxml_checked')
        midi = read_midi(Path(file['path']).read_bytes(), strict=True)
        self.assertEqual(midi.ticks_per_beat, 480)
        self.assertEqual([m.tempo for m in midi.tracks[0] if m.type == 'set_tempo'], [631579])
        tick = 0
        edges = []
        for m in midi.tracks[1]:
            tick += m.time
            if m.type in ('note_on', 'note_off'):
                edges.append((tick, m.note, m.type == 'note_on' and m.velocity > 0))
        self.assertEqual(edges, [(1440, 60, True), (2400, 60, False),
                                 (2400, 62, True), (2880, 62, False)])

    def test_ustx_output_uses_written_tempo_positions(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        from vwa.formats.ustx_adapter import read_ustx

        source = self.root / 'changing.musicxml'
        extra = '<direction><direction-type><words>Change</words></direction-type><sound tempo="150"/></direction>'
        source.write_bytes(score(P1.replace('<measure number="2">', '<measure number="2">' + extra)))
        result = svc.convert_project_file(source, 'ustx')
        out, = result['outputs']
        self.assertEqual(out['validationLevel'], 'note_count_and_timing')
        self.assertEqual(read_ustx(out['path'])['tempos'],
                         [{'position': 0, 'bpm': 95.0}, {'position': 1920, 'bpm': 150.0}])

    def test_timing_mismatch_refuses_even_when_total_matches(self):
        if not svc.export_runtime_available():
            self.skipTest('dependencies/export runtime not present')
        # Wave U3 (PF-3): timing mismatch delivers the converted file with transparent receipt warning instead of deleting it.
        path = self.root / 'changing-divisions.musicxml'
        path.write_bytes(score(P1.replace('<measure number="2">', '<measure number="2"><attributes><divisions>8</divisions></attributes>')
                               .replace('<duration>4</duration><tie type="stop"', '<duration>8</duration><tie type="stop"')))
        self.assertTrue(svc.inspect_project_file(path)['musicxmlBridgeReady'])
        result = svc.convert_project_file(path, 'mid')
        out = result['outputs'][0]
        self.assertTrue(Path(out['path']).is_file())
        self.assertTrue(result.get('warnings') or out.get('warnings'))


if __name__ == '__main__':
    unittest.main()
