"""Harmony planning, native persistence and song command contracts."""
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from tests.factories import structural_note_fixture
from vwa.formats import project_io
from vwa.tuning.harmony_generator import MODES, plan_harmony, preview_harmony
from vwa.tuning.harmony_native import HOSTS, write_harmony


class HarmonyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = structural_note_fixture(self.root/'lead.svp', 'svp',
                                            [(0, 480, 60), (480, 480, 67), (960, 40, 64), (1440, 480, 67)])
        self.score = project_io.read_source(self.path).score

    def test_auto_harmony_skips_short_notes(self):
        from vwa.tuning.harmony_native import apply_auto_harmony

        path = structural_note_fixture(self.root/'short.svp', 'svp', [(0, 40, 60)])
        original = path.read_bytes()
        report = apply_auto_harmony(path, 'dual_3rd')
        self.assertEqual(report['harmony_warning'], 'no_eligible_notes')
        self.assertEqual(report['harmony_track_count'], 0)
        self.assertEqual(path.read_bytes(), original)

    def test_modes_scope_and_timing(self):
        for mode, pitch in zip(MODES, (64, 57, 69, 52, 72, 48, 60)):
            rows, stats = plan_harmony(self.score, key='C major', mode=mode)
            self.assertEqual(rows[0].pitch, pitch)
            self.assertEqual(stats['skipped_ornaments'], 1)
            self.assertEqual(stats['note_count'], 3)
        rows, stats = plan_harmony(self.score, key='C major')
        self.assertLess(abs(rows[1].pitch-rows[0].pitch), 6)
        self.assertEqual(rows[-1].pitch, 71)
        clock = self.score.geometry[1].clock
        self.assertAlmostEqual(clock.to_seconds(rows[0].start), .012)
        self.assertAlmostEqual(clock.to_seconds(rows[0].end), .48)
        rows, stats = plan_harmony(self.score, key='F# minor', min_pitch=50, max_pitch=56,
                                   min_note_ms=0, onset_shift_ms=100, release_trim_ms=100)
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertTrue(50 <= row.pitch <= 56)
            self.assertGreaterEqual(clock.to_seconds(row.end)-clock.to_seconds(row.start), .019999)
        self.assertTrue(all(a.end <= b.start for a, b in zip(rows, rows[1:])))
        self.assertTrue(preview_harmony(self.score)['estimated_key'])
        phrases = [[n.id for n in self.score.tracks[0].notes[:3]], [self.score.tracks[0].notes[-1].id]]
        stats = preview_harmony(self.score, scope='phrases', phrases=phrases, phrase_indices=[1])
        self.assertEqual((stats['note_count'], stats['affected_phrase_count']), (1, 1))

    def test_absolute_pitch_and_lead_level(self):
        data = json.loads(self.path.read_bytes())
        group = data['tracks'][0]['mainGroup']
        data['version'] = 182
        group['pitchControls'] = [dict(type='curve', pos=0, pitch=60, points=[0, .5, 705600000, -.5])]
        group['parameters']['loudness'] = dict(mode='linear', points=[0, -3, 705600000, -3])
        group['notes'][0]['attributes']['dF0Vbr'] = .4
        self.path.write_text(json.dumps(data), encoding='utf8')
        snap = project_io.read_source(self.path)
        out = self.root/'absolute.svp'
        write_harmony(snap, out, key='C major', pitch_damp=.5, soften_backing=False)
        copy = project_io.read_source(out).data['tracks'][1]['mainGroup']
        self.assertNotIn('pitchControls', copy)
        self.assertEqual(copy['notes'][0]['attributes']['dF0Vbr'], .2)
        self.assertEqual(copy['parameters']['pitchDelta']['points'][1], 25.)
        self.assertNotIn('tension', copy['parameters'])
        self.assertNotIn('breathiness', copy['parameters'])
        self.assertEqual(copy['parameters']['loudness']['points'][3], -7.)

    def test_auto_key_and_scoped_export(self):
        from tests.factories import pinyin_svp_dict
        path = structural_note_fixture(self.root/'scale.svp', 'svp',
                                       [(i*240, 240, p) for i, p in enumerate((60, 62, 64, 65, 67, 69, 71, 72))])
        self.assertEqual(preview_harmony(project_io.read_source(path).score)['estimated_key'], 'C major')
        self.path.write_text(json.dumps(pinyin_svp_dict()), encoding='utf8')
        snap = project_io.read_source(self.path)
        path = self.root/'chorus.svp'
        summary = write_harmony(snap, path, scope='phrases', phrase_indices=[1])
        self.assertEqual(summary['affected_phrase_count'], 1)
        chorus = project_io.read_source(path).score.tracks[1].notes
        self.assertGreater(chorus[0].start_sec, snap.score.tracks[0].notes[0].end_sec)
        self.assertLess(chorus[-1].end_sec, snap.score.tracks[0].notes[-1].start_sec)

    def test_native_round_trip(self):
        for fmt in (*HOSTS, 'vsqx3'):
            with self.subTest(fmt=fmt):
                suffix = 'vsqx' if fmt == 'vsqx3' else fmt
                kind = {'vsqx': 'vsqx4', 'vprx': 'vpr'}.get(fmt, fmt)
                path = structural_note_fixture(self.root/f'{fmt}.{suffix}', kind)
                if fmt == 'vprx':
                    with ZipFile(path) as archive:
                        data = json.loads(archive.read('Project/sequence.json'))
                    data['version']['major'] = 7
                    with ZipFile(path, 'w') as archive:
                        archive.writestr('Project/sequence.json', json.dumps(data))
                if fmt == 'svp':
                    data = json.loads(path.read_bytes())
                    data['tracks'][0]['mainGroup']['parameters']['pitchDelta'] = dict(
                        mode='linear', points=[0, 100, 705600000, -100])
                    path.write_text(json.dumps(data), encoding='utf8')
                before = path.read_bytes()
                snap = project_io.read_source(path)
                output = self.root/f'{fmt}-out.{suffix}'
                write_harmony(snap, output, key='C major')
                self.assertEqual(before, path.read_bytes())
                after = project_io.read_source(output)
                self.assertEqual(after.score.tracks[0], snap.score.tracks[0])
                self.assertEqual(after.score.tracks[1].name, 'Harmony - upper_3rd')
                self.assertEqual(after.score.tracks[1].notes[0].pitch, 76)
                native = after.score.geometry[1].native
                if suffix == 'vsqx':
                    self.assertIn(before.split(b'<vsTrack>')[1].split(b'</vsTrack>')[0], output.read_bytes())
                    part = after.score.geometry[1].sequence['tracks'][1]['parts'][0]
                else:
                    self.assertEqual(native.tracks[0], snap.score.geometry[1].native.tracks[0])
                    part = next(p.raw for (idx, _), p in native.parts.items() if idx == 1)
                if fmt == 'svp':
                    params = part['parameters']
                    self.assertEqual(params['pitchDelta']['points'][1], 65)
                    self.assertLess(params['tension']['points'][1], 0)
                    self.assertGreater(params['breathiness']['points'][1], 0)
                    values = params['loudness']['points'][1::2]
                    self.assertEqual(max(values), -4)
                elif fmt == 'acep':
                    values = part['parameters']['energy'][0]['values']
                elif fmt == 'ustx':
                    self.assertEqual(after.data['voice_parts'][0], snap.data['voice_parts'][0])
                    values = next(c['ys'] for c in part['curves'] if c['abbr'] == 'dyn')
                else:
                    lanes = {c['name']: c['events'] for c in part['controllers']}
                    self.assertEqual(lanes['pitchBendSens'][0]['value'], 2)
                    values = [e['value'] for e in lanes['dynamics']]
                self.assertGreater(len(set(values)), 1)

    def test_song_command(self):
        from vwa.mcp import server
        from vwa.state.project_state import update_project
        job = self.root/'jobs'/'song_py'
        job.mkdir(parents=True)
        update_project(job, {'title': 'Harmony'})
        (job/'lead.svp').write_bytes(self.path.read_bytes())
        scope = server.Scope(exchange_root=self.root, jobs_dir=job.parent)

        def call(action='generate_harmony_track', **args):
            return server.invoke(scope, dict(name='song_ops', arguments=dict(project=job.name, action=action, args=args)))

        args = dict(source='lead.svp', if_revision=0, command_id='backing')
        self.assertFalse(call(source='lead.svp', dry_run=True)['isError'])
        result = call(**args)
        self.assertFalse(result['isError'], result)
        path = Path(result['structuredContent']['file'])
        self.assertTrue(path.is_file())
        self.assertTrue(call(**args)['structuredContent']['idempotent_replay'])
        self.assertTrue(call(if_revision=0, source='lead.svp')['isError'])
        self.assertEqual(call('undo_last')['structuredContent']['song_revision'], 2)
        self.assertFalse(path.exists())


if __name__ == '__main__':
    unittest.main()
