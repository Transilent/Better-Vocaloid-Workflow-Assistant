"""Unit and real-material end-to-end tests for Stage 1 PV Creation (JIZURA bridge + Still-Image PV)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request

from vwa.app.component_catalog import audit_mirror_coverage
from vwa.delivery import jizura_studio, pv_lyrics, pv_still
from vwa.formats.conversion_registry import READABLE_FORMATS
from vwa.formats.lyrics_io import Cue


class Stage1PvTests(unittest.TestCase):
    def test_all_readable_score_and_subtitle_formats_are_registered(self):
        expected_exts = {ext for spec in READABLE_FORMATS for ext in spec.extensions}
        expected_exts.update({'.lrc', '.srt', '.vtt', '.csv'})
        self.assertTrue(expected_exts.issubset(pv_lyrics.ALL_LYRIC_SOURCE_EXTENSIONS))

    def test_multi_format_score_and_subtitle_lyric_extraction(self):
        with tempfile.TemporaryDirectory(prefix='vwa-pv-formats-', ignore_cleanup_errors=True) as tmp:
            tdir = Path(tmp)
            # 1. Subtitle formats: LRC, SRT, VTT, CSV
            (tdir / 'a.lrc').write_text('[00:01.00]夜风吹过\n[00:04.00]星光落海\n', encoding='utf-8')
            (tdir / 'b.srt').write_text(
                '1\n00:00:01,000 --> 00:00:03,000\n夜风吹过\n\n2\n00:00:04,000 --> 00:00:06,000\n星光落海\n',
                encoding='utf-8',
            )
            (tdir / 'c.vtt').write_text(
                'WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n夜风吹过\n\n00:00:04.000 --> 00:00:06.000\n星光落海\n',
                encoding='utf-8',
            )
            (tdir / 'd.csv').write_text('start,end,text\n1.0,3.0,夜风吹过\n4.0,6.0,星光落海\n', encoding='utf-8')
            for fname in ('a.lrc', 'b.srt', 'c.vtt', 'd.csv'):
                cues = pv_lyrics.load_timed_cues(tdir / fname)
                self.assertEqual(len(cues), 2, fname)
                self.assertEqual(cues[0].text, '夜风吹过', fname)

            # 2. Synthetic UFData (native core reader, works with zero external deps)
            uf = {
                'formatVersion': 1,
                'project': {
                    'name': 'demo',
                    'tracks': [{
                        'name': 'Lead',
                        'notes': [
                            {'key': 60, 'tickOn': 480, 'tickOff': 960, 'lyric': '你'},
                            {'key': 62, 'tickOn': 960, 'tickOff': 1440, 'lyric': '好'},
                            {'key': 64, 'tickOn': 4800, 'tickOff': 5280, 'lyric': '世'},
                            {'key': 65, 'tickOn': 5280, 'tickOff': 5760, 'lyric': '界'},
                        ],
                    }],
                    'timeSignatures': [{'measurePosition': 0, 'numerator': 4, 'denominator': 4}],
                    'tempos': [{'tickPosition': 0, 'bpm': 120.0}],
                    'measurePrefix': 0,
                },
            }
            uf_path = tdir / 'demo.ufdata'
            uf_path.write_text(json.dumps(uf, ensure_ascii=False), encoding='utf-8')
            uf_cues = pv_lyrics.load_timed_cues(uf_path)
            self.assertEqual([c.text for c in uf_cues], ['你好', '世界'])

            # 3. Real fixtures if present: SV1, SV2, USTX, VSQX, MIDI, MusicXML
            fixture_candidates = [
                Path(r'C:\vwa\work\fixtures\harness-e2e\convert_projects\w12_v135_sv1_compat.svp'),
                Path(r'C:\vwa\work\fixtures\harness-e2e\convert_projects\w12_v182_sv2_native.svp'),
                Path(r'C:\vwa\work\fixtures\harness-e2e\convert_projects\real_lead.ustx'),
                Path(r'C:\vwa\work\fixtures\harness-e2e\convert_projects\real_lead.vsqx'),
                Path(r'C:\vwa\work\fixtures\harness-e2e\convert_projects\real_lead.mid'),
                Path(r'C:\vwa\work\fixtures\harness-e2e\ja_lead\gt\sources\0000.musicxml'),
            ]
            native = pv_lyrics.NATIVE_INSPECT_FORMATS
            for fpath in fixture_candidates:
                if fpath.is_file() and pv_lyrics.EXTENSION_TO_FORMAT[fpath.suffix] in native:
                    fcues = pv_lyrics.load_timed_cues(fpath)
                    self.assertGreater(len(fcues), 0, f'No cues extracted from {fpath.name}')

            # 4. Extended LibreSVIP formats round-trip when export runtime is available
            from vwa.formats.project_io import library
            try:
                converters, Project, SingingTrack, _ = library()
            except FileNotFoundError:
                return
            for fpath in fixture_candidates:
                if fpath.is_file() and pv_lyrics.EXTENSION_TO_FORMAT[fpath.suffix] not in native:
                    fcues = pv_lyrics.load_timed_cues(fpath)
                    self.assertGreater(len(fcues), 0, f'No cues extracted from {fpath.name}')
            from libresvip.model.base import Note, SongTempo, TimeSignature
            proj = Project(
                song_tempo_list=[SongTempo(position=0, bpm=120.0)],
                time_signature_list=[TimeSignature(bar_index=0, numerator=4, denominator=4)],
                track_list=[
                    SingingTrack(
                        title='Lead',
                        note_list=[
                            Note(start_pos=480, length=480, key_number=60, lyric='你'),
                            Note(start_pos=960, length=480, key_number=62, lyric='好'),
                            Note(start_pos=4800, length=480, key_number=64, lyric='世'),
                            Note(start_pos=5280, length=480, key_number=65, lyric='界'),
                        ],
                    )
                ],
            )
            import zipfile
            for fmt, ext, dump_opts in (
                ('ust', '.ust', {'encoding': 'utf-8'}),
                ('ds', '.ds', {}),
                ('dspx', '.dspx', {}),
                ('ccs', '.ccs', {}),
                ('svip', '.svip', {}),
                ('vpr', '.vpr', {}),
                ('acep', '.acep', {}),
                ('musicxml', '.musicxml', {}),
            ):
                out_p = tdir / f'sample{ext}'
                converters[fmt]().dump(out_p, proj, dump_opts)
                cues = pv_lyrics.load_timed_cues(out_p)
                self.assertGreaterEqual(len(cues), 1, f'Failed to extract cues from {fmt}')
                joined = ''.join(c.text for c in cues)
                self.assertIn('你', joined, f'Missing lyric in {fmt}: {joined}')
            # Also verify Shift-JIS Japanese UST auto-detection
            jp_proj = Project(
                song_tempo_list=[SongTempo(position=0, bpm=120.0)],
                time_signature_list=[TimeSignature(bar_index=0, numerator=4, denominator=4)],
                track_list=[
                    SingingTrack(
                        title='Lead',
                        note_list=[
                            Note(start_pos=480, length=480, key_number=60, lyric='あ'),
                            Note(start_pos=960, length=480, key_number=62, lyric='い'),
                        ],
                    )
                ],
            )
            sjis_ust = tdir / 'jp_sjis.ust'
            converters['ust']().dump(sjis_ust, jp_proj, {'encoding': 'SHIFT_JIS'})
            sjis_cues = pv_lyrics.load_timed_cues(sjis_ust)
            self.assertIn('あ', ''.join(c.text for c in sjis_cues))
            # Also verify compressed .mxl container extraction
            mxl_path = tdir / 'sample.mxl'
            with zipfile.ZipFile(mxl_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(
                    'META-INF/container.xml',
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<container><rootfiles>'
                    '<rootfile full-path="score.musicxml" media-type="application/vnd.recordare.musicxml+xml"/>'
                    '</rootfiles></container>',
                )
                zf.writestr('score.musicxml', (tdir / 'sample.musicxml').read_bytes())
            mxl_cues = pv_lyrics.load_timed_cues(mxl_path)
            self.assertGreaterEqual(len(mxl_cues), 1)
            self.assertIn('你', ''.join(c.text for c in mxl_cues))

    def test_jizura_lrc_interlude_and_ass_rendering(self):
        cues = [
            Cue(5.2, 8.0, '夜风吹过窗台'),
            Cue(8.3, 11.1, '星光落入人海'),
            Cue(19.6, 23.0, '再次唱起这首歌'),
        ]
        lrc, interludes = pv_lyrics.render_jizura_lrc(cues, interlude_threshold_s=4.0)
        self.assertEqual(interludes, 2)
        self.assertIn('[00:00.00][interlude 5]', lrc)
        self.assertIn('[00:05.20]夜风吹过窗台', lrc)
        self.assertRegex(lrc, r'\[interlude [89]\]')
        self.assertIn('[00:19.60]再次唱起这首歌', lrc)

        ass_169 = pv_lyrics.render_ass(cues, width=1920, height=1080)
        self.assertIn('PlayResX: 1920', ass_169)
        self.assertIn('PlayResY: 1080', ass_169)
        self.assertIn('Dialogue: 0,0:00:05.20,0:00:08.00', ass_169)

        ass_916 = pv_lyrics.render_ass(cues, width=1080, height=1920)
        self.assertIn('PlayResX: 1080', ass_916)
        self.assertIn('PlayResY: 1920', ass_916)

        srt = '1\n00:00:01,250 --> 00:00:03,500\n你好世界\n\n2\n00:00:04,000 --> 00:00:06,200\nSecond line\n'
        parsed = pv_lyrics.parse_srt_vtt(srt)
        self.assertEqual(len(parsed), 2)
        self.assertAlmostEqual(parsed[0].start, 1.25, places=3)
        self.assertEqual(parsed[0].text, '你好世界')

    def test_catalog_covers_jizura_pv_with_pinned_modelscope_mirror(self):
        from vwa.app import component_operations
        report = audit_mirror_coverage()
        self.assertIn('jizura_pv', report['components'])
        self.assertTrue(report['components']['jizura_pv']['modelscope_covered'])
        self.assertIn('jizura_pv', component_operations.COMPONENT_IDS)

    def test_install_jizura_verify_and_component_lifecycle(self):
        import hashlib
        import zipfile
        from unittest.mock import patch
        from vwa.app import component_operations

        with tempfile.TemporaryDirectory(prefix='vwa-jizura-inst-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp).resolve()
            archive = root / 'mock-jizura.zip'
            with zipfile.ZipFile(archive, 'w') as zf:
                zf.writestr('zh-hans.html', '<html><body>zh</body></html>')
                zf.writestr('en.html', '<html><body>en</body></html>')
                zf.writestr('ja.html', '<html><body>ja</body></html>')
                zf.writestr('LICENSE', 'MIT')
                zf.writestr('VERSION', '0.14.0')
            blob = archive.read_bytes()
            sha = hashlib.sha256(blob).hexdigest()
            spec = {**jizura_studio.JIZURA_SPEC, 'bytes': len(blob), 'sha256': sha}

            def fake_download(item, folder, progress, check=None, source='auto', **_kw):
                out = Path(folder) / item['name']
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(blob)
                if callable(progress):
                    progress(len(blob), len(blob), '已下载模拟包')
                return out

            events = []
            owned = root / 'dependencies' / 'optional' / 'jizura'
            with patch.object(jizura_studio, 'JIZURA_SPEC', spec), \
                    patch.object(jizura_studio, 'COMPONENT', owned), \
                    patch.object(jizura_studio, 'download_optional_file', side_effect=fake_download), \
                    patch.object(component_operations, 'effective_components_root', return_value=root):
                st = jizura_studio.install_jizura(root=root, progress=events.append)
                self.assertTrue(st['ready'])
                self.assertEqual(st['version'], '0.14.0')
                self.assertTrue(any(ev.get('phase') == 'download' for ev in events))
                ver = jizura_studio.full_verify(root=root)
                self.assertTrue(ver['verified'], ver)
                self.assertEqual(ver['state'], 'verified')

                # Tampering with an extracted file must be caught by full_verify
                (owned / 'current' / 'zh-hans.html').write_text('corrupted', encoding='utf-8')
                bad = jizura_studio.full_verify(root=root)
                self.assertFalse(bad['verified'])
                self.assertEqual(bad['state'], 'corrupt')

                # Component operations reinstall + verify + uninstall roundtrip
                component_operations.install('jizura_pv', force=True, source='auto')
                ver2 = component_operations.verify('jizura_pv')
                self.assertTrue(ver2['verified'], ver2)
                component_operations.uninstall('jizura_pv')
                self.assertFalse(jizura_studio.jizura_status(root)['ready'])

    def test_jizura_bridge_server_offline_html_auth_and_save_callbacks(self):
        with tempfile.TemporaryDirectory(prefix='vwa-jizura-test-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            inst = root / 'jizura'
            inst.mkdir()
            sample_html = (
                '<!doctype html><html><head>'
                '<link rel="preconnect" href="https://fonts.googleapis.com">'
                '<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+JP" rel="stylesheet">'
                '</head><body><input id="fileLrc" type="file"><input id="audioFile" type="file"></body></html>'
            )
            (inst / 'zh-hans.html').write_text(sample_html, encoding='utf-8')
            (inst / 'en.html').write_text(sample_html, encoding='utf-8')
            (inst / 'ja.html').write_text(sample_html, encoding='utf-8')
            (inst / 'LICENSE').write_text('MIT', encoding='utf-8')

            audio_p = root / 'mix.wav'
            audio_p.write_bytes(b'RIFF0000WAVEfmt ')
            out_dir = root / 'delivery'
            saved_mp4: list[Path] = []
            saved_proj: list[Path] = []

            srv = jizura_studio.JizuraBridgeServer(
                install_dir=inst,
                session={
                    'title': '测试歌曲',
                    'default_stem': '测试歌曲-PV',
                    'aspect': '16:9',
                    'lang': 'zh-CN',
                    'audio_path': str(audio_p),
                    'lrc_text': '[00:01.00]第一句\n[00:04.00]第二句\n',
                    'cue_count': 2,
                    'output_dir': str(out_dir),
                },
                on_mp4_saved=saved_mp4.append,
                on_project_saved=saved_proj.append,
            )
            url = srv.start()
            try:
                # 1. Missing token is rejected with 403
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f'http://127.0.0.1:{srv.port}/api/manifest', timeout=5)
                self.assertEqual(ctx.exception.code, 403)

                # 2. Authenticated HTML strips Google Fonts and injects offline fonts + bridge
                html = urllib.request.urlopen(url, timeout=5).read().decode('utf-8')
                self.assertNotIn('fonts.googleapis.com', html)
                self.assertIn('vwa-offline-fonts', html)
                self.assertIn('vwa-bridge', html)

                # 3. Manifest & lyrics & audio endpoints
                base = f'http://127.0.0.1:{srv.port}'
                tok = srv.token
                manifest = json.loads(urllib.request.urlopen(f'{base}/api/manifest?token={tok}', timeout=5).read())
                self.assertTrue(manifest['has_audio'] and manifest['has_lyrics'])
                self.assertEqual(manifest['cue_count'], 2)
                lrc_body = urllib.request.urlopen(f'{base}/api/lyrics?token={tok}', timeout=5).read().decode('utf-8')
                self.assertIn('第一句', lrc_body)

                # 4. Save project & save MP4 callbacks write atomically and notify VWA
                req_p = urllib.request.Request(
                    f'{base}/api/save?token={tok}&kind=project&name=pv.jizura.json',
                    data=b'{"version": 1, "lyrics": "test", "seed": 42}',
                    method='POST',
                    headers={'Content-Type': 'application/json'},
                )
                resp_p = json.loads(urllib.request.urlopen(req_p, timeout=5).read())
                self.assertTrue(resp_p['ok'])
                self.assertEqual(len(saved_proj), 1)
                self.assertEqual(saved_proj[0].read_bytes(), b'{"version": 1, "lyrics": "test", "seed": 42}')

                req_m = urllib.request.Request(
                    f'{base}/api/save?token={tok}&kind=mp4&name=test-out.mp4',
                    data=b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 128,
                    method='POST',
                    headers={'Content-Type': 'video/mp4'},
                )
                resp_m = json.loads(urllib.request.urlopen(req_m, timeout=5).read())
                self.assertTrue(resp_m['ok'])
                self.assertEqual(len(saved_mp4), 1)
                self.assertTrue(saved_mp4[0].is_file())
            finally:
                srv.close()

    def test_real_material_still_pv_and_real_jizura_bundle_if_present(self):
        ffmpeg = Path(r'C:\vwa\workspace\preview\vwa\dependencies\ffmpeg\ffmpeg.exe')
        real_job = Path(r'C:\vwa\workspace\preview\vwa\jobs\BV1V61KzuEcc_20261205-152408-370603')
        real_cover = Path(r'C:\vwa\workspace\preview\vwa\assets\moonlight-background.png')
        real_jizura = Path(r'C:\vwa\workspace\preview\vwa\dependencies\optional\jizura\current')
        if not (ffmpeg.is_file() and real_job.is_dir() and real_cover.is_file()):
            self.skipTest('Real preview material not present')

        # 1. Auto-discover timed lyrics in real job AND explicitly parse real 364-note SVP
        cues, src = pv_lyrics.extract_song_cues(real_job)
        self.assertGreater(len(cues), 20)
        self.assertTrue(Path(src).is_file())
        svp_cues = pv_lyrics.load_timed_cues(real_job / 'exports' / 'voices.svp')
        self.assertGreater(len(svp_cues), 20)
        lrc_text, interludes = pv_lyrics.render_jizura_lrc(svp_cues)
        self.assertIn('[', lrc_text)
        ass_text = pv_lyrics.render_ass(svp_cues, width=1920, height=1080)
        ass_916 = pv_lyrics.render_ass(svp_cues, width=1080, height=1920)

        # 2. Slice first 6s of real audio and render REAL 1080p Still-Image PV with ASS + waveform!
        lead_wav = real_job / 'audio' / 'lead.wav'
        with tempfile.TemporaryDirectory(prefix='vwa-real-pv-', ignore_cleanup_errors=True) as tmp:
            tdir = Path(tmp)
            clip_wav = tdir / 'clip6s.wav'
            subprocess.check_call([
                str(ffmpeg), '-nostdin', '-v', 'error', '-y',
                '-i', str(lead_wav), '-t', '6', '-c:a', 'pcm_s16le', str(clip_wav),
            ])
            out_169 = tdir / 'real_still_16x9.mp4'
            rec_169 = pv_still.render_still_pv(
                real_cover, clip_wav, out_169,
                aspect='16:9', ass_text=ass_text, spectrum_bar=True,
                ffmpeg_path=str(ffmpeg),
            )
            self.assertTrue(out_169.is_file() and out_169.stat().st_size > 20_000)
            self.assertEqual((rec_169['width'], rec_169['height']), (1920, 1080))
            probe_out = subprocess.run(
                [str(ffmpeg), '-nostdin', '-hide_banner', '-i', str(out_169)],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
            ).stderr
            self.assertIn('1920x1080', probe_out)
            self.assertIn('Audio: aac', probe_out)
            self.assertAlmostEqual(pv_still.probe_audio_duration(str(ffmpeg), out_169), 6.0, delta=0.4)

            # Also verify 9:16 portrait render (1080x1920) with blurred backdrop + ASS
            out_916 = tdir / 'real_still_9x16.mp4'
            rec_916 = pv_still.render_still_pv(
                real_cover, clip_wav, out_916,
                aspect='9:16', ass_text=ass_916, spectrum_bar=False,
                ffmpeg_path=str(ffmpeg),
            )
            self.assertTrue(out_916.is_file() and out_916.stat().st_size > 20_000)
            self.assertEqual((rec_916['width'], rec_916['height']), (1080, 1920))
            print(f"[REAL PV PASS] 16:9 encoder={rec_169['encoder']} ({out_169.stat().st_size:,} B), "
                  f"9:16 encoder={rec_916['encoder']} ({out_916.stat().st_size:,} B), "
                  f"svp_cues={len(svp_cues)}, interludes={interludes}")

            # 3. Verify real offline JIZURA v0.14.0 bundle loads cleanly through bridge
            if real_jizura.is_dir() and (real_jizura / 'zh-hans.html').is_file():
                srv = jizura_studio.JizuraBridgeServer(
                    install_dir=real_jizura,
                    session={
                        'title': 'BV1V61KzuEcc',
                        'lang': 'zh-CN',
                        'audio_path': str(clip_wav),
                        'lrc_text': lrc_text,
                        'cue_count': len(cues),
                        'output_dir': str(tdir / 'delivery'),
                    },
                )
                u = srv.start()
                try:
                    body = urllib.request.urlopen(u, timeout=10).read().decode('utf-8')
                    self.assertGreater(len(body), 3_500_000)
                    self.assertNotIn('fonts.googleapis.com', body)
                    self.assertIn('vwa-bridge', body)
                finally:
                    srv.close()


if __name__ == '__main__':
    unittest.main()
