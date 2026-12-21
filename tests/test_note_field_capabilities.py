import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vwa.formats.edit_bindings import extract_editable_score
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.score_edit_engine import ScoreEditEngine


def op(action, **payload):
    return EditOperation(action, payload)


from vwa.tuning.note_field_specs import read_canonical_note, apply_note_patch
from vwa.tuning.edit_policy import EditPolicy


class Fields(unittest.TestCase):
    def test_fields(self):
        note = {}
        apply_note_patch(
            note,
            "svp",
            "sv1",
            dict(fine_tune_cents=20, vibrato=dict(period_ms=200, start_ms=10), transition=dict(left_ms=20)),
        )
        self.assertEqual(note["attributes"], dict(fF0Vbr=5, tF0VbrStart=0.01, tF0Left=0.02))
        self.assertEqual(read_canonical_note({}, "svp", "sv1", note)["vibrato"]["frequency_hz"], 5)
        with self.assertRaises(ValueError):
            apply_note_patch(note, "svp", "sv1", dict(vibrato=dict(period_ms=100, frequency_hz=10)))
        self.assertEqual(
            apply_note_patch({}, "svp", "sv2", dict(transition=dict(left_ms=30)))[0]["status"], "unsupported"
        )
        u = {}
        apply_note_patch(u, "ustx", "ustx", dict(fine_tune_cents=3, vibrato=dict(frequency_hz=4)))
        self.assertEqual(u, dict(tuning=3, vibrato=dict(period=250)))
        for host in ("vpr", "vprx", "vsqx"):
            n = {"number": 60}
            rows = apply_note_patch(
                n,
                host,
                host,
                dict(expression=dict(velocity=73), fine_tune_cents=90),
                policy=EditPolicy(loss_policy="allow_approved_approximations"),
            )
            self.assertEqual(n, dict(velocity=73, number=61))
            self.assertIn("approximated", [r["status"] for r in rows])
        n = {}
        apply_note_patch(n, "acep", "acep", dict(pronunciation="la"))
        self.assertEqual(n, dict(pron="la"))

    def test_voicebank_and_phonemes(self):
        from vwa.formats.host_capabilities import inspect_project_capabilities

        data = dict(expressions={"clr": dict(options=["soft", "hard"])})
        caps = inspect_project_capabilities(data, "ustx")
        note = dict(lyric="la")
        apply_note_patch(
            note,
            "ustx",
            "ustx",
            dict(expression=dict(voice_color="soft", velocity=85), phonemes=[dict(symbol="l", start_ms=-10)]),
            capabilities=caps,
        )
        canonical = read_canonical_note(data, "ustx", "ustx", note)
        self.assertEqual(canonical["expression"]["voice_color"], "soft")
        self.assertEqual(canonical["phonemes"], [dict(symbol="l", start_ms=-10)])
        self.assertEqual(
            apply_note_patch(note, "ustx", "ustx", dict(expression=dict(voice_color="missing")), capabilities=caps)[0][
                "status"
            ],
            "unsupported",
        )
        phones = [dict(symbol="a", duration_ratio=1.3, strength=0.8)]
        for variant in ("sv1", "sv2"):
            note = {}
            apply_note_patch(note, "svp", variant, dict(phonemes=phones))
            self.assertEqual(read_canonical_note({}, "svp", variant, note)["phonemes"], phones)
            if variant == "sv1":
                self.assertEqual(note["attributes"]["dur"], [1.3])
            else:
                self.assertIsInstance(note["phonemes"], list)

    def test_takes(self):
        notes = [dict(onset=i * 20, duration=10, pitch=60, lyrics="a", takeId="a") for i in range(3)]
        data = dict(tracks=[dict(mainGroup=dict(notes=notes, takes=["a", "b"]))])
        ids = list(extract_editable_score(data, "svp").notes)
        for strategy, takes, expected in [("alternate", ["b", "a"], "bab"), ("explicit", ["a", "b", "b"], "abb")]:
            plan = EditPlan((op("assign_takes", note_ids=ids, take_ids=takes, strategy=strategy),))
            result = ScoreEditEngine.apply(data, "svp", plan)
            self.assertTrue(result.ok, result.preview.conflicts)
            self.assertEqual(
                "".join(n["takeId"] for n in result.output_data["tracks"][0]["mainGroup"]["notes"]), expected
            )
        del notes[0]["takeId"]
        self.assertEqual(ScoreEditEngine.preview(data, "svp", plan).capability_rows[0]["status"], "unsupported")


if __name__ == "__main__":
    unittest.main()
