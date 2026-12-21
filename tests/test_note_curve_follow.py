import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vwa.formats.edit_bindings import extract_editable_score
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.score_edit_engine import ScoreEditEngine


def op(action, **payload):
    return EditOperation(action, payload)


class Follow(unittest.TestCase):
    def setUp(self):
        self.group = dict(
            notes=[dict(onset=i, duration=10, pitch=60, lyrics="la") for i in (12, 33)],
            pitchControls=[
                dict(type="curve", id=str(x), pitch=60, pos=x, points=[0, 0, 3, 0.1], opaque="keep") for x in (13, 34)
            ],
            parameters=dict(
                pitchDelta=dict(mode="linear", points=[0, 1, 13, 9, 34, 5, 80, 2]),
                loudness=dict(points=[15, 5]),
                systemPitchDelta=dict(points=[40, 8]),
            ),
        )
        self.data = dict(version=200, tracks=[dict(mainGroup=self.group)])
        self.ids = list(extract_editable_score(self.data, "svp").notes)

    def apply(self, *ops):
        r = ScoreEditEngine.apply(self.data, "svp", EditPlan(ops))
        self.assertTrue(r.ok, r.preview.conflicts)
        group = r.output_data["tracks"][0]["mainGroup"]
        for k in ("loudness", "systemPitchDelta"):
            self.assertEqual(group["parameters"][k], self.group["parameters"][k])
        self.assertEqual(group["parameters"]["pitchDelta"]["points"][-2:], [80, 2])
        return group

    def test_multiple_placements(self):
        from copy import deepcopy

        sibling = deepcopy(self.group)
        self.data["tracks"].append(dict(mainGroup=sibling))
        ids = list(extract_editable_score(self.data, "svp").notes)
        result = ScoreEditEngine.apply(self.data, "svp", EditPlan((op("transpose", note_ids=ids, semitones=3),)))
        self.assertTrue(result.ok, result.preview.conflicts)
        self.assertEqual(len(result.preview.affected_placements), 2)
        for t in result.output_data["tracks"]:
            self.assertEqual([n["pitch"] for n in t["mainGroup"]["notes"]], [63, 63])
            self.assertEqual(t["mainGroup"]["parameters"], self.group["parameters"])

    def test_follow(self):
        key = self.ids[0]
        group = self.apply(op("transpose", note_ids=self.ids, semitones=2))
        self.assertEqual(group["parameters"], self.group["parameters"])
        self.assertEqual(group["pitchControls"][0], dict(self.group["pitchControls"][0], pitch=62))
        for patch, expected in [(dict(onset=14), 15), (dict(duration=20), 14)]:
            self.assertEqual(self.apply(op("update", note_id=key, patch=patch))["pitchControls"][0]["pos"], expected)
        group = self.apply(op("quantize", note_ids=self.ids, grid=10, strength=1))
        self.assertEqual([c["pos"] for c in group["pitchControls"]], [11, 31])
        group = self.apply(op("duplicate", note_ids=[key], offset=40))
        self.assertEqual(group["pitchControls"][-1]["pos"], 53)
        self.assertNotEqual(group["pitchControls"][-1]["id"], "13")
        group = self.apply(op("delete", note_ids=[key]))
        self.assertEqual(group["pitchControls"], self.group["pitchControls"][1:])
        split = op("split", note_id=key, at=17, right_temp_id="right")
        for ops in [(split,), (split, op("merge", note_ids=[key, "$right"]))]:
            self.assertEqual(self.apply(*ops)["pitchControls"], self.group["pitchControls"])


if __name__ == "__main__":
    unittest.main()
