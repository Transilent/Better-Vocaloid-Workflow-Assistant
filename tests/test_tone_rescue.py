"""Native tone contours, readback and song mutation contracts."""
import json
from pathlib import Path
import re
import tempfile
import unittest
from zipfile import ZipFile

from tests.factories import structural_note_fixture
from vwa.analysis.tone_alignment import RESCUE_INTENSITIES, plan_tone_rescue_points
from vwa.formats import project_io
from vwa.state.project_state import update_project
from vwa.state.song_whitebox_ops import audit_tone_alignment
from vwa.tuning.harmony_native import HOSTS
from vwa.tuning.tone_rescue import write_tone_rescue


def fixture(root, fmt, tone=3):
    kind = {'vsqx': 'vsqx4', 'vprx': 'vpr'}.get(fmt, fmt)
    pitches = [65, 60, 62] if tone == 2 else [60, 65, 65]
    path = structural_note_fixture(root / f'lead.{fmt}', kind, [(i*480, 480, p) for i, p in enumerate(pitches)])
    lyrics = iter(['chun1', f'shui{tone}', 'shan1'])
    if kind == 'vpr':
        with ZipFile(path) as archive:
            data = json.loads(archive.read('Project/sequence.json'))
        if fmt == 'vprx':
            data['version']['major'] = 7
        for note in data['tracks'][0]['parts'][0]['notes']:
            note['lyric'] = next(lyrics)
        with ZipFile(path, 'w') as archive:
            archive.writestr('Project/sequence.json', json.dumps(data))
            archive.writestr('Project/Additional/opaque.bin', b'keep')
    else:
        text = re.sub(r'(<y>|lyrics?"?: "?)(a)', lambda m: m[1] + next(lyrics), path.read_text(encoding='utf8'))
        path.write_text(text, encoding='utf8')
    return path


class ToneRescueTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.job = Path(scratch.name) / 'jobs' / 'song'
        self.job.mkdir(parents=True)
        update_project(self.job, {'title': 'Tone', 'language': 'zh'})

    def test_shapes(self):
        self.assertEqual(plan_tone_rescue_points(.5, 1), [(0., 0.), (.5, 0.)])
        with self.assertRaises(ValueError):
            plan_tone_rescue_points(.5, 3, intensity='invalid')
        for lang, tone, peak in [('zh', 2, 130), ('zh', 3, 120), ('zh', 4, 80), ('yue', 2, 130), ('yue', 5, 130)]:
            for intensity, scale in zip(RESCUE_INTENSITIES, (.65, 1., 1.35)):
                for duration in (.075, .5, 2.):
                    points = plan_tone_rescue_points(duration, tone, lang, intensity=intensity)
                    xs, ys = zip(*points)
                    self.assertEqual((xs[0], xs[-1]), (0., duration))
                    self.assertEqual(sorted(set(xs)), list(xs))
                    self.assertAlmostEqual(max(map(abs, ys)), min(80, peak*scale) if duration < .1 else peak*scale)

    def test_native_round_trip(self):
        for fmt in HOSTS:
            for tone in (2, 3, 4, 5):
                with self.subTest(fmt=fmt, tone=tone):
                    path = fixture(self.job, fmt, tone)
                    original = path.read_bytes()
                    snap = project_io.read_source(path)
                    output = self.job / f'out-{tone}.{fmt}'
                    language = 'yue' if tone == 5 else 'zh'
                    report = write_tone_rescue(snap, output, language=language)
                    self.assertEqual(report['operations_count'], 1, report)
                    self.assertEqual(report['after_issue_count'], 0)
                    self.assertEqual(report['after_rescued_count'], 1)
                    self.assertEqual(path.read_bytes(), original)
                    self.assertEqual(project_io.read_source(output).score.tracks[0].notes, snap.score.tracks[0].notes)
                    result = audit_tone_alignment(self.job, source=output, language=language, include_rescued=True)
                    self.assertTrue(result['issues'][0]['rescued_by_pitch'])
                    if fmt in ('vpr', 'vprx'):
                        with ZipFile(output) as archive:
                            self.assertEqual(archive.read('Project/Additional/opaque.bin'), b'keep')

    def test_selection_and_existing_curves(self):
        from vwa.tuning.tone_rescue import rescue_tone_pitch_in_snapshot

        src = fixture(self.job, 'svp')
        data = json.loads(src.read_bytes())
        group = data['tracks'][0]['mainGroup']
        quarter = group['notes'][0]['duration']
        group['parameters']['pitchDelta'] = dict(mode='linear', points=[0, 12, 3*quarter, -18])
        src.write_text(json.dumps(data), encoding='utf8')
        snap = project_io.read_source(src)
        output = self.job / 'candidate.svp'
        self.assertEqual(write_tone_rescue(snap, output, note_ids=[])['operations_count'], 0)
        self.assertFalse(output.exists())
        receipt = rescue_tone_pitch_in_snapshot(snap)
        self.assertEqual(receipt['after_rescued_count'], 1)
        self.assertEqual(snap.data, data)
        write_tone_rescue(snap, output, note_ids=receipt['rescued_notes'])
        lane = project_io.read_source(output).data['tracks'][0]['mainGroup']['parameters']['pitchDelta']
        self.assertEqual(lane['points'][:2], [0, 12])
        self.assertEqual(lane['points'][-2:], [3*quarter, -18])
        with self.assertRaises(FileExistsError):
            write_tone_rescue(snap, output)
        self.assertFalse(list(self.job.glob('.vwa-*')))

    def test_pitch_layer_export(self):
        from vwa.tuning import tuning_workflow as workflow
        from vwa.tuning.tuning_timeline import ProjectNotes

        for fmt in HOSTS:
            with self.subTest(fmt=fmt):
                src = fixture(self.job, fmt)
                project = ProjectNotes.load(src, allow_curve_edits=True)
                note = list(project.notes.values())[1]
                points = plan_tone_rescue_points(note['end'] - note['start'], 3)
                samples = [[note['start'] + x, y] for x, y in points]
                strokes = project.pitch_layer.gesture([], {}, note['id'], 'draw', samples)
                dest = self.job / f'export.{fmt}'
                workflow.export_current_project(src, project.sha256, {'pitch_strokes': strokes,
                                                'allow_curve_edits': True}, dest, {})
                self.assertEqual(audit_tone_alignment(self.job, source=dest)['rescued_count'], 1)

    def test_render_tone_tip(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import numpy as np
        from vwa.analysis import vocal_render_diff as critic

        for lyrics in (('chun1', 'shui3'), ('spring', 'water')):
            pitches = iter([np.full(100, 60.), np.full(100, 60.45)])
            with patch.object(critic, '_load_mono_audio', return_value=(np.full(16000, .1), 16000)):
                report = critic.analyze_vocal_render_diff(
                    'reference', 'rendered', phrases=[dict(start=0., end=1.)],
                    notes=[dict(id='a', start=0., end=.5, pitch=60, lyric=lyrics[0]),
                           dict(id='b', start=.5, end=1., pitch=65, lyric=lyrics[1])],
                    host_capabilities=SimpleNamespace(format='vsqx'), transpose_semitones=0,
                    pitch_extractor=lambda _: (.01, next(pitches), np.ones(100, bool)))
            advice = next(s['action_zh'] for s in report['phrases'][0]['suggestions'] if s['category'] == 'pitch')
            self.assertIn('PIT', advice)
            self.assertEqual('曲线救字' in advice, lyrics[1] == 'shui3')

    def test_song_command(self):
        from vwa.mcp import server
        path = fixture(self.job, 'svp')
        scope = server.Scope(exchange_root=self.job.parent.parent, jobs_dir=self.job.parent)

        def call(action='rescue_tone_pitch', **args):
            return server.invoke(scope, dict(name='song_ops', arguments=dict(project=self.job.name, action=action,
                                                                              args=args)))

        preview = call(source=path.name, dry_run=True)
        self.assertFalse(preview['isError'], preview)
        ids = preview['structuredContent']['planned_notes']
        self.assertEqual(len(ids), 1)
        args = dict(source=path.name, note_ids=ids, if_revision=0, command_id='rescue')
        result = call(**args)
        self.assertFalse(result['isError'], result)
        output = Path(result['structuredContent']['file'])
        self.assertTrue(output.exists())
        self.assertTrue(call(**args)['structuredContent']['idempotent_replay'])
        self.assertTrue(call(source=path.name, if_revision=0)['isError'])
        self.assertEqual(call('undo_last')['structuredContent']['song_revision'], 2)
        self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
