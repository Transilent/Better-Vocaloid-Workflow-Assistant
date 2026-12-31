"""The generated script must be a portable ES3 program with inert song data."""
import json
from pathlib import Path
import tempfile
import unittest

from tests.test_delivery_handoff import song
from vwa.delivery.handoff import build_handoff_pack
from vwa.formats.lyrics_io import Cue


class AeTests(unittest.TestCase):
    def test_script(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            mix, ir = song(root)
            text = '歌词 "}; alert(1); //\n\\\u2028\u2029'
            ir.lyrics[0].text = text
            pack = build_handoff_pack(root, mix_audio_path=mix, ir=ir, include_stems=True,
                                      stems={'vocals': mix}, translation_cues=[Cue(0, 2, 'English')])
            folder = pack.rename(root / '新 路径') / 'after-effects'
            data = json.loads((folder / 'Composition.json').read_bytes())
            jsx = (folder / 'BuildComposition.jsx').read_text('utf-8-sig')
            self.assertNotRegex(jsx, r'\b(?:const|let)\b|=>|\beval\s*\(|\x60|[\u2028\u2029]')
            literal = jsx.split('var VWA_COMPOSITION = ', 1)[1].split(';\n    var d =', 1)[0]
            self.assertEqual(json.loads(literal), data)
            self.assertEqual(data['schema'], 'vwa.ae_composition/v1')
            self.assertEqual(data['lyrics'][0]['text'], text)
            self.assertEqual(data['lyrics'][0]['translation'], 'English')
            self.assertEqual(data['lyrics'][0]['tokens'][1]['start'], 1)
            self.assertTrue(data['stems'][0]['muted'])
            self.assertTrue((folder / data['master']).is_file())
            self.assertTrue((folder / data['stems'][0]['path']).is_file())
            for part in ('File($.fileName).parent', 'audioEnabled = false', 'app.beginUndoGroup',
                         'finally { app.endUndoGroup()', 'comp.markerProperty', 'ADBE Marker', 'layers.addText'):
                self.assertIn(part, jsx)


if __name__ == '__main__':
    unittest.main()
