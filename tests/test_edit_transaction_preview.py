import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vwa.formats.edit_bindings import extract_editable_score
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.score_edit_engine import ScoreEditEngine


def op(action, **payload):
    return EditOperation(action, payload)


from copy import deepcopy
from vwa.tuning.edit_policy import HARD_BOUNDARY_CODES, HardBoundaryError, EditPolicy


class Transactions(unittest.TestCase):
    def setUp(self):
        self.group = dict(
            uuid="g",
            notes=[dict(onset=x, duration=10, pitch=60, lyrics="la") for x in (0, 20, 50)],
            parameters=dict(pitchDelta=dict(mode="linear", points=[0, 2, 52, 9])),
        )
        self.data = dict(
            library=[self.group],
            tracks=[dict(groups=[dict(groupID="g", blickAbsoluteBegin=20, blickAbsoluteEnd=50), dict(groupID="g")])],
        )
        score = extract_editable_score(self.data, "svp")
        self.pid = next(iter(score.placements))
        self.ids = list(score.notes)

    def test_scopes(self):
        operation = op("update", note_id=self.ids[1], patch=dict(pitch=65))
        preview = ScoreEditEngine.validate(self.data, "svp", EditPlan((operation,)))
        self.assertEqual(preview.conflicts[0].code, "SHARED_SCOPE_REQUIRED")
        linked = ScoreEditEngine.apply(self.data, "svp", EditPlan((operation,), EditPolicy(shared_scope="linked")))
        self.assertEqual(len(linked.preview.affected_placements), 2)
        detached = ScoreEditEngine.apply(
            self.data, "svp", EditPlan((op("detach_group", placement_id=self.pid), operation))
        )
        self.assertTrue(detached.ok, detached.preview.conflicts)
        old, new = detached.output_data["library"]
        self.assertEqual(old, self.group)
        self.assertEqual(new["notes"][1]["pitch"], 65)
        self.assertEqual(new["parameters"], old["parameters"])
        self.assertEqual(new["notes"][::2], old["notes"][::2])
        self.assertEqual(detached.output_data["tracks"][0]["groups"][1], dict(groupID="g"))

    def test_atomic(self):
        before = deepcopy(self.data)
        operations = (
            op("add", placement_id=self.pid, temp_id="x", note=dict(onset=32, duration=10, pitch=65, lyric="a")),
            op("transpose", note_ids=["$x"], semitones=2),
            op("set_anchors", note_id="$x", anchors=[[33, 1], [39, 3]]),
        )
        policy = EditPolicy(shared_scope="detach")
        plan = EditPlan(operations, policy)
        preview = ScoreEditEngine.preview(self.data, "svp", plan)
        self.assertTrue(preview.ok, preview.conflicts)
        result = ScoreEditEngine.apply(self.data, "svp", plan)
        self.assertEqual(result.preview, preview)
        self.assertIn(preview.created_ids["$x"], extract_editable_score(result.output_data, "svp").notes)
        self.assertEqual(result.output_data["library"][1]["notes"][2]["pitch"], 67)
        self.assertEqual(result.curve_receipts[0]["untouched_max_drift"], 0)
        self.assertIsNone(
            ScoreEditEngine.apply(self.data, "svp", EditPlan(operations, policy, dry_run=True)).output_data
        )
        for patch in (dict(pitch=128), dict(duration=0), dict(onset=25), dict(onset=48), dict(duration=float("nan"))):
            failed = ScoreEditEngine.apply(
                self.data, "svp", EditPlan((*operations, op("update", note_id="$x", patch=patch)), policy)
            )
            self.assertFalse(failed.ok)
            self.assertIsNone(failed.output_data)
        self.assertEqual(before, self.data)

    def test_curve_operations_and_failure(self):
        policy = EditPolicy(shared_scope="detach")

        def curve(action, **args):
            return op(action, placement_id=self.pid, start=22, end=40, channel="pitchDelta", **args)

        operations = (
            curve("draw_gesture", samples=[[23, 1], [30, 4], [35, 0]]),
            curve("nudge_region", delta=3),
            curve("shape_phrase", scale=0.9),
            curve("refit_sparse"),
            curve("clear_region"),
        )
        receipt = ScoreEditEngine.apply(self.data, "svp", EditPlan(operations, policy))
        self.assertTrue(receipt.ok, receipt.preview.conflicts)
        self.assertEqual(len(receipt.curve_receipts), 5)
        failed = ScoreEditEngine.apply(
            self.data,
            "svp",
            EditPlan(
                (
                    *operations,
                    op("draw_gesture", placement_id=self.pid, channel="systemPitchDelta", samples=[[23, 1], [25, 2]]),
                ),
                policy,
            ),
        )
        self.assertEqual(failed.preview.conflicts[0].code, "UNREPRESENTABLE_CURVE")
        self.assertIsNone(failed.output_data)

    def test_recovery(self):
        self.assertEqual(len(HARD_BOUNDARY_CODES), 12)
        for code in HARD_BOUNDARY_CODES:
            self.assertTrue(HardBoundaryError(code).conflict.recovery_suggestions)
        for fmt, plan, code in [
            ("svp", EditPlan((), expected_source_sha256="bad"), "STALE_REVISION"),
            ("acep2", EditPlan(()), "UNSAFE_CONTAINER_WRITE"),
            ("svp", EditPlan((op("delete", note_ids=["missing"]),)), "AMBIGUOUS_TARGET"),
            ("svp", EditPlan((op("add"),) * 4097), "RESOURCE_LIMIT"),
        ]:
            self.assertEqual(ScoreEditEngine.preview(self.data, fmt, plan).conflicts[0].code, code)


if __name__ == "__main__":
    unittest.main()
