"""The score renderer, pointer picking and snapping share a Qt-free projection."""
from __future__ import annotations

import ast
from copy import deepcopy
from pathlib import Path
from statistics import median
from time import perf_counter
import unittest

from vwa.tuning.timeline_scene import (
    SCENE_KEYS, TimelineScene, build_score_scene, hit_test, notes_in_marquee, snap_time,
)
from vwa.tuning.tuning_timeline import ProjectNotes


def project_notes(rows):
    tracks = [{'track_id': name, 'track_index': index, 'name': name, 'vocal': True,
               'note_count_parsed': sum(n[1] == name for n in rows), 'eligible_for_style': True}
              for index, name in enumerate(dict.fromkeys(n[1] for n in rows))]
    track_indices = {t['track_id']: t['track_index'] for t in tracks}
    notes = [{'note_id': identity, 'track_id': track, 'track_index': track_indices[track], 'note_index': index,
              'start_seconds': start, 'end_seconds': end, 'pitch': pitch, 'lyric': identity}
             for index, (identity, track, start, end, pitch) in enumerate(rows)]
    return ProjectNotes({'sha256': 'test'}, {'source_sha256': 'test', 'tracks': tracks, 'notes': notes})


def viewport(**changes):
    return dict(activeTrack='lead', visibleStart=0., visibleSpan=10., plotLeft=60., plotRight=1060.,
                plotTop=44., plotBottom=244., pitchRowHeight=20., pitchOffset=63., scale=1.,
                rulerHeight=25., regionRowHeight=19., regionRowCount=1, regionBandHeight=17.,
                font='test', accent='#123456', **changes)


class TimelineSceneTests(unittest.TestCase):
    def setUp(self):
        self.project = project_notes([('a', 'lead', 1., 2., 60), ('b', 'lead', 3., 4., 62),
                                      ('c', 'back', .5, 2.5, 67)])
        self.view = viewport()
        self.engine = TimelineScene(self.project)
        self.regions = [{'id': 'region', 'trackId': 'lead', 'start': .5, 'end': 2.5, 'color': '#abcdef'}]

    def test_schema_coordinates_selection_and_review(self):
        state = {'selectedNoteIds': ['a'], 'hoveredNoteId': 'b', 'noteTool': True,
                 'selectionStart': 0, 'selectionEnd': 4, 'pressTime': 2, 'dragTime': 3,
                 'reviewMarkers': {'notes': {'a': {'id': 'review', 'severity': 'high'}},
                                   'gaps': [{'id': 'gap', 'trackId': 'lead', 'start': 5, 'end': 6,
                                             'pitch': 61, 'lyric': 'gap'}]},
                 'reviewActiveId': 'review', 'pitchLabel': 'pitch', 'regionLabel': 'style'}
        scene = build_score_scene(self.project, self.view, state, regions=self.regions)
        self.assertTrue(set(SCENE_KEYS) <= scene.keys())
        self.assertEqual(scene['geometry'], [60, 1060, 44, 244, 20, 63, 25, 1])
        self.assertEqual(scene['notes'][0], [160, 126, 100, 16, '#abcdef', None, 'a', False, True, False, True])
        self.assertEqual(scene['notes'][1][:4], [360, 86, 100, 16])
        self.assertTrue(scene['notes'][1][9])
        self.assertEqual(scene['selections'], [[260, 360, True]])
        self.assertEqual(scene['reviewFlags'], [[160, 126, 100, 16, True, True]])
        self.assertEqual(scene['reviewGaps'][0][:4], [560, 106, 100, 16])
        self.assertEqual(scene['pitchLabel'], 'pitch')
        self.assertEqual(scene['regions'], [1, 19, 'style', ''])

    def test_zoom_scroll_clipping_and_coordinate_boundary(self):
        view = {**self.view, 'visibleStart': 1.5, 'visibleSpan': 2, 'pitchOffset': 63.5}
        scene = self.engine.build_score_scene(view)
        a = scene['notes'][0]
        self.assertEqual(a[:4], [60, 116, 250, 16])
        self.assertEqual(a[6], '')  # Cropped notes do not paint partial lyrics.
        self.assertEqual(self.engine.hit_test(60, 116, view)['kind'], 'note_body')
        self.assertEqual(self.engine.hit_test(309, 120, view)['kind'], 'note_right')
        self.assertEqual(self.engine.hit_test(310, 120, view)['kind'], 'empty')

    def test_body_left_right_region_and_empty_hits(self):
        for x, kind, edge in ((161, 'note_left', 'resize_left'), (210, 'note_body', ''),
                              (259, 'note_right', 'resize')):
            hit = hit_test(self.project, x, 130, self.view)
            self.assertEqual((hit['kind'], hit['noteId'], hit['edge']), (kind, 'a', edge))
            self.assertEqual([hit[k] for k in ('x', 'y', 'width', 'height')], [160, 126, 100, 16])
        self.assertEqual(self.engine.hit_test(160, 142, self.view)['kind'], 'empty')
        hit = self.engine.hit_test(160, 30, self.view, regions=self.regions)
        self.assertEqual((hit['kind'], hit['regionId']), ('region', 'region'))
        self.assertEqual(self.engine.hit_test(10, 30, self.view, regions=self.regions)['kind'], 'empty')
        self.project.notes['a']['timingReason'] = 'protected'
        self.assertEqual(self.engine.hit_test(161, 130, self.view)['kind'], 'note_body')

    def test_narrow_notes_and_overlapping_subrows(self):
        project = project_notes([('short', 'lead', 1, 1.01, 60), ('long', 'lead', 1.5, 3, 60),
                                 ('overlap', 'lead', 2, 3.5, 60)])
        engine = TimelineScene(project)
        boxes = engine.layout_notes(self.view)
        self.assertEqual(boxes[0]['width'], 2)
        self.assertEqual(engine.hit_test(161, 130, self.view)['kind'], 'note_body')
        self.assertEqual([b['height'] for b in boxes[1:]], [7, 7])
        self.assertEqual(engine.hit_test(270, 128, self.view)['noteId'], 'long')
        self.assertEqual(engine.hit_test(270, 137, self.view)['noteId'], 'overlap')
        self.assertEqual(engine.hit_test(270, 133, self.view)['kind'], 'empty')

    def test_drag_and_both_resize_previews_share_picking_geometry(self):
        for preview in ({'id': 'a', 'start': 2, 'end': 3, 'pitch': 61},
                        {'id': 'a', 'start': 1, 'end': 2.5, 'pitch': 60},
                        {'id': 'a', 'start': 1.5, 'end': 2, 'pitch': 60}):
            with self.subTest(preview=preview):
                scene = self.engine.build_score_scene(self.view, {'previewNotes': [preview]})
                box = next(b for b in self.engine.layout_notes(self.view, [preview]) if b['note']['id'] == 'a')
                self.assertIn([box[k] for k in ('x', 'y', 'width', 'height')], [n[:4] for n in scene['notes']])
                self.assertEqual(self.engine.hit_test(box['x'] + box['width'] / 2, box['y'] + 2,
                                                     self.view, preview=[preview])['noteId'], 'a')
                self.assertEqual(box['x'], 60 + preview['start'] * 100)
                self.assertEqual(box['width'], (preview['end'] - preview['start']) * 100)
        self.assertEqual(self.project.notes['a']['start'], 1)
        # A selected note outside the viewport can be dragged back into it.
        preview = {'id': 'a', 'start': 6, 'end': 7, 'pitch': 60}
        view = {**self.view, 'visibleStart': 5, 'visibleSpan': 3}
        self.assertEqual(len(self.engine.layout_notes(view, [preview])), 1)

    def test_marquee_reversed_coordinates_and_subrow_edges(self):
        self.assertEqual(notes_in_marquee(self.project, 150, 120, 270, 150, self.view), ['a'])
        self.assertEqual(self.engine.notes_in_marquee(500, 150, 150, 80, self.view), ['a', 'b'])
        self.assertEqual(self.engine.notes_in_marquee(260, 126, 300, 142, self.view), [])
        self.assertEqual(self.engine.notes_in_marquee(160, 126, 160, 142, self.view), [])

    def test_snap_edges_ties_grid_ignore_disable_and_viewport(self):
        self.assertEqual(snap_time(self.project, 1.07, self.view, track_ids=['lead']), 1)
        self.assertEqual(self.engine.snap_time(1.1, self.view, track_ids=['lead']), 1.1)
        grid = lambda s: math_round(s * 2) / 2
        self.assertEqual(self.engine.snap_time(1.27, self.view, track_ids=['lead'], grid=grid), 1.5)
        self.assertEqual(self.engine.snap_time(1.07, self.view, track_ids=['lead'], enabled=False), 1.07)
        self.assertEqual(self.engine.snap_time(1.07, self.view, track_ids=['lead'], ignore=self.project.notes['a']), 1.07)
        self.assertEqual(self.engine.snap_time(1.07, self.view, track_ids=['lead'], ignore=self.project.notes['a'], grid=grid), 1)
        self.assertEqual(self.engine.snap_time(.54, self.view, track_ids=['back']), .5)
        self.project.tracks['back']['editable'] = False
        self.assertEqual(self.engine.snap_time(.54, self.view, track_ids=['back']), .54)
        view = {**self.view, 'visibleSpan': 100}
        self.assertEqual(self.engine.snap_time(1.5, view, track_ids=['lead']), 1)

    def test_lanes_regions_beats_and_pitch_fallback(self):
        view = {**self.view, 'multi': True, 'laneTrackIds': ['lead', 'back'],
                'beatMarks': [[1., 2, 3, '4/4'], [1.5, 0, 3, '']]}
        scene = self.engine.build_score_scene(view, {'laneFooter': ['empty', 'focus', 111, 22, 43, 14]}, regions=self.regions)
        self.assertEqual(scene['marks'], [[160, 2, '3  4/4'], [210, 0, '']])
        self.assertEqual(len(scene['lanes']), 2)
        self.assertEqual(scene['lanes'][0][3][0][:4], [160, 100, 60, '#abcdef'])
        self.assertEqual(scene['lanes'][0][4], [[110, 200, '#abcdef']])
        self.assertEqual(scene['regions'][0], 0)
        self.assertEqual(scene['laneFooter'], ['empty', 'focus', 111, 22, 43, 14])
        self.assertEqual(self.engine.lane_note_at(160, 'back', view)['id'], 'c')
        self.assertEqual(self.engine.pitch_note_at(170, 120, view)['id'], 'a')
        self.assertIsNone(self.engine.pitch_note_at(170, 40, view))

    def test_interval_index_keeps_long_overlaps_and_invalidates_viewport_cache(self):
        project = project_notes([('long', 'lead', 0, 100, 60), ('short', 'lead', 1, 2, 62)])
        view = {**self.view, 'visibleStart': 10, 'visibleSpan': 2}
        engine = TimelineScene(project)
        self.assertEqual([n['id'] for n in engine.visible_notes(['lead'], view)], ['long'])
        self.assertEqual([n['id'] for n in engine.visible_notes(['lead'], self.view)], ['long', 'short'])

    def test_cached_pan_matches_fresh_projection_at_clipping_and_membership_boundaries(self):
        project = project_notes([(str(i), 'lead', i * .025, i * .025 + .07, 60 + i % 2) for i in range(100)])
        engine = TimelineScene(project)
        previous = None
        for first in (0, .00001, .001, .002, .003, .025, .07, .069, .5, .50001, .501, 1, 0):
            view = {**self.view, 'visibleStart': first, 'visibleSpan': 2.5, 'plotRight': 160}
            scene = engine.build_score_scene(view, {'noteTool': True})
            self.assertEqual(scene, build_score_scene(project, view, {'noteTool': True}))
            if previous is not None:
                self.assertEqual(previous[0], previous[1])  # Publishing a new frame never mutates the last snapshot.
            previous = scene, deepcopy(scene)

    def test_all_4000_visible_notes_cached_pan_within_frame_budget(self):
        project = project_notes([(f'n{i}', 'lead', i * .25, i * .25 + .2, 60 + i % 5) for i in range(4000)])
        engine = TimelineScene(project)
        timings = []
        for i in range(220):
            view = {**self.view, 'visibleStart': i * .00001, 'visibleSpan': 1000}
            started = perf_counter()
            scene = engine.build_score_scene(view, {'noteTool': True})
            elapsed = perf_counter() - started
            if i >= 20:
                timings.append(elapsed)
        med = median(timings)
        p95 = sorted(timings)[int(len(timings) * .95)]
        print(f'4000 simultaneously visible notes, cached pan: median={med * 1000:.3f}ms '
              f'p95={p95 * 1000:.3f}ms max={max(timings) * 1000:.3f}ms')
        self.assertEqual(len(scene['notes']), 4000)
        self.assertLess(med, .012)
        p95_budget = .030 if __import__('os').environ.get('GITHUB_ACTIONS') else .0166
        self.assertLess(p95, p95_budget)

    def test_projector_has_no_heavy_or_qt_imports(self):
        path = Path(__file__).resolve().parents[1] / 'src/vwa/tuning/timeline_scene.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        modules = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        modules += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        self.assertFalse(any(m and m.split('.')[0] in ('PySide6', 'PyQt6', 'scipy', 'librosa', 'numpy') for m in modules))

    def test_4000_note_viewport_frame_under_five_ms(self):
        project = project_notes([(f'n{i}', 'lead', i * .25, i * .25 + .2, 58 + i % 10) for i in range(4000)])
        engine = TimelineScene(project)
        timings, counts = [], []
        for i in range(220):
            view = {**self.view, 'visibleStart': i * .137, 'visibleSpan': 18}
            started = perf_counter()
            scene = engine.build_score_scene(view, {'selectedNoteIds': ['n100'], 'noteTool': True})
            elapsed = perf_counter() - started
            if i >= 20:
                timings.append(elapsed)
                counts.append(len(scene['notes']))
        p95 = sorted(timings)[int(len(timings) * .95)]
        print(f'4000-note viewport projection: median={median(timings) * 1000:.3f}ms '
              f'p95={p95 * 1000:.3f}ms max={max(timings) * 1000:.3f}ms '
              f'visible={min(counts)}..{max(counts)}')
        self.assertGreater(min(counts), 0)
        self.assertLess(p95, .005)


def math_round(value):
    return int(value + .5)


if __name__ == '__main__':
    unittest.main()
