"""Regression tests for older binary SVIP and the independent SVIP3 reader."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
import yaml

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))
from vwa.formats import project_convert_service as svc
from vwa.formats import project_convert_worker as worker


class XStudioFormatsTests(unittest.TestCase):
    def setUp(self):
        if not svc.export_runtime_available():
            self.skipTest('requires real LibreSVIP conversion runtime')
        tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        worker._bootstrap_libresvip()

    def test_binary_volume_and_breath_are_distinct_on_read_and_write(self):
        from libresvip.model.base import Note, ParamCurve, Params, Points, Project, SingingTrack, SongTempo, TimeSignature
        from libresvip.model.point import Point
        from libresvip.plugins.svip.msnrbf.svip_reader import SvipReader

        orig = self.root/'two-curves.svip'
        vol = [(1920, -55), (2160, 120)]
        breath = [(1920, 650), (2170, -390)]
        def curve(rows):
            return ParamCurve(points=Points(root=[Point(*row) for row in rows]))
        p = Project(version='SVIP6.0.0', song_tempo_list=[SongTempo()],
                    time_signature_list=[TimeSignature()], track_list=[SingingTrack(
                        title='Voice', note_list=[Note(start_pos=0, length=480,key_number=60,lyric='啦')],
                        edited_params=Params(volume=curve(vol),breath=curve(breath)))])
        writer = worker._get_converter('svip')
        writer.dump(orig, p, {'version':'6.0.0'})
        def inner(points):
            return list(points)[1:-1]
        parsed = writer.load(orig, {}).track_list[0].edited_params
        self.assertEqual(inner(parsed.volume.points.root), vol)
        self.assertEqual(inner(parsed.breath.points.root), breath)
        vol_only = writer.load(orig, {'import_breath':False}).track_list[0].edited_params
        self.assertEqual(inner(vol_only.volume.points.root), vol)
        self.assertFalse(vol_only.breath.points.root)
        receipt = svc.convert_project_file(orig,'svip',self.root/'roundtrip')
        with SvipReader() as reader:
            _, native = reader.read(Path(receipt['outputs'][0]['path']))
            voice = native.track_list.items[0]
            self.assertEqual(inner([(n.pos,n.value) for n in voice.edited_volume_line.nodes]),vol)
            self.assertEqual(inner([(n.pos,n.value) for n in voice.edited_breath_line.nodes]),breath)
        altered = p.model_copy(deep=True)
        altered.track_list[0].edited_params.breath = curve(vol)
        bad = self.root/'bad-write.svip'
        writer.dump(bad,altered,{})
        with self.assertRaisesRegex(ValueError,'音量或气息'):
            worker._verify_legacy_svip_channels(bad,p)

    def test_binary_svip_preserves_melisma_continuations_across_export_and_convert(self):
        import json
        from libresvip.model.base import Note, Project, SingingTrack, SongTempo, TimeSignature
        from libresvip.plugins.svip.msnrbf.svip_reader import SvipReader
        from vwa.formats import project_exports
        from vwa.formats.libresvip_compat import svip_continuation_marker
        from vwa.formats.project_io import library

        # 1. Continuation marker classifier
        for token in ('-', '－', '−', '—', '―', '–', 'ー', '+', '++', '+~', '+*', '+2', ' - '):
            self.assertEqual(svip_continuation_marker(token), '-', msg=f'token={token!r}')
        for token in ('你', '啦', 'a', 'hello', '', None):
            self.assertIsNone(svip_continuation_marker(token), msg=f'token={token!r}')

        # 2. Direct binary SVIP dump + readback via both worker converter and project_io.library()
        notes = [
            Note(start_pos=0, length=480, key_number=60, lyric='你'),
            Note(start_pos=480, length=480, key_number=62, lyric='-', pronunciation='-'),
            Note(start_pos=960, length=480, key_number=64, lyric='爱'),
            Note(start_pos=1440, length=480, key_number=65, lyric='+', pronunciation='ai'),
            Note(start_pos=1920, length=480, key_number=67, lyric='心'),
            Note(start_pos=2400, length=480, key_number=69, lyric='+~'),
            Note(start_pos=2880, length=480, key_number=67, lyric='梦'),
            Note(start_pos=3360, length=480, key_number=64, lyric='ー'),
        ]
        proj = Project(
            version='SVIP6.0.0',
            song_tempo_list=[SongTempo(position=0, bpm=120.0)],
            time_signature_list=[TimeSignature(bar_index=0, numerator=4, denominator=4)],
            track_list=[SingingTrack(title='Lead', note_list=notes)],
        )
        direct_svip = self.root / 'direct-melisma.svip'
        converters, _, _, _ = library()
        converters['svip'].dump(direct_svip, proj, {'version': '6.0.0'})
        with SvipReader() as reader:
            _, native = reader.read(direct_svip)
            xs_notes = native.track_list.items[0].note_list.buf.items
        self.assertEqual([n.lyric for n in xs_notes], ['你', '-', '爱', '-', '心', '-', '梦', '-'])
        self.assertEqual([n.pronouncing for n in xs_notes if n.lyric == '-'], ['', '', '', ''])

        # 3. Project Convert: OpenUtau .ustx (+ / +~ / +*) -> .svip
        ustx_src = self.root / 'openutau-melisma.ustx'
        ustx_doc = {
            'name': 'melisma',
            'ustx_version': '0.6',
            'bpm': 120.0,
            'beat_per_bar': 4,
            'beat_unit': 4,
            'resolution': 480,
            'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
            'tempos': [{'position': 0, 'bpm': 120.0}],
            'tracks': [{'phonemizer': 'OpenUtau.Core.DefaultPhonemizer', 'mute': False, 'solo': False, 'volume': 0}],
            'voice_parts': [{
                'name': 'Lead',
                'track_no': 0,
                'position': 0,
                'notes': [
                    {'position': 0, 'duration': 480, 'tone': 60, 'lyric': '花'},
                    {'position': 480, 'duration': 480, 'tone': 62, 'lyric': '+'},
                    {'position': 960, 'duration': 480, 'tone': 64, 'lyric': '开'},
                    {'position': 1440, 'duration': 480, 'tone': 65, 'lyric': '+~'},
                    {'position': 1920, 'duration': 480, 'tone': 67, 'lyric': '落'},
                    {'position': 2400, 'duration': 480, 'tone': 64, 'lyric': '+*'},
                ],
                'curves': [],
            }],
            'wave_parts': [],
        }
        ustx_src.write_text(yaml.safe_dump(ustx_doc, allow_unicode=True, sort_keys=False), encoding='utf-8')
        converted = svc.convert_project_file(ustx_src, 'svip', self.root / 'from-ustx')
        with SvipReader() as reader:
            _, native = reader.read(Path(converted['outputs'][0]['path']))
            xs_notes = native.track_list.items[0].note_list.buf.items
        self.assertEqual([n.lyric for n in xs_notes], ['花', '-', '开', '-', '落', '-'])
        self.assertNotIn('啦', [n.lyric for n in xs_notes])

        # 4. Preparation export_projects(): Chinese job -> exports/voices.svip
        job = self.root / 'prep-job'
        (job / 'midi').mkdir(parents=True)
        (job / 'audio').mkdir(parents=True)
        (job / 'midi/vocals.ustx').write_text(
            yaml.safe_dump(ustx_doc, allow_unicode=True, sort_keys=False), encoding='utf-8'
        )
        (job / 'midi/report.json').write_text(json.dumps({}), encoding='utf-8')
        req = {
            'language': 'zh',
            'voice_mode': 'single',
            'project_formats': ['svip'],
            'export_pitch': False,
            'include_instrumental': False,
            'expression_tier': 'notes_only',
            'stabilize_pitch_intonation': True,
        }
        report = project_exports.export_projects(job, req)
        exported_svip = job / report['outputs'][0]['file']
        with SvipReader() as reader:
            _, native = reader.read(exported_svip)
            xs_notes = native.track_list.items[0].note_list.buf.items
        self.assertEqual([n.lyric for n in xs_notes], ['花', '-', '开', '-', '落', '-'])
        self.assertEqual([n.pronouncing for n in xs_notes if n.lyric == '-'], ['', '', ''])

        # 5. Readback guard catches a corrupted slur degraded to '啦'
        corrupted = proj.model_copy(deep=True)
        corrupted.track_list[0].note_list[1].lyric = '啦'
        bad_slur = self.root / 'bad-slur.svip'
        worker._get_converter('svip').dump(bad_slur, corrupted, {'version': '6.0.0'})
        with self.assertRaisesRegex(ValueError, '连音歌词'):
            worker._verify_legacy_svip_channels(bad_slur, proj)

    def _write_svip3(self):
        from protobuf.wkt import Any
        from libresvip.plugins.svip3.model import (Svip3BeatSize,Svip3LineParamNode,Svip3Note,Svip3Project,
            Svip3SingingPattern,Svip3SingingTrack,Svip3SongBeat,Svip3SongTempo)
        def note(s,key,text='唱'):
            return Svip3Note(start_pos=s,width_pos=240,key_index=key,lyric=text)
        def voice(*parts):
            return Any(type_url='type.googleapis.com/xstudio.proto.SingingTrack',
                       value=Svip3SingingTrack(name='Voice',volume=0,pan=0,
                                               pattern_list=list(parts)).to_binary())
        t0 = voice(Svip3SingingPattern(real_pos=-480,play_pos=480,play_dur=1200,
             note_list=[note(0,50), note(480,60), note(720,61,'-'), note(960,62)],
             edited_volume_line=[Svip3LineParamNode(pos=480,value=0.5)],
             edited_ap_coef_line=[Svip3LineParamNode(pos=480,value=0.2)]),
             Svip3SingingPattern(real_pos=2000,play_pos=0,play_dur=480,is_mute=True,
                                 note_list=[note(0,63)]))
        p = Svip3Project(version='3.0.3',duration=3840,
                        beat_list=[Svip3SongBeat(pos=0,beat_size=Svip3BeatSize(numerator=3,denominator=4))],
                        tempo_list=[Svip3SongTempo(pos=0,tempo=10000),Svip3SongTempo(pos=480,tempo=15000)],
                        track_list=[t0])
        src=self.root/'source.svip3'
        src.write_bytes(p.to_binary()+bytes.fromhex('c00609'))  # Future optional top-level field.
        return src

    def test_svip3_ignores_future_fields_and_filters_rests_and_muted_clip(self):
        s = self._write_svip3()
        raw = s.read_bytes()
        self.assertEqual(svc.detect_format(s),'svip3')
        self.assertIn('*.svip3',svc.catalog()['openFileFilter'])
        self.assertNotIn('svip3',[x['id'] for x in svc.catalog()['outputExtendedFormats']])
        info=svc.inspect_project_file(s)
        self.assertEqual((info['formatVersion'],info['totalNotes'],info['meterSummary']),('3.0.3',2,'3/4'))
        self.assertEqual([info['svip3Profile'][0][x] for x in ('rests','trimmed','muted')],[1,1,1])
        # Wave U3 (PF-5): SVIP3 converts to any writable target (including svp) with advisory warning.
        svp_res = svc.convert_project_file(s, 'svp', self.root / 'svp', inspection=info)
        self.assertTrue(Path(svp_res['outputs'][0]['path']).is_file())
        for fmt in ('ustx','mid'):
            result=svc.convert_project_file(s,fmt,self.root/fmt,inspection=info)
            out=result['outputs'][0]
            self.assertEqual(out['outputNotes'],2)
            self.assertEqual(out['validationLevel'],'note_count_and_timing')
            self.assertIn('休止 1，裁剪范围外 1，静音片段 1', ' '.join(result['warnings']))
            if fmt=='ustx':
                d=yaml.safe_load(Path(out['path']).read_text(encoding='utf-8-sig'))
                self.assertEqual([(n['position'],n['tone']) for n in d['voice_parts'][0]['notes']],[(0,60),(480,62)])
                self.assertEqual([t['position'] for t in d['tempos']],[0,480])
        self.assertEqual(s.read_bytes(),raw)

    def test_rejects_renamed_legacy_and_stale_svip3(self):
        s=self._write_svip3()
        info=svc.inspect_project_file(s)
        s.write_bytes(b'SVIP6.0.0')
        with self.assertRaisesRegex(ValueError,'有效的 X Studio 3 工程'):
            svc.inspect_project_file(s)
        # Wave U3 (PF-5): convert re-reads source on change and rejects corrupt SVIP3 bytes directly.
        with self.assertRaisesRegex(ValueError, '有效的 X Studio 3 工程'):
            svc.convert_project_file(s, 'mid', inspection=info)


if __name__ == '__main__':
    unittest.main()
