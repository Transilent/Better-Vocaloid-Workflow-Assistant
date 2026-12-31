"""Interchange schema and isolated experimental draft tests."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tests.test_delivery_handoff import song
from vwa.delivery import handoff, handoff_jianying as jy


class TimelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mix, self.ir = song(self.root)

    def test_timeline(self):
        cover = self.root / 'art.png'
        cover.write_bytes(b'png')

        def overlay(stage, text, **options):
            name = 'overlays/Lyrics-4444.mov'
            (stage / 'overlays').mkdir()
            (stage / name).write_bytes(b'mov')
            return dict(path=name, preset='prores_4444', audio=False, alpha_mode='straight')

        with patch.object(handoff, 'render_alpha_overlay', overlay):
            pack = handoff.build_handoff_pack(self.root, mix_audio_path=self.mix, ir=self.ir,
                                              include_stems=True, cover_path=cover, alpha_preset='prores_4444',
                                              stems=dict.fromkeys(('vocals', 'backing', 'instrumental'), self.mix))
        manifest = json.loads((pack / 'manifest.json').read_bytes())
        self.assertEqual(manifest['alpha']['alpha_mode'], 'straight')
        timeline = json.loads((pack / 'timeline/Song.otio').read_bytes())
        self.assertEqual(timeline['OTIO_SCHEMA'], 'Timeline.1')
        stack = timeline['tracks']
        self.assertEqual([t['name'] for t in stack['children']], ['V1', 'V2', 'A1', 'A2', 'A3', 'A4'])
        for index, track in enumerate(stack['children']):
            self.assertEqual(track['metadata']['muted'], index >= 3)
            item = track['children'][0]
            ref = item['media_references'][item['active_media_reference_key']]
            self.assertEqual(ref['OTIO_SCHEMA'], 'ExternalReference.1')
            self.assertTrue(ref['target_url'].startswith('../'))
            self.assertTrue((pack / 'timeline' / ref['target_url']).is_file())
        self.assertEqual({m['color'] for m in stack['markers']}, {'GREEN', 'BLUE', 'RED'})
        for marker in stack['markers']:
            self.assertEqual(marker['OTIO_SCHEMA'], 'Marker.2')
            self.assertEqual(marker['marked_range']['start_time']['OTIO_SCHEMA'], 'RationalTime.1')

    def test_absent(self):
        with patch.object(jy, '_adapter', side_effect=ImportError):
            self.assertFalse(jy.jianying_adapter_status()['available'])
            pack = handoff.build_handoff_pack(self.root, mix_audio_path=self.mix, ir=self.ir,
                                              include_jianying_draft=True, include_ae=False, include_otio=False)
        self.assertFalse((pack / 'jianying').exists())
        self.assertFalse((pack / 'timeline').exists())
        self.assertFalse((pack / 'after-effects').exists())
        self.assertIn('pv_jianying', str(json.loads((pack / 'manifest.json').read_bytes())['warnings']))

    def test_draft(self):
        module = MagicMock(__version__='test')
        script = MagicMock()

        def folder(path):
            def create(name, *args, **kwargs):
                target = Path(path) / name
                target.mkdir()
                content = dict(path=str(self.mix), tracks=[dict(type=k, segments=[1]) for k in ('audio', 'text')])
                (target / 'draft_content.json').write_text(json.dumps(content))
                return script
            return MagicMock(create_draft=create)

        module.DraftFolder.side_effect = folder
        warnings = []
        opts = dict(master_audio=self.mix, srt_path=self.root / 'Song.lrc', cover_path=None,
                    title='../song', duration_seconds=8, warnings=warnings)
        with patch.object(jy, '_adapter', return_value=module):
            draft = jy.build_jianying_draft(self.root, **opts)
            self.assertEqual(draft['version'], 'test')
            path = self.root / draft['path'] / 'draft_content.json'
            self.assertEqual(json.loads(path.read_bytes())['path'], '../../Song.wav')
            self.assertIsNone(jy.build_jianying_draft(self.root, **opts))
            self.assertTrue(path.is_file())
        script.import_srt.assert_called_once()
        script.save.assert_called_once()


if __name__ == '__main__':
    unittest.main()
