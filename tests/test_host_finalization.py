"""Unit regressions for WS-6.2 finalize_host_project host readiness & portable packaging."""
from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]


def _write_wav(path: Path, *, amplitude: float = 0.25, duration_s: float = 0.5, sr: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(sr * duration_s)
    frames = bytearray()
    for i in range(n):
        sample = int(max(-1.0, min(1.0, amplitude * math.sin(2.0 * math.pi * 440.0 * i / sr))) * 32767)
        frames.extend(struct.pack('<h', sample))
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))
    return path


def _minimal_vsqx(singer_name: str = 'Tianyi_CHN', wav_ref: str = 'instrumental.wav') -> str:
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<vsq4 xmlns="http://www.yamaha.co.jp/vocaloid/schema/vsq4/">
  <vender><![CDATA[Yamaha corporation]]></vender>
  <version><![CDATA[4.0.0.3]]></version>
  <vVoiceTable>
    <vVoice>
      <bs>4</bs><pc>0</pc><id><![CDATA[BETDB8W6KWZPYEB9]]></id><name><![CDATA[{singer_name}]]></name>
      <vPrm><bre>0</bre><bri>0</bri><cle>0</cle><gen>0</gen><ope>0</ope></vPrm>
    </vVoice>
  </vVoiceTable>
  <mixer><masterUnit><oDev>0</oDev><rLvl>0</rLvl><vol>0</vol></masterUnit></mixer>
  <masterTrack>
    <seqName><![CDATA[Test]]></seqName><seqComment><![CDATA[]]></seqComment>
    <resolution>480</resolution><preMeasure>1</preMeasure>
    <timeSig><m>0</m><nu>4</nu><de>4</de></timeSig>
    <tempo><t>0</t><v>12000</v></tempo>
  </masterTrack>
  <vsTrack>
    <tNo>0</tNo><name><![CDATA[Lead Vocal]]></name><comment><![CDATA[]]></comment>
    <vsPart>
      <t>1920</t><playTime>1920</playTime><name><![CDATA[Part]]></name><comment><![CDATA[]]></comment>
      <sPlug><id><![CDATA[ACA9C502-A04B-42b5-B2EB-5CEA36D16FCE]]></id><name><![CDATA[VOCALOID2 Compatible Style]]></name><version><![CDATA[3.0.0.1]]></version></sPlug>
      <pStyle><v id="accent">50</v><v id="bendDep">8</v><v id="bendLen">0</v><v id="decay">50</v><v id="fallPort">0</v><v id="opening">127</v><v id="risePort">0</v></pStyle>
      <singer><t>0</t><bs>4</bs><pc>0</pc></singer>
      <note><t>0</t><dur>480</dur><n>60</n><v>64</v><y><![CDATA[wo]]></y><p><![CDATA[w o]]></p></note>
      <note><t>480</t><dur>480</dur><n>62</n><v>64</v><y><![CDATA[ni]]></y><p><![CDATA[n i]]></p></note>
    </vsPart>
  </vsTrack>
  <monoTrack></monoTrack>
  <stTrack>
    <wavPart><t>1920</t><playTime>1920</playTime><name><![CDATA[Inst]]></name><comment><![CDATA[]]></comment><fs>44100</fs><rs>16</rs><nCh>2</nCh><filePath><![CDATA[{wav_ref}]]></filePath></wavPart>
  </stTrack>
  <aux><id><![CDATA[AUX_VST_HOST_CHUNK_INFO]]></id><content><![CDATA[VlNDSwAAAAADAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=]]></content></aux>
</vsq4>'''


def _minimal_ustx(singer: str = '', wav_ref: str = '') -> str:
    wave_block = ''
    if wav_ref:
        wave_block = (
            'wave_parts:\n'
            '- name: Instrumental\n'
            '  comment: ""\n'
            '  track_no: 1\n'
            '  position: 0\n'
            f'  relative_path: {json.dumps(wav_ref)}\n'
            '  file_duration_ms: 500.0\n'
            '  skip_ms: 0\n'
            '  trim_ms: 0\n'
        )
    else:
        wave_block = 'wave_parts: []\n'
    return (
        'name: Test\ncomment: ""\noutput_dir: Vocal\ncache_dir: UCache\n'
        'ustx_version: "0.6"\nresolution: 480\nbpm: 120\n'
        'time_signatures:\n- bar_position: 0\n  beat_per_bar: 4\n  beat_unit: 4\n'
        'tempos:\n- position: 0\n  bpm: 120\n'
        'expressions:\n  dyn:\n    name: dynamics\n    abbr: dyn\n    type: Curve\n    min: -240\n    max: 120\n    default_value: 0\n'
        'tracks:\n'
        f'- singer: "{singer}"\n  phonemizer: OpenUtau.Core.DefaultPhonemizer\n  track_name: Lead\n  track_color: Blue\n  mute: false\n  solo: false\n  volume: 0\n  pan: 0\n'
        '- singer: ""\n  phonemizer: ""\n  track_name: Instrumental\n  track_color: Green\n  mute: false\n  solo: false\n  volume: 0\n  pan: 0\n'
        'voice_parts:\n'
        '- name: Part\n  comment: ""\n  track_no: 0\n  position: 0\n  notes:\n'
        '  - position: 0\n    duration: 480\n    tone: 60\n    lyric: wo\n'
        '  - position: 480\n    duration: 480\n    tone: 62\n    lyric: ni\n'
        '  curves: []\n'
        + wave_block
    )


class WaveFourHostFinalizerTests(unittest.TestCase):
    def setUp(self):
        from tests.factories import pinyin_svp_dict as _pinyin_svp_dict
        from vwa.mcp import server
        from vwa.state.project_state import update_project

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.job = self.root / 'jobs/song'
        update_project(self.job, {'title': 'Wave 4'})
        self.exchange = self.root / 'exchange'
        self.exchange.mkdir()
        self.scope = server.Scope(self.exchange, self.job.parent)
        self.data = _pinyin_svp_dict()
        self.svp_path = self.job / 'exports/voices.svp'
        self.svp_path.parent.mkdir(parents=True, exist_ok=True)

    def _call(self, **args):
        from vwa.mcp.server import song_ops
        return song_ops(self.scope, action='finalize_host_project', project='song', args=args)

    def test_svp_honest_gate_then_portable_package_turns_green(self):
        # 1) Unbound voicebank + silent instrumental -> dry_run honestly reports host_ready=False
        _write_wav(self.job / 'audio/silent.wav', amplitude=0.0)
        real_wav = _write_wav(self.exchange / 'real_inst.wav', amplitude=0.25)
        self.data['tracks'][0]['mainRef']['database']['name'] = ''
        self.data['tracks'].append({
            'name': 'Instrumental', 'mainGroup': {'name': 'main', 'uuid': 'inst-1', 'parameters': {}, 'notes': []},
            'mainRef': {'groupID': '', 'blickOffset': 0, 'pitchOffset': 0, 'isInstrumental': True,
                        'audio': {'filename': '../audio/silent.wav', 'duration': 0.5},
                        'database': {'name': '', 'language': '', 'phoneset': '', 'backendType': ''}},
            'groups': [],
        })
        self.svp_path.write_text(json.dumps(self.data), encoding='utf-8')

        dry = self._call(source='exports/voices.svp', dry_run=True)
        self.assertFalse(dry['host_ready'])
        self.assertEqual(dry['song_revision'], 0)
        self.assertEqual(len(dry['missing_bindings']), 1)
        self.assertEqual(dry['missing_bindings'][0]['reason'], 'unbound')
        self.assertEqual(len(dry['broken_audio_refs']), 1)
        self.assertEqual(dry['broken_audio_refs'][0]['reason'], 'silent_audio')

        # 2) Bind explicit voicebank + attach real backing audio + portable package_dir -> host_ready=True
        pkg = self._call(
            source='exports/voices.svp',
            voicebank_name='诗岸',
            backing_audio=str(real_wav),
            package_dir='exports/host_pack',
            command_id='fin-svp-1',
        )
        self.assertTrue(pkg['host_ready'], pkg)
        self.assertEqual(pkg['blockers'], [])
        self.assertEqual(pkg['song_revision'], 1)
        out_svp = Path(pkg['file'])
        self.assertTrue(out_svp.is_file())
        self.assertTrue(Path(pkg['manifest_path']).is_file())
        self.assertTrue((out_svp.parent / 'audio/real_inst.wav').is_file())
        parsed = json.loads(out_svp.read_text(encoding='utf-8').rstrip('\x00'))
        self.assertEqual(parsed['tracks'][0]['mainRef']['database']['name'], '诗岸')
        self.assertEqual(parsed['tracks'][1]['mainRef']['audio']['filename'], 'audio/real_inst.wav')
        # Re-checking the finalized SVP with dry_run is also green!
        recheck = self._call(source=str(out_svp), dry_run=True)
        self.assertTrue(recheck['host_ready'], recheck)

    def test_svp_strips_silent_instrumental_and_blocks_dense_curves_and_high_reviews(self):
        _write_wav(self.job / 'audio/silent.wav', amplitude=0.0)
        self.data['tracks'][0]['mainRef']['database']['name'] = 'Asterian'
        self.data['tracks'][0]['mainGroup']['parameters']['pitchDelta'] = {
            'mode': 'linear',
            'points': [x for i in range(400) for x in (i * 10000000, float(i % 20))],
        }
        self.data['tracks'].append({
            'name': 'Instrumental', 'mainGroup': {'name': 'main', 'uuid': 'inst-2', 'parameters': {}, 'notes': []},
            'mainRef': {'groupID': '', 'blickOffset': 0, 'pitchOffset': 0, 'isInstrumental': True,
                        'audio': {'filename': '../audio/silent.wav', 'duration': 0.5},
                        'database': {'name': '', 'language': '', 'phoneset': '', 'backendType': ''}},
            'groups': [],
        })
        self.svp_path.write_text(json.dumps(self.data), encoding='utf-8')
        (self.job / 'exports/report.json').write_text(json.dumps({
            'review_items': [
                {'severity': 'high', 'reason': 'pitch jump'},
                {'severity': 'low', 'reason': 'minor'},
            ]
        }), encoding='utf-8')

        res = self._call(source='exports/voices.svp', output='exports/stripped.svp', strip_silent_audio=True)
        self.assertFalse(res['host_ready'])
        self.assertFalse(res['curve_density_ok'])
        self.assertEqual(res['unresolved_high_reviews'], 1)
        codes = {b['code'] for b in res['blockers']}
        warning_codes = {w['code'] for w in res['warnings']}
        # Wave T3 (B7): dense curves are downgraded from blockers to advisory warnings.
        self.assertNotIn('DENSE_CURVES', codes)
        self.assertIn('DENSE_CURVES', warning_codes)
        self.assertIn('UNRESOLVED_HIGH_REVIEWS', codes)
        self.assertEqual(len(res['stripped_tracks']), 1)
        parsed = json.loads(Path(res['file']).read_text(encoding='utf-8').rstrip('\x00'))
        self.assertEqual(len(parsed['tracks']), 1)

    def test_vsqx_placeholder_flagged_until_confirmed_and_packaged(self):
        vsqx_path = self.job / 'exports/voices.vsqx'
        vsqx_path.write_text(_minimal_vsqx('Tianyi_CHN', 'instrumental.wav'), encoding='utf-8')
        _write_wav(self.job / 'exports/voices.wavparts/instrumental.wav', amplitude=0.2)

        dry = self._call(source='exports/voices.vsqx', dry_run=True)
        # Wave T3 (B7): default placeholder voicebanks are advisory warnings, not blockers.
        self.assertTrue(dry['host_ready'])
        self.assertEqual(dry['missing_bindings'][0]['reason'], 'default_placeholder')
        self.assertIn('MISSING_VOICEBANK_BINDING', {w['code'] for w in dry['warnings']})

        res = self._call(
            source='exports/voices.vsqx',
            voicebank_name='Luo_Tianyi_V4',
            package_dir='exports/vsqx_pack',
            command_id='fin-vsqx-1',
        )
        self.assertTrue(res['host_ready'], res)
        out_vsqx = Path(res['file'])
        self.assertIn('Luo_Tianyi_V4', out_vsqx.read_text(encoding='utf-8'))
        self.assertTrue((out_vsqx.parent / f'{out_vsqx.stem}.wavparts/instrumental.wav').is_file())

    def test_ustx_absolute_audio_and_unbound_singer_fixed_by_package(self):
        real_wav = _write_wav(self.exchange / 'bgm.wav', amplitude=0.2)
        ustx_path = self.job / 'exports/voices.ustx'
        ustx_path.write_text(_minimal_ustx(singer='', wav_ref=str(real_wav)), encoding='utf-8')

        dry = self._call(source='exports/voices.ustx', dry_run=True)
        self.assertFalse(dry['host_ready'])
        self.assertEqual(dry['missing_bindings'][0]['reason'], 'unbound')
        self.assertEqual(dry['broken_audio_refs'][0]['reason'], 'absolute_path')

        res = self._call(
            source='exports/voices.ustx',
            voicebank_name='DiffSinger-ZH',
            package_dir='exports/ustx_pack',
            command_id='fin-ustx-1',
        )
        self.assertTrue(res['host_ready'], res)
        out_ustx = Path(res['file'])
        text = out_ustx.read_text(encoding='utf-8')
        self.assertIn('DiffSinger-ZH', text)
        self.assertIn('audio/bgm.wav', text)
        self.assertTrue((out_ustx.parent / 'audio/bgm.wav').is_file())

    def test_sandbox_rejects_escaping_backing_audio_and_package_dir(self):
        from vwa.mcp import server
        self.svp_path.write_text(json.dumps(self.data), encoding='utf-8')
        for bad in (dict(backing_audio='../outside.wav'), dict(package_dir='../outside_dir')):
            res = server.invoke(self.scope, {
                'name': 'song_ops',
                'arguments': {'project': 'song', 'action': 'finalize_host_project',
                              'args': dict(source='exports/voices.svp', **bad)},
            })
            self.assertTrue(res['isError'], res)
            self.assertEqual(res['structuredContent']['code'], 'invalid_input')

    def test_midi_report_high_reviews_and_exchange_bare_name_and_cross_tree_roots(self):
        from vwa import resolve_layout_roots
        from vwa.mcp import server

        # 1) Bare filename in exchange_root resolves cleanly for backing_audio without needing absolute path
        _write_wav(self.exchange / 'bare_inst.wav', amplitude=0.25)
        self.svp_path.write_text(json.dumps(self.data), encoding='utf-8')
        midi_dir = self.job / 'midi'
        midi_dir.mkdir(parents=True, exist_ok=True)
        (midi_dir / 'report.json').write_text(json.dumps({
            'review_items': [{'id': 'lead:1', 'start': 1.0, 'severity': 'high', 'reason': 'pitch jump'}]
        }), encoding='utf-8')

        res = self._call(
            source='exports/voices.svp',
            voicebank_name='诗岸',
            backing_audio='bare_inst.wav',
            package_dir='exports/bare_pack',
        )
        self.assertFalse(res['host_ready'])
        self.assertEqual(res['unresolved_high_reviews'], 1)
        self.assertEqual(res['broken_audio_refs'], [])
        self.assertTrue((Path(res['file']).parent / 'audio/bare_inst.wav').is_file())

        # 2) describe_capabilities exposes built_in_styles
        caps = server.song_ops(self.scope, action='describe_capabilities')
        self.assertIn('gentle', caps['built_in_styles'])

        # 3) Cross-tree VWA_DESKTOP_ROOT binds components_root & data_root to desktop when source lacks bundled Python
        src_tree = self.root / 'src_checkout'
        desk_tree = self.root / 'desktop_install'
        (src_tree / 'dependencies').mkdir(parents=True)
        (desk_tree / 'runtime/python').mkdir(parents=True)
        (desk_tree / 'runtime/python/python.exe').touch()
        roots = resolve_layout_roots(src_tree, env={'VWA_DESKTOP_ROOT': str(desk_tree)})
        self.assertEqual(roots.components_root, desk_tree.resolve())
        self.assertEqual(roots.data_root, desk_tree.resolve())

    def test_cross_host_conversion_uses_outputs_list_and_source_relative_audio(self):
        from unittest.mock import patch
        from vwa.formats import project_convert_service
        from vwa.state import mcp_runtime_tier

        _write_wav(self.job / 'audio/inst.wav', amplitude=0.25)
        self.svp_path.write_text(json.dumps(self.data), encoding='utf-8')

        def fake_convert(_src, target_fmt, out_dir):
            out = Path(out_dir) / f'converted.{target_fmt}'
            out.write_text(_minimal_ustx(singer='', wav_ref='../audio/inst.wav'), encoding='utf-8')
            return {'outputs': [{'path': str(out)}]}

        with patch.object(mcp_runtime_tier, 'require', return_value=None), \
                patch.object(project_convert_service, 'convert_project_file', side_effect=fake_convert):
            res = self._call(
                source='exports/voices.svp',
                target_host='ustx',
                voicebank_name='DiffSinger-ZH',
                package_dir='exports/xhost_pack',
                command_id='fin-xhost-1',
            )
        self.assertTrue(res['host_ready'], res)
        self.assertEqual(res['target_host'], 'ustx')
        self.assertEqual(res['broken_audio_refs'], [])
        self.assertTrue((Path(res['file']).parent / 'audio/inst.wav').is_file())
        manifest = json.loads(Path(res['manifest_path']).read_text(encoding='utf-8'))
        self.assertEqual(manifest['packaged_files'], res['packaged_files'])

    def test_high_reviews_clear_via_draft_resolution_and_live_score_remediation(self):
        self.data['tracks'][0]['mainRef']['database']['name'] = 'Asterian'
        self.svp_path.write_text(json.dumps(self.data), encoding='utf-8')
        midi_dir = self.job / 'midi'
        midi_dir.mkdir(parents=True, exist_ok=True)
        # Item 1: real report.json schema uses category='ghost_note' + Chinese reason
        # Item 2: pitch error with id 'r2' (will be resolved via tuning draft)
        (midi_dir / 'report.json').write_text(json.dumps({
            'review_items': [
                {'id': 'r1', 'start': 5.0, 'voice': 'lead', 'severity': 'high',
                 'category': 'ghost_note', 'reason': '短音符缺少有声支持'},
                {'id': 'r2', 'start': 0.5, 'voice': 'lead', 'note_pitch': 62, 'severity': 'high',
                 'category': 'octave_or_pitch', 'reason': '稳定音高与音符不一致'},
            ]
        }), encoding='utf-8')
        dry_before = self._call(source='exports/voices.svp', dry_run=True)
        self.assertEqual(dry_before['unresolved_high_reviews'], 1)
        tuning_dir = self.job / 'tuning'
        tuning_dir.mkdir(parents=True, exist_ok=True)
        (tuning_dir / 'draft.json').write_text(json.dumps({'review_resolved': ['r2']}), encoding='utf-8')
        dry_after = self._call(source='exports/voices.svp', dry_run=True)
        self.assertEqual(dry_after['unresolved_high_reviews'], 0)
        self.assertTrue(dry_after['host_ready'], dry_after)

    def test_dry_run_previews_patches_and_vsqx_backslash_multitrack_and_no_audio_overwrite(self):
        # 1) dry_run previews voicebank_name & backing_audio without touching disk
        real_wav = _write_wav(self.exchange / 'preview_inst.wav', amplitude=0.2)
        self.data['tracks'][0]['mainRef']['database']['name'] = ''
        self.svp_path.write_text(json.dumps(self.data), encoding='utf-8')
        dry = self._call(
            source='exports/voices.svp',
            voicebank_name='诗岸',
            backing_audio=str(real_wav),
            package_dir='exports/dry_pack',
            dry_run=True,
        )
        self.assertTrue(dry['host_ready'], dry)
        self.assertFalse((self.job / 'exports/dry_pack').exists())

        # 2) VSQX backslash in voicebank name does not crash re.sub & multi-voice dict binds each voice
        dual_vsqx = _minimal_vsqx('Tianyi_CHN', 'instrumental.wav').replace(
            '</vVoiceTable>',
            '<vVoice><bs>4</bs><pc>1</pc><id><![CDATA[B2]]></id><name><![CDATA[CYBER_DIVA]]></name></vVoice></vVoiceTable>',
        )
        vsqx_path = self.job / 'exports/dual.vsqx'
        vsqx_path.write_text(dual_vsqx, encoding='utf-8')
        _write_wav(self.job / 'exports/dual.wavparts/instrumental.wav', amplitude=0.2)
        res = self._call(
            source='exports/dual.vsqx',
            voicebank_name={'0': r'Luo\1_Tianyi', '1': 'Yanhe_V4'},
            package_dir='exports/vsqx_multi',
        )
        self.assertTrue(res['host_ready'], res)
        names = [v['voicebank'] for v in res['voicebanks']]
        self.assertEqual(names, [r'Luo\1_Tianyi', 'Yanhe_V4'])

        # 3) Existing different audio file in package_dir is not silently overwritten
        conflict_pack = self.job / 'exports/conflict_pack'
        _write_wav(conflict_pack / 'audio/preview_inst.wav', amplitude=0.5, duration_s=0.3)
        with self.assertRaises(FileExistsError):
            self._call(
                source='exports/voices.svp',
                voicebank_name='诗岸',
                backing_audio=str(real_wav),
                package_dir=str(conflict_pack),
            )


if __name__ == '__main__':
    unittest.main()
