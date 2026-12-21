import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vwa.formats.edit_bindings import extract_editable_score
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.score_edit_engine import ScoreEditEngine


def op(action, **payload):
    return EditOperation(action, payload)


from vwa.tuning.note_field_specs import classify_lyric_token


class Syllables(unittest.TestCase):
    def setUp(self):
        self.data = dict(
            tracks=[
                dict(
                    mainGroup=dict(
                        notes=[
                            dict(onset=i * 10, duration=10, pitch=60, lyrics=s, phonemes="l a" if not i else "")
                            for i, s in enumerate(("la", "-", "+", "br"))
                        ]
                    )
                )
            ]
        )
        self.ids = list(extract_editable_score(self.data, "svp").notes)

    def apply(self, *ops):
        r = ScoreEditEngine.apply(self.data, "svp", EditPlan(ops))
        self.assertTrue(r.ok, r.preview.conflicts)
        return r.output_data["tracks"][0]["mainGroup"]["notes"]

    def test_lyrics(self):
        self.assertEqual([classify_lyric_token(x) for x in ("-", "+", "br")], ["melisma", "continuation", "breath"])
        self.assertEqual(classify_lyric_token("br", literal=True), "syllable")
        out = self.apply(op("fill_lyrics", note_ids=self.ids, tokens=["hi", "+", "-", "br"]))
        self.assertEqual([n["lyrics"] for n in out], ["hi", "+", "-", "br"])
        self.assertEqual(out[0]["phonemes"], "l a")
        for mode, expected in [
            ("reattach", ["la", "+", "br"]),
            ("preserve", ["-", "+", "br"]),
            ("delete_chain", ["br"]),
        ]:
            self.assertEqual(
                [n["lyrics"] for n in self.apply(op("delete", note_ids=self.ids[:1], syllable_policy=mode))], expected
            )
        self.assertEqual(self.apply(op("split", note_id=self.ids[0], at=1))[1]["lyrics"], "-")

    def test_manual(self):
        key = self.ids[0]
        move = op("update", note_id=key, patch=dict(onset=45, pitch=71))
        self.assertEqual(self.apply(move)[-1]["phonemes"], "l a")
        lock = op("set_lock", note_ids=[key], fields=["pitch"], locked=True)
        for ops, code in [
            ((lock, move), "EXPLICIT_LOCK"),
            ((op("update", note_id=key, patch=dict(lyric="a"), phoneme_policy="rebind"),), "PHONEME_REBIND_REQUIRED"),
        ]:
            self.assertEqual(ScoreEditEngine.preview(self.data, "svp", EditPlan(ops)).conflicts[0].code, code)


if __name__ == "__main__":
    unittest.main()
