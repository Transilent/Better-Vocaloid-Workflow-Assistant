"""Stage 4 native transactions without a GUI or a host installation."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vwa.formats.edit_bindings import extract_editable_score
from vwa.formats.svp_curve_codec import DEFAULT_REGISTRY
from vwa.formats.vocaloid_pitch import step_values
from vwa.state.song_edit_contract import normalize, NOTES
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.score_edit_engine import CURVES, ScoreEditEngine


def edit(data, fmt, op="set_anchors", **payload):
    score = extract_editable_score(data, fmt)
    payload.setdefault("placement_id", next(iter(score.placements)))
    plan = EditPlan((EditOperation(op, payload),), timebase="native_ticks")
    return ScoreEditEngine.apply(data, fmt, plan)


class Stage4(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(DEFAULT_REGISTRY.list(), ("acep", "svp", "ustx", "vpr", "vprx", "vsqx"))
        self.assertEqual(len(NOTES), 12)
        self.assertEqual(CURVES, {"set_anchors", "draw_gesture", "nudge_region", "shape_phrase",
                                  "clear_region", "refit_sparse", "decimate_curve"})
        with self.assertRaises(ValueError):
            normalize("edit_notes", operations=[{"op": "set_anchors"}])
        data = dict(tracks=[dict(mainGroup=dict(notes=[]))])
        pid = next(iter(extract_editable_score(data, "svp").placements))
        plan = normalize("batch", operations=[
            dict(action="edit_notes", ops=[
                dict(op="add", placement_id=pid, temp_id="x", note=dict(onset=0, duration=100, pitch=60)),
                dict(op="transpose", note_id="$x", semitones=2)]),
            dict(action="edit_curves", ops=[dict(op="set_anchors", note_id="$x", anchors=[[2, 1], [4, 2]])])])
        result = ScoreEditEngine.apply(data, "svp", plan)
        self.assertTrue(result.ok, result.preview.conflicts)
        self.assertIn("$x", result.preview.created_ids)
        self.assertEqual(result.output_data["tracks"][0]["mainGroup"]["notes"][0]["pitch"], 62)

    def test_ace(self):
        rows = [dict(type="anchor", points=[0, 60, 5, 62, 10, 60], pointsVUV=[0, 1], another=3),
                dict(type="data", offset=0, values=[.1, .2, .3])]
        part = dict(notes=[dict(pos=0, dur=20, pitch=60, brLen=4)], parameters=dict(pitchDelta=rows))
        data = dict(version=9, tracks=[dict(patterns=[part])])
        original = deepcopy(data)
        result = edit(data, "acep", anchors=[[5, 63]], value_basis="absolute_pitch")
        self.assertTrue(result.ok, result.preview.conflicts)
        out = result.output_data["tracks"][0]["patterns"][0]
        self.assertEqual(out["notes"], part["notes"])
        self.assertEqual(out["parameters"]["pitchDelta"], [dict(rows[0], points=[0, 60, 5, 63, 10, 60]), rows[1]])
        result = edit(data, "acep", "clear_region", start=1, end=2, value_basis="relative_pitch")
        self.assertEqual(result.output_data["tracks"][0]["patterns"][0]["parameters"]["pitchDelta"][1]["values"],
                         [.1, None, .3])
        self.assertEqual(data, original)
        for field in [dict(container="acep2"), dict(plugin=dict(stateBlob=b"opaque")), dict(versionRevision=1)]:
            result = edit(dict(data, **field), "acep", anchors=[[1, 62]])
            self.assertEqual(result.preview.conflicts[0].code, "UNSAFE_CONTAINER_WRITE")

    def test_ace_gaps_and_type_conflict(self):
        row = dict(type="anchor", points=[0, 60, 10, 62, 11, 0, 20, 58, 25, 59])
        data = dict(version=9, tracks=[dict(patterns=[dict(notes=[], parameters=dict(pitchDelta=[row]))])])
        curve_id = next(iter(extract_editable_score(data, "acep").curves))
        result = edit(data, "acep", anchors=[[5, 61]], curve_id=curve_id, value_basis="relative_pitch")
        self.assertFalse(result.ok)
        result = edit(data, "acep", "clear_region", start=5, end=7, curve_id=curve_id,
                      clear_mode="value", value=60)
        self.assertTrue(result.ok, result.preview.conflicts)
        points = result.output_data["tracks"][0]["patterns"][0]["parameters"]["pitchDelta"][0]["points"]
        self.assertEqual(points, [0, 60, 5, 60, 6, 60, 10, 62, 11, 0, 20, 58, 25, 59])

    def test_ustx(self):
        note = dict(position=0, duration=480, tone=60, pitch=dict(data=[dict(x=0, y=0, shape="o")]))
        part = dict(track_no=0, position=0, notes=[note], curves=[
            dict(abbr="pitd", xs=[0, 10, 20], ys=[5, 80, 7]), dict(abbr="clr", xs=[0], ys=[2])])
        data = dict(tracks=[{}], voice_parts=[part])
        nid = next(iter(extract_editable_score(data, "ustx").notes))
        result = edit(data, "ustx", channel="note.pitch.data", note_id=nid, anchors=[[-10, 4, "i"]])
        self.assertTrue(result.ok, result.preview.conflicts)
        out = result.output_data["voice_parts"][0]
        self.assertEqual(out["curves"], part["curves"])
        self.assertEqual(out["notes"][0]["pitch"]["data"][0], dict(x=-10, y=4, shape="i"))
        for op in CURVES:
            kw = dict(samples=[[x, 2*x] for x in range(1, 20)]) if op in ("set_anchors", "draw_gesture") else {}
            result = edit(data, "ustx", op, channel="pitd", start=1, end=20, **kw)
            self.assertTrue(result.ok, (op, result.preview.conflicts))
            out = result.output_data["voice_parts"][0]
            self.assertEqual(out["notes"], [note])
            self.assertEqual(out["curves"][1], part["curves"][1])
            if op == "clear_region":
                self.assertEqual(out["curves"][0]["ys"], [5, 7])
            if op == "draw_gesture":
                self.assertEqual(len(out["curves"][0]["xs"]), 4)
                self.assertEqual(result.curve_receipts[0]["max_error"], 0)

    def test_held_pitch(self):
        for fmt in ("vpr", "vprx", "vsqx"):
            controls = [dict(name="pitchBend", events=[dict(pos=0, value=100), dict(pos=20, value=-50)]),
                        dict(name="pitchBendSens", events=[dict(pos=0, value=2), dict(pos=25, value=3)])]
            data = dict(tracks=[dict(parts=[dict(notes=[], controllers=controls)])])
            result = edit(data, fmt, "draw_gesture", samples=[[x, 450] for x in range(10, 40)])
            self.assertTrue(result.ok, result.preview.conflicts)
            out = result.output_data["tracks"][0]["parts"][0]["controllers"]
            for row, original in zip(out, controls):
                self.assertEqual([e["pos"] for e in row["events"]], [0, 10, 40])
                self.assertEqual(row["events"][-1]["value"], original["events"][-1]["value"])
            self.assertLess(result.curve_receipts[0]["max_error"], .031)

    def test_controller_aliases_and_limits(self):
        for channel, value in (("D", 71), ("B", 104), ("P", -8192), ("S", 24)):
            data = dict(tracks=[dict(parts=[dict(notes=[], controllers=[
                dict(name=channel, events=[dict(pos=0, value=value)])])])])
            result = edit(data, "vsqx", "clear_region", channel=channel, start=0, end=5)
            self.assertTrue(result.ok, result.preview.conflicts)
            rows = result.output_data["tracks"][0]["parts"][0]["controllers"]
            self.assertEqual(rows[0]["events"], [dict(pos=5, value=value)])
            self.assertFalse(edit(data, "vsqx", channel=channel, anchors=[[1, 8192]]).ok)

    def test_xml(self):
        from tests.factories import write_vsqx_fixture as write_fixture
        from vwa.formats.vsqx_adapter import Layout, read
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            for version in (3, 4):
                path = Path(folder) / "song.vsqx"
                write_fixture(path, version)
                data = read(path.read_bytes())
                pid = extract_editable_score(data, "vsqx").tracks[1].placements[0].placement_id
                result = edit(data, "vsqx", placement_id=pid, start=120, end=550, anchors=[[120, 720]])
                self.assertTrue(result.ok, result.preview.conflicts)
                rows = Layout(result.output_data).sequence["tracks"][1]["parts"][0]["controllers"]
                for name, value in (("pitchBend", -157), ("pitchBendSens", 5)):
                    events = next(r["events"] for r in rows if r["name"] == name)
                    self.assertEqual(step_values([550], events, 0)[0], value)


if __name__ == "__main__":
    unittest.main()
