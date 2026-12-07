"""Collision parity, native parameter ownership, and synchronous curve previews."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]

import test_wave4_3_piano_roll_ux as wave43
from vwa.tuning.curve_follow import Interval, follow_native_group, follow_points
from vwa.tuning.tuning_score_edits import plan_merge_notes
from vwa.tuning.tuning_timeline import ProjectNotes
from vwa.tuning import tuning_workflow as workflow

Q = 705_600_000


class NativeFollowTests(unittest.TestCase):
    def test_move_resize_delete_and_neighbor_ownership(self):
        points = [(0, 0), (10, 1), (15, 2), (20, 9), (25, 8), (40, 7)]
        moved = dict(follow_points(points, [Interval(10, 20, 30, 40)]))
        self.assertEqual(moved[35], 2)
        self.assertEqual(moved[10], 0)
        self.assertEqual(moved[19], 0)
        self.assertEqual(moved[20], 9)
        self.assertEqual(moved[40], 7)
        extended = dict(follow_points(points, [Interval(10, 20, 10, 30)]))
        self.assertEqual(extended[15], 2)
        self.assertEqual(extended[20], 0)
        self.assertNotIn(25, extended)
        trimmed = dict(follow_points(points, [Interval(10, 20, 13, 20)]))
        self.assertEqual(trimmed[15], 2)
        self.assertEqual(trimmed[10], 0)
        deleted = dict(follow_points(points, [Interval(10, 20, 10, 20, deleted=True)]))
        self.assertEqual(deleted[10], 0)
        self.assertEqual(deleted[20], 9)

    def test_native_formats_relative_and_absolute_channels(self):
        cases = {
            'svp': {'parameters': {key: {'mode': 'linear', 'points': [10, 1, 15, 2, 20, 9]}
                                   for key in ('pitchDelta', 'loudness', 'tension', 'breathiness')},
                    'pitchControls': [{'type': 'point', 'pos': 15, 'pitch': 60}]},
            'ustx': {'curves': [{'abbr': k, 'xs': [10, 15, 20], 'ys': [1, 2, 9]}
                                for k in ('pitd', 'dyn', 'tenc', 'brec')]},
            'vpr': {'controllers': [{'name': k, 'events': [{'pos': 10, 'value': 1},
                                                         {'pos': 15, 'value': 2}, {'pos': 20, 'value': 9}]}
                                    for k in ('pitchBend', 'dynamics', 'breathiness')]},
            'acep': {'parameters': {key: [{'type': 'data', 'offset': 10, 'values': [1, 2, 3, 4, 5, 6]}]
                                    for key in ('pitchDelta', 'energy', 'tension', 'breathiness')}},
            'ufdata': {'pitch': {'isAbsolute': True, 'ticks': [10, 15, 20], 'values': [60, 61, 64]}},
        }
        cases['vprx'] = deepcopy(cases['vpr'])
        for format, group in cases.items():
            with self.subTest(format=format):
                original = deepcopy(group)
                follow_native_group(group, format, [Interval(10, 20, 30, 40, 2)])
                if format == 'svp':
                    for curve in group['parameters'].values():
                        self.assertEqual(dict(zip(curve['points'][::2], curve['points'][1::2]))[35], 2)
                    self.assertIn({'type': 'point', 'pos': 35, 'pitch': 62}, group['pitchControls'])
                elif format == 'ustx':
                    for curve in group['curves']:
                        self.assertEqual(dict(zip(curve['xs'], curve['ys']))[35], 2)
                elif format in ('vpr', 'vprx'):
                    for curve in group['controllers']:
                        self.assertEqual({p['pos']: p['value'] for p in curve['events']}[35], 2)
                elif format == 'acep':
                    for segments in group['parameters'].values():
                        points = {s['offset'] + i: y for s in segments for i, y in enumerate(s['values'])}
                        self.assertEqual(points[35], 6)
                else:
                    self.assertEqual(dict(zip(group['pitch']['ticks'], group['pitch']['values']))[35], 63)
                self.assertNotEqual(group, original)


class EditingIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vwa-editing-', ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'song.svp'
        self.raw = wave43._sample_svp_dict()
        # Non-grid boundaries and a free gap before each note.
        for i, note in enumerate(self.raw['tracks'][0]['mainGroup']['notes']):
            note['onset'] = (i * 2 + 1) * Q // 2
            note['duration'] = Q * 3 // 5
        self.raw['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points'] = [
            0, 0, Q // 2, 12, Q * 3 // 4, 24, Q * 11 // 10, 0,
            Q * 3 // 2, 9, Q * 2, -9, Q * 21 // 10, 0]
        self.source.write_text(json.dumps(self.raw), encoding='utf-8')
        self.project = ProjectNotes.load(self.source, allow_curve_edits=True)
        self.ids = [n['id'] for n in sorted(self.project.notes.values(), key=lambda n: n['start'])]

    def gesture(self, ids, action, seconds, pitch=60, push=False):
        p = self.project
        changes = p.score_editor.gesture_selection(p.note_patches, ids, ids[0], action,
                                                   seconds, pitch, True, push, edits=p.note_edits)
        edits = p.score_editor.update_many(p.note_edits, changes)
        committed = p.with_note_edits(edits)
        for identity, change in changes.items():
            ghost = p.score_editor.geometry(identity, p.note_patches.get(identity, {}), change)
            self.assertEqual(ghost, {k: committed.notes[identity][k] for k in ('start', 'end', 'pitch')})
        return committed

    def test_both_edges_and_multi_move_clamp_without_pitch_block(self):
        first, second, third, _ = self.ids
        p = self.gesture([first], 'resize', 1.1)
        self.assertEqual(p.notes[first]['end'], p.notes[second]['start'])
        p = self.gesture([second], 'resize_left', .1, 62)
        self.assertEqual(p.notes[second]['start'], p.notes[first]['end'])
        p = self.gesture([first, second], 'move', 5, 63)
        self.assertEqual(p.notes[second]['end'], p.notes[third]['start'])
        self.assertEqual(p.notes[first]['pitch'], 63)
        self.assertEqual(p.notes[second]['pitch'], 65)
        p = self.gesture([first], 'move', -3, 61)
        self.assertEqual(p.notes[first]['start'], 0)
        self.assertEqual(p.notes[first]['pitch'], 61)

    def test_alt_push_is_atomic_and_preserves_neighbor_minimum(self):
        first, second, _, _ = self.ids
        p = self.gesture([first], 'resize', 10, push=True)
        self.assertEqual(p.notes[first]['end'], p.notes[second]['start'])
        self.assertGreaterEqual(p.notes[second]['end'] - p.notes[second]['start'], .025 - 1e-9)
        p = self.gesture([second], 'resize_left', 0, 62, True)
        self.assertEqual(p.notes[first]['end'], p.notes[second]['start'])
        self.assertGreaterEqual(p.notes[first]['end'] - p.notes[first]['start'], .025 - 1e-9)

    def test_materialize_apply_export_and_split_sequential_edits(self):
        first = self.ids[0]
        editor = self.project.score_editor
        edits = editor.update([], first, {'split': {'onset': Q * 4 // 5}})
        split = self.project.with_note_edits(edits)
        child = next(i for i in split.notes if i not in self.project.notes)
        self.project = split
        resized = self.gesture([first], 'resize', .35)
        self.project = resized
        moved = self.gesture([child], 'move', .43, 63)
        self.assertEqual(moved.notes[child]['pitch'], 63)
        edits = editor.update(moved.note_edits, child, {'split': {'onset': Q * 97 // 100}})
        split_again = moved.with_note_edits(edits)
        self.assertEqual(len(split_again.notes), 6)
        output, _ = editor.materialize(self.raw, list(split_again.note_edits))
        snapshot = workflow.read_source(self.source)
        options = {'note_edits': list(split_again.note_edits), 'allow_curve_edits': True,
                   'expression_mode': 'preserve', 'track_indices': [0]}
        applied, _ = workflow.apply_snapshot(snapshot, options, cancel=lambda: None, progress=lambda _: None)
        self.assertEqual(applied, output)
        destination = self.root / 'edited.svp'
        workflow.export_current_project(self.source, snapshot.sha256, options, destination, {})
        self.assertEqual(workflow.read_source(destination).data, output)
        restored, _ = editor.materialize(self.raw, [])
        self.assertEqual(restored, self.raw)

    def test_merge_retains_both_curve_slices(self):
        edits = plan_merge_notes(self.project.score_editor, *self.ids[:2])
        output, _ = self.project.score_editor.materialize(self.raw, edits)
        before = self.raw['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points']
        values = output['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points']
        after = dict(zip(values[::2], values[1::2]))
        for x, y in zip(before[::2], before[1::2]):
            self.assertEqual(after[x], y)


class QuickCurveFollowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_ghost_commit_undo_redo_and_gap_insert(self):
        with tempfile.TemporaryDirectory(prefix='vwa-quick-follow-', ignore_cleanup_errors=True) as temp:
            parent, lane, tuning = wave43.TuningPianoRollEditingTests._make_tuning(self, Path(temp))
            self.parent = parent
            self.addCleanup(tuning.close)
            self.addCleanup(lane.close)
            tuning.project = ProjectNotes.load(Path(temp) / 'song.svp', allow_curve_edits=True)
            tuning._update_notes(schedule_curves=False)
            first, second, *_ = sorted(tuning.project.notes.values(), key=lambda n: n['start'])
            tuning.selectNotes([first['id']])
            tuning._studio_plot = {'original': [{'noteId': first['id'], 'points': [[.1, 20], [.3, 30]]}], 'style': []}
            tuning._studio_expression = {'tension': [[[.1, .2], [.3, .4], [.6, .8]]]}
            before = deepcopy(tuning._studio_plot)
            with patch.object(tuning, 'deferInteractiveWork', wraps=tuning.deferInteractiveWork) as defer:
                ghost = tuning.previewNoteGeometry(first['id'], 'resize', .7, 60, True, True)
                self.assertEqual(len(ghost['notes']), 2)
                self.assertEqual(ghost['notes'][0]['end'], .7)
                revision = tuning._gpu_curve_revision
                self.assertTrue(tuning.editNoteGeometry(first['id'], 'resize', .7, 60, True, True))
                self.assertEqual(defer.call_count, 1)
                self.assertGreater(tuning._gpu_curve_revision, revision)
                self.assertEqual(tuning._curve_interaction_end, 0)
            self.assertEqual(tuning.project.notes[first['id']]['end'], .7)
            tuning.undoRegions()
            self.assertEqual(tuning.project.notes[first['id']]['end'], .5)
            tuning.redoRegions()
            self.assertEqual(tuning.project.notes[first['id']]['end'], .7)
            self.assertTrue(tuning.editNoteGeometry(first['id'], 'resize', .2, 60, True))
            self.assertTrue(tuning.insertNoteAt(.3, 1, 61), tuning.message)
            inserted = tuning.project.notes[tuning._selected_notes[0]]
            self.assertEqual(inserted['end'], tuning.project.notes[second['id']]['start'])
            self.assertTrue(before['original'])


if __name__ == '__main__':
    unittest.main()
