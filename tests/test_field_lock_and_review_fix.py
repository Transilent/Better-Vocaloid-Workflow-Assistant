"""Regression tests for field-level lock semantics (Commit 1)."""

import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from tests.factories import structural_note_fixture as fixture
from vwa.formats.edit_bindings import extract_editable_score
from vwa.tuning import tuning_workflow as workflow
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.edit_policy import EditPolicy, explicit_lock_violated
from vwa.tuning.score_edit_engine import ScoreEditEngine
from vwa.tuning.tuning_timeline import ProjectNotes


class FieldLockSemanticsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_explicit_lock_matrix(self):
        self.assertTrue(explicit_lock_violated({'locked': True}, ['pitch']))
        self.assertTrue(explicit_lock_violated({'isLocked': True}, ['pitch']))

        # isProtected is a phoneme lock: blocks lyric/pronunciation/phonemes only (in modern mode).
        phoneme_lock = {'isProtected': True}
        self.assertFalse(explicit_lock_violated(phoneme_lock, ['pitch']))
        self.assertFalse(explicit_lock_violated(phoneme_lock, ['onset', 'duration']))
        self.assertFalse(explicit_lock_violated(phoneme_lock, (), structural=True, legacy_protection=False))
        self.assertTrue(explicit_lock_violated(phoneme_lock, ['lyric']))
        self.assertTrue(explicit_lock_violated(phoneme_lock, ['pronunciation']))
        self.assertTrue(explicit_lock_violated(phoneme_lock, (), structural=True, legacy_protection=True))

        # timingProtected blocks onset/duration/structural ops, never pitch-only edits.
        timing_lock = {'timingProtected': True}
        self.assertFalse(explicit_lock_violated(timing_lock, ['pitch']))
        self.assertFalse(explicit_lock_violated(timing_lock, ['lyric']))
        self.assertTrue(explicit_lock_violated(timing_lock, ['onset']))
        self.assertTrue(explicit_lock_violated(timing_lock, ['duration']))
        self.assertTrue(explicit_lock_violated(timing_lock, (), structural=True))

        # lockedFields blocks only matching fields.
        field_lock = {'lockedFields': ['pitch']}
        self.assertTrue(explicit_lock_violated(field_lock, ['pitch']))
        self.assertFalse(explicit_lock_violated(field_lock, ['lyric']))

    def test_vsqx_phoneme_lock_and_sctrl_allow_pitch_edit_and_export(self):
        for fmt in ('vsqx3', 'vsqx4'):
            with self.subTest(format=fmt):
                src = fixture(self.root / f'locked-{fmt}.vsqx', fmt, protected=True)
                src.write_text(
                    src.read_text('utf-8').replace('<note ', '<sCtrl><posTick>0</posTick></sCtrl><note ', 1)
                    if fmt == 'vsqx3'
                    else src.read_text('utf-8').replace('<note ', '<sCtrl><t>0</t></sCtrl><note ', 1),
                    encoding='utf-8',
                )
                project = ProjectNotes.load(src, allow_curve_edits=True)
                first_id = next(iter(project.notes))
                self.assertEqual(project.notes[first_id]['pitchReason'], '')
                self.assertTrue(project.notes[first_id]['timingReason'])
                self.assertTrue(project.notes[first_id]['lyricReason'])

                # ScoreEdits allows pitch-only update and round-trips to native XML.
                edits = project.score_editor.update(project.note_edits, first_id, {'pitch': 64})
                updated = project.with_note_edits(edits)
                self.assertEqual(updated.notes[first_id]['pitch'], 64)

                # ScoreEditEngine also allows pitch update while still blocking structural delete on timingProtected.
                data = workflow.read_project(src)
                key = next(iter(extract_editable_score(data, 'vsqx').notes))
                pitch_receipt = ScoreEditEngine.apply(
                    data, 'vsqx', EditPlan((EditOperation('update', dict(note_id=key, patch=dict(pitch=64))),))
                )
                self.assertTrue(pitch_receipt.ok, pitch_receipt.preview.conflicts)
                self.assertEqual(extract_editable_score(pitch_receipt.output_data, 'vsqx').notes[key].pitch_cents, 6400)

                del_receipt = ScoreEditEngine.preview(
                    data, 'vsqx', EditPlan((EditOperation('delete', dict(note_id=key)),))
                )
                self.assertFalse(del_receipt.ok)
                self.assertEqual(del_receipt.conflicts[0].code, 'EXPLICIT_LOCK')

                # Lyric edit remains protected by phoneme lock.
                lyric_receipt = ScoreEditEngine.preview(
                    data, 'vsqx', EditPlan((EditOperation('update', dict(note_id=key, patch=dict(lyric='b'))),))
                )
                self.assertFalse(lyric_receipt.ok)
                self.assertEqual(lyric_receipt.conflicts[0].code, 'EXPLICIT_LOCK')

                # Native export preserves phoneme lock while writing the updated pitch.
                dest = self.root / f'exported-{fmt}.vsqx'
                workflow.export_current_project(
                    src, project.sha256, {'note_edits': edits, 'allow_curve_edits': True}, dest, {}
                )
                reloaded = ProjectNotes.load(dest, allow_curve_edits=True)
                self.assertEqual(next(iter(reloaded.notes.values()))['pitch'], 64)

    def test_vpr_phoneme_lock_allows_pitch_while_hard_lock_blocks(self):
        src = fixture(self.root / 'locked.vpr', 'vpr', protected=True)
        project = ProjectNotes.load(src, allow_curve_edits=True)
        first_id = next(iter(project.notes))
        edits = project.score_editor.update(project.note_edits, first_id, {'pitch': 65})
        self.assertEqual(project.with_note_edits(edits).notes[first_id]['pitch'], 65)

        data = workflow.read_project(src)
        key = next(iter(extract_editable_score(data, 'vpr').notes))
        ok = ScoreEditEngine.apply(
            data, 'vpr', EditPlan((EditOperation('update', dict(note_id=key, patch=dict(pitch=65))),))
        )
        self.assertTrue(ok.ok, ok.preview.conflicts)

        # Hard lock (`locked=True`) blocks pitch too.
        hard = self.root / 'hard.vpr'
        with ZipFile(src) as archive:
            seq = json.loads(archive.read('Project/sequence.json').decode('utf-8'))
            extra = archive.read('Project/Additional/opaque.bin')
        seq['tracks'][0]['parts'][0]['notes'][0]['locked'] = True
        with ZipFile(hard, 'w') as archive:
            archive.writestr('Project/sequence.json', json.dumps(seq))
            archive.writestr('Project/Additional/opaque.bin', extra)
        hard_data = workflow.read_project(hard)
        hard_key = next(iter(extract_editable_score(hard_data, 'vpr').notes))
        blocked = ScoreEditEngine.preview(
            hard_data, 'vpr', EditPlan((EditOperation('update', dict(note_id=hard_key, patch=dict(pitch=65))),))
        )
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.conflicts[0].code, 'EXPLICIT_LOCK')
        self.assertEqual(EditPolicy().legacy_protection, False)


if __name__ == '__main__':
    unittest.main()
