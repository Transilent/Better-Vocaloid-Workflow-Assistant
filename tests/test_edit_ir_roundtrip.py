"""EditIR invariants, evaluator accuracy and viewport budget."""

from dataclasses import replace
import json
from time import perf_counter
import unittest

import numpy as np

from vwa.formats.curve_codec import validate_noop_roundtrip, CurveCodecRegistry
from vwa.formats.edit_bindings import extract_editable_score, rebind_binding
from vwa.formats.edit_ir import (
    QUARTER,
    CurveSegment,
    EditableCurve,
    SplineAnchor,
    ticks_to_music_time,
    music_time_to_ticks,
    semitones_to_cents,
    cents_to_semitones,
    freeze_mapping,
    bytes_sha256,
)
from vwa.tuning.curve_evaluator import evaluate_anchors, evaluate_curve, project_viewport
from vwa.tuning.tuning_clock import ProjectClock, SV_QUARTER
from vwa.tuning.tuning_pitch_layer import _pchip_values


class EditTests(unittest.TestCase):
    def test_clock(self):
        self.assertEqual(QUARTER, SV_QUARTER)
        for ppq in (480, 997, QUARTER):
            for x in (-13, 0, 10**9 + 1):
                self.assertEqual(music_time_to_ticks(ticks_to_music_time(x, ppq), ppq), x)
        self.assertEqual(cents_to_semitones(semitones_to_cents(62.25)), 62.25)
        clock = ProjectClock(
            dict(tempo=[dict(position=0, bpm=120), dict(position=QUARTER, bpm=60)]),
            step=QUARTER // 480,
            native_origin=1920,
        )
        self.assertEqual(clock.native_tick_to_music_time(2400), QUARTER)
        self.assertEqual(clock.music_time_to_native_tick(QUARTER), 2400)
        self.assertEqual(clock.interval_to_seconds(0, 2 * QUARTER), 1.5)
        with self.assertRaises(TypeError):
            freeze_mapping({"a": [{}]})["a"][0]["k"] = 1

    def test_identity(self):
        notes = [dict(id="a", onset=1, pitch=60), dict(onset=2, pitch=61)]
        data = {"tracks": [{"mainGroup": {"notes": notes}}]}
        score = extract_editable_score(data, "svp", source_bytes=b"original")
        self.assertEqual(score.source_sha256, bytes_sha256(b"original"))
        self.assertTrue(validate_noop_roundtrip(score, original_data=data).ok)
        a, b = score.notes.values()
        notes.insert(0, dict(onset=0, pitch=58))
        notes[2]["pitch"] += 1
        ids = {b.binding.fingerprint: b.note_id, a.binding.fingerprint: "ignored"}
        updated = extract_editable_score(data, "svp", persisted_ids=ids)
        self.assertIn(a.note_id, updated.notes)
        self.assertEqual(updated.notes[b.note_id].pitch_cents, 6200)
        self.assertEqual(rebind_binding(b.binding, updated.bindings.values()).status, "moved")
        self.assertEqual(rebind_binding(b.binding, [b.binding, b.binding]).status, "ambiguous")
        notes.pop(1)
        self.assertEqual(
            rebind_binding(a.binding, extract_editable_score(data, "svp").bindings.values()).status, "missing"
        )
        self.assertFalse(validate_noop_roundtrip(score).ok)
        registry = CurveCodecRegistry()

        class Codec:
            host = "svp"

        codec = Codec()
        registry.register(codec)
        self.assertEqual(registry.list(), ("svp",))
        self.assertIs(registry.get("svp"), codec)

    def test_invalid(self):
        score = extract_editable_score({"tracks": [{"notes": [{"pitch": 61}]}]}, "ufdata")
        track = score.tracks[0]
        p = track.placements[0]
        n = replace(p.notes[0], pitch_cents=np.nan, native_payload_ref="missing")
        broken = replace(score, tracks=(replace(track, placements=(replace(p, notes=(n, n)),)),))
        self.assertTrue(
            {"duplicate_id", "non_finite", "unresolved_payload"}
            <= {i.code for i in validate_noop_roundtrip(broken).issues}
        )

    def test_modes(self):
        x = np.array([0, 4, 8, 12])
        y = np.array([0.0, 4.0, 6.0, 1.0])
        a = tuple(SplineAnchor(str(i), int(t), v) for i, (t, v) in enumerate(zip(x, y)))
        grid = np.arange(13)
        np.testing.assert_allclose(
            evaluate_anchors(a, grid, mode="pchip"), _pchip_values(x, y, grid), atol=1e-10
        )
        self.assertAlmostEqual(evaluate_anchors(a, [1], mode="cosine")[0], 2 - np.sqrt(2))
        self.assertEqual(evaluate_anchors(a, [1])[0], 1.0)
        self.assertEqual(evaluate_anchors(a, [2], mode="cubic")[0], 2.125)
        np.testing.assert_equal(
            evaluate_anchors((*a, SplineAnchor("last", 4, 99)), [-2, 4, 7, 13], mode="step", default=-1),
            [-1, 99, 99, 1],
        )
        s = CurveSegment("s", 0, 5, "linear", a[:2])
        curve = EditableCurve(
            "c",
            "p",
            "dyn",
            "native",
            "native",
            0,
            "placement",
            (),
            (s, replace(s, start=8, end=13, anchors=a[2:])),
            "native",
        )
        np.testing.assert_equal(evaluate_curve(curve, [4, 5, 7, 8], default=np.nan), [4, np.nan, np.nan, 6])
        view = project_viewport(curve, 0, 13, 1)
        self.assertEqual((view.segment_count, view.values_min[0], view.values_max[0]), (2, 0, 6))

    def test_baseline(self):
        class Native(dict):
            def __deepcopy__(self, memo):
                raise AssertionError("Native document copied")

        points = [v for i in range(400000) for v in (i * 1470000, i % 100)]
        param = Native(mode="linear", points=points)
        notes = [Native(onset=i * QUARTER, duration=QUARTER, pitch=60) for i in range(5000)]
        data = Native(tracks=[dict(mainGroup=dict(notes=notes, parameters=dict(loudness=param)))])
        size = len(json.dumps(data))
        start = perf_counter()
        score = extract_editable_score(data, "svp")
        elapsed = (perf_counter() - start) * 1000
        curve = next(iter(score.curves.values()))
        self.assertIs(score.payloads[curve.segments[0].native_payload_ref], param)
        self.assertEqual(len(score.notes), 5000)
        timings = []
        for i in range(60):
            start = i * QUARTER
            before = perf_counter()
            view = project_viewport(curve, start, start + 4 * QUARTER, 1024)
            timings.append(1000 * (perf_counter() - before))
            self.assertEqual(len(view.visible_anchors), 1920)
        p95 = np.percentile(timings, 95)
        overview = []
        for _ in range(25):
            before = perf_counter()
            view = project_viewport(curve, 0, points[-2] + 1, 1024)
            overview.append(1000 * (perf_counter() - before))
            self.assertEqual(len(view.visible_anchors), 400000)
            self.assertEqual(view.values_max.min(), 99)
        print(f"Overview P95 {np.percentile(overview, 95):.3f} ms")
        self.assertLess(np.percentile(overview, 95), 16)
        print(f"{size} bytes, 5000 notes, 400000 anchors, index {elapsed:.2f} ms, viewport P95 {p95:.3f} ms")
        self.assertLess(elapsed, 15000)
        self.assertLess(p95, 16)


if __name__ == "__main__":
    unittest.main()
