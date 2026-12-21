"""Native document and binding fidelity across supported hosts."""

import copy
import unittest
import numpy as np

from vwa.formats.edit_bindings import extract_editable_score
from vwa.formats.edit_ir import QUARTER
from vwa.formats.curve_codec import validate_noop_roundtrip
from vwa.formats.host_capabilities import inspect_project_capabilities
from vwa.tuning.curve_evaluator import evaluate_pitch_segment, evaluate_curve
from vwa.tuning.tuning_native_pitch import extract_native_pitch_segments, evaluate_pitch_viewport

STEP = QUARTER // 480


class NativeTests(unittest.TestCase):
    def test_score_bridge(self):
        from vwa.formats import svp_adapter
        from vwa.formats.score_ir import ScoreProject

        data = dict(
            version=182,
            time=dict(tempo=[dict(position=0, bpm=120)]),
            tracks=[dict(mainRef=dict(isInstrumental=False), mainGroup=dict(notes=[]))],
        )
        score = ScoreProject.from_native(data, "svp", svp_adapter).to_editable_score()
        self.assertEqual(score.host_variant, "sv2")
        self.assertIs(score.payloads[score.metadata["source_payload_ref"]], data)

    def read(self, data, fmt):
        original = copy.deepcopy(data)
        result = extract_editable_score(data, fmt)
        report = validate_noop_roundtrip(result, original_data=original)
        self.assertTrue(report.ok, report.issues)
        self.assertEqual(data, original)
        return result

    def test_shared(self):
        group = dict(
            uuid="g",
            notes=[dict(onset=0, duration=100, pitch=60)],
            parameters={
                key: dict(points=[0, 1, 100, 2], mode=m)
                for key, m in zip(("voicing", "vibratoEnv", "loudness"), ("linear", "cosine", "cubic"))
            },
        )
        refs = [
            dict(groupID="g", blickOffset=i, pitchOffset=2, blickAbsoluteBegin=i + 5, blickAbsoluteEnd=i + 80)
            for i in (100, 200)
        ]
        score = self.read(dict(library=[group], tracks=[dict(mainGroup={}, groups=refs)]), "svp")
        self.assertEqual(score.host_variant, "sv1")
        _, a, b = score.placements.values()
        self.assertEqual(
            (a.shared_reference_count, a.visible_start, a.visible_end, b.time_offset), (2, 105, 180, 200)
        )
        self.assertEqual(a.notes[0].pitch_cents, 6200)
        self.assertNotEqual(a.notes[0].note_id, b.notes[0].note_id)
        self.assertEqual([c.default for c in a.curves], [1, 1, 0])
        self.assertEqual([c.segments[0].mode for c in a.curves], ["linear", "cosine", "cubic"])

    def test_sv2(self):
        control = dict(type="curve", id="native", pos=50, pitch=61, points=[0, -1, 20, 1], extra={"x": 1})
        group = dict(
            pitchControls=[dict(type="point", id="p", pos=10, pitch=60), control],
            systemPitchDelta=dict(points=[0, 1]),
            pitchTakes=[{"id": 2}],
        )
        data = dict(tracks=[dict(mainGroup=group, mainRef=dict(takes=[1]))])
        score = self.read(data, "svp")
        self.assertTrue(inspect_project_capabilities(data, "svp").supports_sv2_pitch_controls)
        p = next(iter(score.placements.values()))
        self.assertEqual(p.metadata["takes"], (1,))
        self.assertEqual(p.metadata["pitchTakes"][0]["id"], 2)
        self.assertEqual(p.curves[0].source_layer, "system")
        point, curve = p.pitch_segments[-2:]
        self.assertEqual(point.origin_pitch_cents, 6000)
        self.assertEqual(curve.binding.native_id, "native")
        self.assertIs(score.payloads[curve.native_payload_ref], control)
        np.testing.assert_equal(evaluate_pitch_segment(curve, [50, 60, 70]), [6000, 6100, 6200])
        self.assertEqual(curve.anchors[0].value, -100)
        self.assertEqual(evaluate_pitch_viewport(curve, 50, 71, 2).values_max.max(), 6200)
        control["extra"]["x"] = 3
        self.assertFalse(validate_noop_roundtrip(score).ok)

    def test_ace(self):
        rows = [
            dict(type="anchor", points=[[0, 60], [10, 61]], pointsVUV=[0, 1, 5, 0]),
            dict(type="data", offset=20, values=[10, 15]),
            dict(type="gap"),
        ]
        pattern = dict(
            notes=[dict(pos=0, dur=20, pitch=61, brLen=14)],
            parameters=dict(pitchDelta=rows, energy=[dict(type="data", values=[1])]),
        )
        for container, fmt, writable in (("acep-plain", "acep", True), ("acep2", "acep2", False)):
            data = dict(container=container, project=dict(version=9, tracks=[dict(patterns=[pattern])]))
            score = self.read(data, fmt)
            self.assertIs(score.metadata["writable_container"], writable)
            self.assertIs(inspect_project_capabilities(data, fmt).writable_container, writable)
            self.assertEqual(next(iter(score.notes.values())).metadata["brLen"], 14)
            a, d, gap = score.pitch_segments.values()
            self.assertEqual((a.basis, d.basis), ("absolute_pitch", "relative_pitch"))
            np.testing.assert_equal(evaluate_pitch_segment(a, [0, 5 * STEP]), [6000, np.nan])
            self.assertEqual(d.anchors[1].value, 15)
            self.assertIs(score.payloads[gap.native_payload_ref], rows[-1])
            self.assertIn("pointsVUV", [c.parameter for c in score.curves.values()])

    def test_ustx(self):
        pitch = dict(
            snap_first=True, data=[dict(x=i * 50, y=i, shape=s) for i, s in enumerate(("io", "i", "o", "l"))]
        )
        part = dict(
            track_no=0,
            position=480,
            notes=[dict(position=0, duration=480, tone=60, pitch=pitch)],
            curves=[dict(abbr=k, xs=[0, 480], ys=[0, 100]) for k in ("pitd", "dyn")],
        )
        data = dict(tracks=[{}], voice_parts=[part], tempos=[dict(position=0, bpm=120)])
        score = self.read(data, "ustx")
        a, b = extract_native_pitch_segments(data, "ustx")
        self.assertEqual(a.owner_ids, tuple(score.notes))
        self.assertEqual(a.metadata["shapes"], ("io", "i", "o", "l"))
        self.assertTrue(a.metadata["snap_first"])
        self.assertEqual(a.anchors[1].time, QUARTER // 10)
        self.assertEqual(b.kind, "deviation")
        self.assertEqual(len(score.curves), 2)

    def test_vocaloid(self):
        for fmt in ("vpr", "vprx", "vsqx"):
            notes = [dict(pos=0, duration=20, number=60, directPitches=[dict(pos=1, value=30)])]
            part = dict(
                pos=10,
                duration=20,
                notes=notes,
                controllers=[
                    dict(name=k, events=[dict(pos=1, value=4), dict(pos=6, value=9)])
                    for k in ("pitchBend", "pitchBendSens", "DYN", "BRE")
                ],
            )
            score = self.read(dict(tracks=[dict(parts=[part])]), fmt)
            self.assertEqual(len(score.pitch_segments), 5)
            c = next(c for c in score.curves.values() if c.parameter == "pitchBend")
            np.testing.assert_equal(evaluate_curve(c, np.array([10, 11, 15, 16]) * STEP), [0, 4, 4, 9])

    def test_xml(self):
        for version, part, cc, t, v, ids in [
            (3, "musicalPart", "mCtrl", "posTick", "attr", ("PIT", "PBS", "DYN", "BRE")),
            (4, "vsPart", "cc", "t", "v", "PSDB"),
        ]:
            controls = "".join(f'<{cc}><{t}>3</{t}><{v} id="{k}">17</{v}></{cc}>' for k in ids)
            xml = f'<vsq{version} xmlns="urn:test"><vsTrack><{part}>{controls}</{part}></vsTrack></vsq{version}>'
            score = self.read(dict(xml=xml), "vsqx")
            self.assertEqual(len(score.pitch_segments), 4)
            for s in score.pitch_segments.values():
                self.assertEqual((s.kind, s.interpolation, s.anchors[0].value), ("controller", "step", 17))


if __name__ == "__main__":
    unittest.main()
