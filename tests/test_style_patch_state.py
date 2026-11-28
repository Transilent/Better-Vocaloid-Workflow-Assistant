"""Canonical style files, legacy library reads, and shared edit history."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from vwa.app.vwa_paths import native_path
from vwa.app.vwa_io import resilient_tempdir
from vwa.state.preset_store import PresetStore, example_documents
from vwa.state.undo_stack import AutoSave, UndoStack
from vwa.tuning.preset_documents import decode_document, encode_document
from vwa.tuning.style_authoring import make_structure_recipe, structure_draft
from vwa.tuning.style_patch import StylePatch


class ManualTimer:
    def __init__(self):
        self.timeout = self
        self.starts = 0

    def setSingleShot(self, value):
        self.once = value

    def setInterval(self, milliseconds):
        self.interval = milliseconds

    def connect(self, callback):
        self.fire = callback

    def start(self):
        self.starts += 1

    def stop(self):
        pass


class StylePatchStateTests(unittest.TestCase):
    def test_structural_pitch_round_trip(self):
        draft = structure_draft()
        draft['pitch']['onset']['cents'] = -45
        draft['pitch']['vibrato']['depth'] = 38
        document = make_structure_recipe('开头和长音', draft)
        patch = StylePatch.from_document(document)
        self.assertEqual(patch.attack_glide['onset']['cents'], -45)
        self.assertEqual(patch.long_vibrato['vibrato']['depth'], 38)
        self.assertEqual(StylePatch.from_dict(patch.to_dict()).to_document(), document)
        self.assertEqual(decode_document(encode_document(document, style_patch=True)), document)

    def test_preset_store_reads_old_bytes_and_writes_native_style(self):
        with resilient_tempdir(prefix='style-') as folder:
            root = Path(folder)
            store = PresetStore(root / 'user-presets')
            preparation, mixing, _, style = example_documents()
            old = root / 'saved-style.json'
            raw = encode_document(style)
            old.write_bytes(raw)
            store.import_file(old, expected_revision=store.snapshot()['revision'])
            self.assertEqual(store.get_snapshot(style['id'], style['version'])['raw'], raw)
            new = deepcopy(style)
            new['id'] = 'user.example.native_style'
            for doc in (preparation, mixing, new):
                store.put_document(doc, expected_revision=store.snapshot()['revision'])
            files = list(store.root.rglob('*.vwastyle'))
            self.assertEqual(len(files), 1)
            self.assertEqual(json.loads(Path(native_path(files[0])).read_bytes())['schema_version'], 4)
            self.assertEqual(store.get_document(new['id'], new['version']), new)
            self.assertEqual(old.read_bytes(), raw)

    def test_undo_redo_and_debounced_autosave(self):
        stack, timer = UndoStack(2), ManualTimer()
        applied, writes = [], []
        autosave = AutoSave(timer, lambda: writes.append('saved'))
        stack.record('original')
        stack.record('first')
        self.assertTrue(stack.undo('second', applied.append))
        self.assertTrue(stack.redo('first', applied.append))
        stack.record('second')
        self.assertFalse(stack.can_redo)
        self.assertEqual(applied, ['first', 'second'])
        autosave.schedule()
        autosave.schedule()
        self.assertEqual((timer.starts, timer.interval, timer.once), (2, 1500, True))
        self.assertEqual(writes, [])
        timer.fire()
        self.assertTrue(autosave.flush())
        self.assertEqual(writes, ['saved'])


if __name__ == '__main__':
    unittest.main()
