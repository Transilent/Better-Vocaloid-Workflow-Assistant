"""Wave U4 (DP-1 through DP-6) L1 regression tests + Bucket C safety invariants."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
import soundfile as sf

from vwa.delivery import (
    choreography,
    choreography_sources,
    contact_sheet,
    cover_art,
    handoff,
    handoff_alpha,
    handoff_jianying,
    jizura_studio,
    publication,
    pv_clip_render,
    pv_lyrics,
    pv_midivisualizer,
    pv_sections,
    pv_sprite_render,
    pv_still,
    video_mixdown,
)
from vwa.delivery.choreography import BeatPoint, LyricLine, LyricToken, MixClock, SectionSpan, SongChoreographyIR
from vwa.delivery.pv_clip_slicer import ClipSliceConfig, ClipSource

_HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


def _write_wav(path: Path, *, rate: int = 8000, seconds: float = 2.0, freq: float = 440.0) -> Path:
    n = max(1, round(rate * seconds))
    t = np.arange(n, dtype=np.float32) / rate
    data = (0.25 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    sf.write(str(path), data, rate, subtype='PCM_16')
    return path


def _minimal_png(width: int = 32, height: int = 32) -> bytes:
    return b'\x89PNG\r\n\x1a\n' + struct.pack('>I4sII', 13, b'IHDR', width, height) + b'\x08\x06\x00\x00\x00' + b'\x00' * 16


class WaveU4BackendUnlocksTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    # --- DP-1: Publication pack unlocks & Bucket C invariants ---
    def test_dp1_publication_warnings_missing_paths_local_prepare_and_load_bundle(self):
        # Oversized Xiaohongshu title & empty description yield warnings, not blockers.
        long_title = '字' * 25
        draft = {
            'platform': 'xiaohongshu',
            'title': long_title,
            'description': '',
            'tags': ['翻唱'],
            'ai_declaration': True,
            'last_mp4_path': str(self.root / 'deleted.mp4'),
            'cover_path': str(self.root / 'deleted.png'),
        }
        self.assertEqual(publication.pack_blocker(draft), '')
        warns = publication.pack_warnings(draft)
        self.assertEqual(len(warns), 3)

        # Build pack skips deleted video/cover cleanly when text exists.
        bundle = publication.build_pack(str(self.root), draft, Event())
        self.assertTrue((bundle / '发布文案.txt').is_file())
        self.assertIn(long_title, (bundle / '发布文案.txt').read_text(encoding='utf-8-sig'))

        # Completely empty draft still has a friendly blocker.
        empty = {'platform': 'bilibili', 'title': '', 'description': '', 'tags': [], 'last_mp4_path': '', 'cover_path': ''}
        self.assertTrue(publication.pack_blocker(empty))

        # validate_content returns non-blocking warnings for oversized/empty fields.
        cw = publication.validate_content({'title': '字' * 21, 'description': ''}, 'xiaohongshu')
        self.assertGreaterEqual(len(cw), 2)

        # prepare() works for a local/manual job without source-info.json or 发布简介草稿.txt.
        job = self.root / 'manual_job'
        job.mkdir()
        video = job / 'finished.mp4'
        video.write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 128)
        cover = job / 'cover.bmp'
        cover.write_bytes(b'BM' + b'\x00' * 64)
        fake_info = {'path': str(video), 'bytes': video.stat().st_size, 'duration': 1.2, 'width': 640, 'height': 360, 'fps': 30.0}

        def fake_ff_run(argv, **kwargs):
            # Cover transcode or bilibili cover resize writes to argv[-1] when -frames:v is specified
            if '-frames:v' in argv and str(argv[-1]).endswith('.jpg'):
                Path(argv[-1]).write_bytes(b'\xff\xd8\xff' + b'\x00' * 200)
                return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')
            return subprocess.CompletedProcess(argv, 0, stdout='', stderr='Stream #0:0: Video: mjpeg, 1920x1080\n')

        with patch.object(publication, 'inspect_video', return_value=fake_info), \
                patch.object(publication.subprocess, 'run', side_effect=fake_ff_run):
            prepared = publication.prepare(
                job, video, {'bilibili': {'title': '', 'description': ''}},
                cover_file=cover, parent=self.root / 'packs', register=False,
            )
        manifest = json.loads((prepared / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['final_publish'], 'human_only')  # Bucket C preserved
        self.assertIsNone(manifest['source_bv'])

        # load_bundle warns (does not throw) when user edits cover.jpg or finished video on disk.
        (prepared / 'cover.jpg').write_bytes(b'\xff\xd8\xff' + b'\x01' * 220)
        video.write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'\x02' * 128)
        loaded = publication.load_bundle(prepared, 'bilibili', verify_hash=True)
        self.assertTrue(any('封面' in w for w in loaded.get('warnings', [])))
        self.assertTrue(any('成品视频' in w for w in loaded.get('warnings', [])))

        # Bucket C: path traversal in platform_covers filename is still strictly rejected.
        bad_manifest = json.loads((prepared / 'manifest.json').read_text(encoding='utf-8'))
        bad_manifest['platform_covers']['bilibili']['4:3']['file'] = '../escape.jpg'
        (prepared / 'manifest.json').write_text(json.dumps(bad_manifest), encoding='utf-8')
        with self.assertRaises(ValueError):
            publication.load_bundle(prepared, 'bilibili')

    # --- DP-2: JIZURA always-resume auto mode, song-keyed autosave & multi-tab safety ---
    def test_dp2_jizura_auto_resume_song_storage_key_multitab_and_relaxed_json(self):
        inst = self.root / 'jizura'
        inst.mkdir()
        for name in ('zh-hans.html', 'en.html', 'ja.html'):
            (inst / name).write_text("<html><body><script>const LS_KEY = 'jizura.project.v1';</script></body></html>", encoding='utf-8')

        # Song-keyed deterministic localStorage key survives restarts across different tokens.
        h1 = jizura_studio.render_offline_html(inst / 'en.html', 'tok-1', song_id='song-alpha')
        h2 = jizura_studio.render_offline_html(inst / 'en.html', 'tok-2', song_id='song-alpha')
        h3 = jizura_studio.render_offline_html(inst / 'en.html', 'tok-3', song_id='song-beta')
        key1 = h1.split(b'const LS_KEY = ')[1].split(b';')[0]
        key2 = h2.split(b'const LS_KEY = ')[1].split(b';')[0]
        key3 = h3.split(b'const LS_KEY = ')[1].split(b';')[0]
        self.assertEqual(key1, key2)
        self.assertNotEqual(key1, key3)

        # Heuristic classify_jizura_json: unknown project versions/keys fall back to 'project'; AE cuts -> 'ae_json'.
        self.assertEqual(jizura_studio.classify_jizura_json({'version': 99, 'custom': True}, 'future.json'), 'project')
        self.assertEqual(jizura_studio.classify_jizura_json({'cuts': [], 'width': 1920, 'height': 1080}, 'plan.json'), 'ae_json')
        self.assertEqual(jizura_studio.classify_jizura_json(['not-dict'], 'bad.json'), 'unknown')

        # Multi-tab sessions: Song B never evicts Song A with HTTP 409; auto mode always resumes valid project.
        song_a = self.root / 'songA'
        song_b = self.root / 'songB'
        srv = jizura_studio.JizuraBridgeServer(
            install_dir=inst,
            session={'song_id': str(song_a), 'output_dir': str(song_a), 'lrc_text': '[00:01.00]old'},
        )
        srv.start()
        self.addCleanup(srv.close)
        tok_a = srv.token
        base = f'http://127.0.0.1:{srv.port}'
        with urlopen(Request(f'{base}/api/save?token={tok_a}&kind=project&name=pv.jizura.json',
                             data=json.dumps({'version': 1, 'lyrics': 'work'}).encode()), timeout=5) as resp:
            self.assertTrue(json.load(resp)['ok'])

        # Open Song B -> Song A token stays valid & writes only to Song A!
        srv.update_session({'song_id': str(song_b), 'output_dir': str(song_b), 'lrc_text': '[00:01.00]b'})
        tok_b = srv.token
        with urlopen(Request(f'{base}/api/save?token={tok_a}&kind=project&name=pv.jizura.json',
                             data=json.dumps({'version': 1, 'lyrics': 'work-updated'}).encode()), timeout=5) as resp:
            self.assertTrue(json.load(resp)['ok'])
        self.assertEqual(json.loads((song_a / 'pv.jizura.json').read_text(encoding='utf-8'))['lyrics'], 'work-updated')
        self.assertFalse((song_b / 'pv.jizura.json').exists())

        # Auto mode with changed lyrics resumes existing pv.jizura.json with inputs_changed=True.
        srv.update_session({'song_id': str(song_a), 'output_dir': str(song_a), 'lrc_text': '[00:01.00]edited-lyric', 'restore_mode': 'auto'})
        with urlopen(f'{base}/api/manifest?token={srv.token}', timeout=5) as resp:
            manifest = json.load(resp)
        self.assertTrue(manifest['has_project'])
        self.assertTrue(manifest['inputs_changed'])
        # Explicit fresh starts clean.
        srv.update_session({'song_id': str(song_a), 'output_dir': str(song_a), 'lrc_text': '[00:01.00]edited-lyric', 'restore_mode': 'fresh'})
        with urlopen(f'{base}/api/manifest?token={srv.token}', timeout=5) as resp:
            self.assertFalse(json.load(resp)['has_project'])

        # Bucket C: forged token rejected with 403; _safe_filename strips traversal.
        with self.assertRaises(HTTPError) as ctx:
            urlopen(f'{base}/api/manifest?token=forged', timeout=5)
        self.assertEqual(ctx.exception.code, 403)
        self.assertNotIn('..', jizura_studio._safe_filename('../../evil.mp4', 'fallback', '.mp4'))
        self.assertNotEqual(tok_b, tok_a)

    # --- DP-3: Compressed audio clock/decoding & no-lyrics Still PV ---
    def test_dp3_compressed_audio_clock_probe_and_sections_fallback(self):
        mp3 = self.root / 'mix.mp3'
        mp3.write_bytes(b'ID3fake')
        self.assertIsNone(pv_still.probe_sample_clock(mp3))

        fake_ffprobe_json = json.dumps({'streams': [{'sample_rate': '44100', 'duration': '10.0'}], 'format': {'duration': '10.0'}}).encode()
        fake_ff = self.root / 'ffmpeg.exe'
        fake_fp = self.root / 'ffprobe.exe'
        fake_ff.touch()
        fake_fp.touch()
        with patch.object(pv_still.subprocess, 'check_output', return_value=fake_ffprobe_json):
            clock = pv_still.probe_audio_clock(mp3, str(fake_ff))
        self.assertEqual(clock, (44100, 441000))

        # pv_sections._blocks falls back to FFmpeg mono PCM pipe when soundfile cannot open .m4a/.mp3.
        m4a = self.root / 'mix.m4a'
        m4a.write_bytes(b'fake-m4a')
        raw_pcm = np.full(8000 * 3, 0.2, dtype='<f4').tobytes()
        fake_proc = MagicMock()
        fake_proc.__enter__.return_value = fake_proc
        fake_proc.poll.return_value = 0
        fake_proc.returncode = 0
        import io
        fake_proc.stdout = io.BytesIO(raw_pcm)
        fake_proc.stderr = io.BytesIO(b'')
        with patch('vwa.app.common.load_config', return_value={'ffmpeg': str(fake_ff)}), \
                patch('subprocess.Popen', return_value=fake_proc):
            blocks = list(pv_sections._blocks(m4a, 8000))
        self.assertEqual(len(blocks), 3)

    # --- DP-4: Overwrite distinct MP4/ContactSheet/MidiVis, no .pending brick, no full-stream -xerror ---
    def test_dp4_overwrite_and_fast_verify_while_preserving_source_protection(self):
        job = self.root / 'mux_job'
        job.mkdir()
        video = self.root / 'source.mp4'
        mix = _write_wav(self.root / 'mix.wav', rate=48000, seconds=1.0)
        video.write_bytes(b'VIDEO-ORIG')
        out = self.root / 'final.mp4'
        out.write_bytes(b'OLD-FINAL')
        # Leftover legacy .pending.mp4 must NOT brick rendering!
        (self.root / 'final.pending.mp4').write_bytes(b'STALE-PENDING')

        seen_cmds = []

        def fake_run_process(argv, job_dir, label, **kwargs):
            seen_cmds.append(list(argv))
            Path(argv[-1]).write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 2048)

        with patch('vwa.preparation.pipeline.run_process', side_effect=fake_run_process), \
                patch.object(video_mixdown, 'load_config', return_value={'ffmpeg': 'ffmpeg.exe'}), \
                patch('vwa.formats.project_io.inspect_video', return_value={'duration': 1.0, 'width': 1920, 'height': 1080}):
            report = video_mixdown.render(job, video, mix, out, offset=0.0)
        self.assertTrue(out.is_file())
        self.assertEqual(report['output'], str(out.resolve()))
        # Preserved 48 kHz audio (not forced 44100) and zero -xerror full-stream decode!
        self.assertEqual(len(seen_cmds), 1)
        self.assertIn('48000', seen_cmds[0])
        self.assertFalse(any('-xerror' in cmd for cmd in seen_cmds))

        # Bucket C: overwriting source video / mixdown / reference is still strictly refused!
        with self.assertRaises(FileExistsError):
            video_mixdown.render(job, video, mix, video, offset=0.0)

        # ContactSheet allows atomic overwrite of distinct PNG while refusing to overwrite source video.
        sheet_png = self.root / 'sheet.png'
        sheet_png.write_bytes(b'old-sheet')

        def fake_sheet_run(argv, **kwargs):
            if '-show_entries' in argv:
                return subprocess.CompletedProcess(argv, 0, '4.0')
            Path(argv[-1]).write_bytes(_minimal_png())
            return subprocess.CompletedProcess(argv, 0)

        with patch('subprocess.run', side_effect=fake_sheet_run):
            cs = contact_sheet.build_contact_sheet(video, sheet_png, ffmpeg='ffmpeg', ffprobe='ffprobe')
        self.assertEqual(cs['image_path'], str(sheet_png))
        with self.assertRaises(FileExistsError):
            contact_sheet.build_contact_sheet(video, video, ffmpeg='ffmpeg', ffprobe='ffprobe')

        # MidiVisualizer clears stale MidiVis_*.png instead of raising FileExistsError.
        stage = self.root / 'mv_stage'
        stale_dir = stage / 'overlays/png'
        stale_dir.mkdir(parents=True)
        (stale_dir / 'MidiVis_000000.png').write_bytes(b'stale')
        (stale_dir / 'MidiVis_000099.png').write_bytes(b'stale-extra')
        exe = self.root / 'MIDIVisualizer.exe'
        exe.write_bytes(b'MZ')
        mid = self.root / 'n.mid'
        mid.write_bytes(b'MThd')
        png = _minimal_png(160, 128)

        def fake_popen(cmd, **kwargs):
            out_dir = Path(cmd[cmd.index('--export') + 1])
            (out_dir / 'frame_0.png').write_bytes(png)
            proc = MagicMock()
            proc.__enter__.return_value = proc
            proc.poll.return_value = 0
            proc.returncode = 0
            return proc

        with patch.object(pv_midivisualizer.subprocess, 'Popen', side_effect=fake_popen), \
                patch('vwa.delivery.handoff_alpha.subprocess.run',
                      return_value=subprocess.CompletedProcess(['ffmpeg'], 0, stdout=b'', stderr=b'')):
            res = pv_midivisualizer.render_midivisualizer_overlay(
                stage, mid, exe_path=exe, width=160, height=128, fps=30,
                preset='png_sequence', ffmpeg_path='ffmpeg.exe',
            )
        self.assertEqual(res['frame_count'], 1)
        self.assertTrue((stale_dir / 'MidiVis_000000.png').is_file())
        self.assertFalse((stale_dir / 'MidiVis_000099.png').exists())

    # --- DP-5: Handoff sanitizer regexes, stem auto-resample, Jianying _portable, choreography clamping ---
    def test_dp5_handoff_sanitizers_stem_resample_jianying_and_choreography(self):
        mix = _write_wav(self.root / 'mix48k.wav', rate=48000, seconds=1.0)
        # Stem at 44.1kHz with slight length delta (1.02s) should be resampled/aligned, not dropped!
        stem44k = _write_wav(self.root / 'vocals44k.wav', rate=44100, seconds=1.02, freq=220.0)
        lyrics = self.root / 'sub.ass'
        lyrics.write_text(
            '[Script Info]\n[Events]\n'
            'Dialogue: 0,0:00:00.10,0:00:00.80,Default,,0,0,0,,{\\b1}你好\\N世界\n',
            encoding='utf-8',
        )
        # JIZURA AE JSON with '/' pause markup in lyrics MUST NOT be rejected!
        jiz_ae = self.root / 'delivery/jizura-ae.json'
        jiz_ae.parent.mkdir(parents=True)
        jiz_ae.write_text(json.dumps({'version': 2, 'text': '/pause /break'}), encoding='utf-8')

        # Build IR for a DIFFERENT mix first -> handoff must warn and auto-rebuild IR!
        other_mix = _write_wav(self.root / 'other.wav', rate=48000, seconds=1.0, freq=880.0)
        stale_ir = choreography_sources.build_song_choreography(self.root, mix_audio_path=other_mix, lyrics_source=lyrics)
        stale_ir.warnings.append('Invalid report.json: missing tempo field')

        with patch('vwa.delivery.jizura_studio.jizura_install_dir', return_value=self.root):
            pack = handoff.build_handoff_pack(
                self.root, mix_audio_path=mix, ir=stale_ir, lyrics_source=lyrics,
                include_stems=True, stems={'vocals': str(stem44k)},
                alpha_fps=24,  # DP-6: 24 fps supported!
            )
        manifest = json.loads((pack / 'manifest.json').read_bytes())
        self.assertEqual(manifest['timebase']['fps_num'], 24)
        self.assertTrue((pack / 'audio/Vocals.wav').is_file())
        self.assertEqual(pv_still.probe_sample_clock(pack / 'audio/Vocals.wav'), (48000, 48000))
        self.assertTrue((pack / 'after-effects/JizuraAnimation.json').is_file())
        self.assertTrue(any('rebuilt automatically' in w for w in manifest['warnings']))
        self.assertTrue(any('Resampled or aligned vocals stem' in w for w in manifest['warnings']))

        # Warnings with colons keep their meaning while real OS paths are redacted.
        sanitized = handoff._sanitize_warning('Invalid report.json: bad file C:\\Users\\Alice\\secret.wav', self.root)
        self.assertIn('Invalid report.json:', sanitized)
        self.assertNotIn('Alice', sanitized)

        # Clip label with ':' and '/' is normalized instead of wiped.
        self.assertEqual(handoff._sanitize_clip_label('Chorus 1:20 / Drop'), 'Chorus 1_20 _ Drop')

        # aligned_vocal accepts 44.1kHz stem matching 48kHz mix duration.
        self.assertEqual(pv_sprite_render.aligned_vocal({'vocals': stem44k}, MixClock(48000, 48000)), stem44k)

        # handoff_jianying._portable never raises KeyError on unknown system paths.
        unknown = r'C:\Windows\Fonts\msyh.ttc'
        self.assertEqual(handoff_jianying._portable({'font': unknown}, {}), {'font': unknown})

        # SongChoreographyIR.validate() clamps out-of-bounds spans and deduplicates beats with warnings.
        ir = SongChoreographyIR(
            clock=MixClock(48000, 48000),
            assets={'mix': {'path': 'mix.wav', 'sha256': 'a' * 64}},
            maps=[choreography.TimeMapEntry('m', 'score', 'mix_pcm', 48000)],
            lyrics=[LyricLine(0, 60000, 'hi', 'word', 'm', 'a.lrc', tokens=[LyricToken(0, 60000, 'hi')])],
            beats=[BeatPoint(12000, 0.5), BeatPoint(12000, 0.9), BeatPoint(99999, 1.0)],
            sections=[SectionSpan(0, 99999, 'Chorus'), SectionSpan(1000, 1000, 'Empty')],
        )
        ir.validate()
        self.assertEqual(ir.lyrics[0].end, 48000)
        self.assertEqual([(b.frame, b.strength) for b in ir.beats], [(12000, 0.9)])
        self.assertEqual([(s.start, s.end) for s in ir.sections], [(0, 48000)])
        self.assertTrue(ir.warnings)

        # Unreadable lyrics in build_song_choreography degrades with warning instead of crashing.
        broken_lrc = self.root / 'broken.lrc'
        broken_lrc.write_text('not valid lrc', encoding='utf-8')
        degraded = choreography_sources.build_song_choreography(self.root, mix_audio_path=mix, lyrics_source=broken_lrc)
        self.assertEqual(degraded.lyrics, [])
        self.assertTrue(any('Skipped unreadable lyrics' in w for w in degraded.warnings))

        # lead.quality.json MIDI hash drift warns and falls back to lead.mid instead of raising.
        lead = self.root / 'midi/lead'
        lead.mkdir(parents=True)
        qpath = lead / 'lead.quality.json'
        qpath.write_text(json.dumps({'syllables': [{'start': 0.1, 'end': 0.5, 'lyric': '歌'}]}), encoding='utf-8')
        (lead / 'lead.mid').write_bytes(b'not-midi')
        qwarns = []
        qcues = pv_lyrics._quality_cues(qpath, {'midi_sha256': '0' * 64}, qwarns)
        self.assertEqual(len(qcues), 1)
        self.assertTrue(qwarns)

    # --- DP-6: Format/spec parity, hardlink pack, 600s max_shift, >4 clips, 50MB cover, sprite+roll composite ---
    def test_dp6_format_spec_parity_hardlink_and_compositing(self):
        self.assertEqual(cover_art.MAX_COVER_BYTES, 50 * 1024 * 1024)
        self.assertEqual(video_mixdown._max_shift_value(600), 600.0)
        with self.assertRaises(ValueError):
            video_mixdown._max_shift_value(601)

        # ASS subtitle extraction works cleanly.
        cues = pv_lyrics.parse_ass_ssa('Dialogue: 0,0:00:01.25,0:00:03.50,Default,,0,0,0,,{\\kf50}星光\\N落海\n')
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].text, '星光 落海')
        self.assertAlmostEqual(cues[0].start, 1.25, places=2)

        # build_pack hardlinks video on same volume (no multi-GB copy duplication).
        mp4 = self.root / 'movie.mp4'
        mp4.write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'\x11' * 256)
        cover = self.root / 'cover.png'
        cover.write_bytes(_minimal_png())
        with patch.object(publication, 'prepare_bilibili_covers', return_value={}):
            pack = publication.build_pack(str(self.root), {
                'platform': 'general', 'title': 'T', 'description': '', 'tags': [],
                'ai_declaration': False, 'last_mp4_path': str(mp4), 'cover_path': str(cover),
            }, Event())
        self.assertTrue(os.path.samefile(mp4, pack / 'movie.mp4'))

        # extract_cover defaults require_audio=False and clamps seconds on short videos.
        out_jpg = self.root / 'frame.jpg'
        seen_ss = []

        def fake_cov_run(argv, **kwargs):
            seen_ss.append(argv[argv.index('-ss') + 1])
            Path(argv[-1]).write_bytes(b'\xff\xd8\xff' + b'\x00' * 200)
            return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')

        with patch.object(publication, 'inspect_video', return_value={'duration': 0.5, 'path': str(mp4)}) as insp, \
                patch.object(publication.subprocess, 'run', side_effect=fake_cov_run):
            res = publication.extract_cover(mp4, out_jpg, 20.0, ffmpeg='ffmpeg.exe')
        insp.assert_called_once_with(mp4, 'ffmpeg.exe', require_audio=False)
        self.assertAlmostEqual(res['seconds'], 0.45, places=2)
        self.assertEqual(float(seen_ss[0]), 0.45)

        # 24/25/30/60 fps accepted by handoff_alpha.
        for fps in (24, 25, 30, 60):
            self.assertGreater(handoff_alpha.estimate_alpha_overlay_bytes(2.0, 'png_sequence', fps), 0)

        # >4 clips accepted by pv_clip_render.render_clip_pv (no 4-clip hard ceiling).
        mix = _write_wav(self.root / 'clipmix.wav', rate=8000, seconds=1.0)
        five_clips = [ClipSource(str(self.root / f'c{i}.mp4'), duration_seconds=1.0) for i in range(5)]
        with patch.object(pv_clip_render, 'render_still_pv', return_value={'output': str(self.root / 'out.mp4')}) as r:
            pv_clip_render.render_clip_pv(five_clips, mix, self.root / 'out.mp4', clip_config=ClipSliceConfig())
        r.assert_called_once()

        # Sprite + piano roll straight-RGBA compositing helper merges both layers cleanly.
        bottom = np.zeros((4, 4, 4), dtype=np.uint8)
        bottom[..., :] = (0, 0, 200, 255)
        top = np.zeros((4, 4, 4), dtype=np.uint8)
        top[0, 0] = (200, 0, 0, 255)
        merged = next(pv_still._composite_rgba_streams(iter([bottom]), iter([top])))
        self.assertEqual(merged[0, 0].tolist(), [200, 0, 0, 255])
        self.assertEqual(merged[1, 1].tolist(), [0, 0, 200, 255])

        # Preview frame disk-space check is scaled to 32 MB instead of 256 MB.
        img = self.root / 'art.png'
        img.write_bytes(_minimal_png())
        with patch('vwa.state.storage.require_free_space') as req_space, \
                patch.object(pv_still, '_run_ffmpeg_progress', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                pv_still.render_still_preview_frame(img, mix, self.root / 'p.png', ffmpeg_path='ffmpeg.exe')
        self.assertEqual(req_space.call_args.args[1], 32 * 1024**2)


@unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable')
class WaveU4ControllerUnlocksTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_dp1_dp2_dp6_controller_ui_thread_hashing_cover_decouple_and_jizura_writeback(self):
        from vwa.state.project_state import read_project, update_project
        from vwa.ui import quick_delivery as qd
        from vwa.ui.quick_delivery import QuickDelivery, _export_status, _pv_provenance

        # DP-1: Changing cover_path NEVER marks Still PV provenance stale!
        audio = _write_wav(self.root / 'mix.wav', rate=8000, seconds=1.0)
        still_img = self.root / 'still.png'
        still_img.write_bytes(_minimal_png())
        cover1 = self.root / 'cover1.png'
        cover2 = self.root / 'cover2.png'
        cover1.write_bytes(_minimal_png(32, 32))
        cover2.write_bytes(_minimal_png(64, 64))
        mp4 = self.root / 'still_out.mp4'
        mp4.write_bytes(b'MP4-DATA')

        draft = {
            'last_mp4_path': str(mp4),
            'mix_audio_path': str(audio),
            'pv_still_image': str(still_img),
            'cover_path': str(cover1),
            'pv_still_subtitles': False,
        }
        draft['export_provenance'] = _pv_provenance(str(mp4), 'still', draft)
        self.assertEqual(_export_status(draft, use_hash=False), 'current')
        draft['cover_path'] = str(cover2)
        self.assertEqual(_export_status(draft, use_hash=False), 'current')
        self.assertEqual(_export_status(draft, use_hash=True), 'current')

        # DP-1: Fast UI-thread _export_status(use_hash=False) NEVER calls cached_file_hash!
        with patch.object(qd, 'cached_file_hash', side_effect=AssertionError('UI thread hashed file!')):
            self.assertEqual(_export_status(draft, use_hash=False), 'current')
            mp4.write_bytes(b'MP4-DATA-MODIFIED-LONGER')
            self.assertEqual(_export_status(draft, use_hash=False), 'stale')

        # DP-6: _reference strips ?p=2 cleanly; _frame_source prefers last_mp4_path over video_path.
        dummy = SimpleNamespace(
            draft={'last_mp4_path': str(mp4), 'video_path': ''},
            bridge=MagicMock(),
        )
        self.assertEqual(QuickDelivery._reference(dummy, 'https://www.bilibili.com/video/BV1xx411c7mD?p=2'), 'BV1xx411c7mD')
        self.assertEqual(QuickDelivery._frame_source(dummy), str(mp4))

        # DP-2: _on_jizura_saved persists last_mp4_path to song_a even after user switched UI to song_b!
        song_a = self.root / 'song_a'
        song_a.mkdir()
        update_project(song_a, {'title': 'Song A'})
        jiz_mp4 = song_a / 'pv.mp4'
        jiz_mp4.write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 128)
        fake_srv = SimpleNamespace(has_session=lambda sid: sid == 'sess-a', session={'session_id': 'sess-b'})
        panel = SimpleNamespace(
            job=str(self.root / 'song_b'),
            _jizura_server=fake_srv,
            _jizura_inputs={'mode': 'jizura', 'mix_sha256': '', 'lyrics_sha256': '', 'image_sha256': '',
                            'choreography_sha256': '', 'preset_sha256': '', 'renderer_version': '0.14.0',
                            'lyrics_path': '', 'choreography_path': ''},
            _jizura_inputs_by_session={},
            bridge=MagicMock(),
            changed=MagicMock(),
        )
        with patch.object(qd, 'QTimer') as timer:
            QuickDelivery._on_jizura_saved(panel, 'mp4', jiz_mp4, str(song_a), 'sess-a')
            timer.singleShot.call_args.args[2]()
        saved = read_project(song_a)['delivery']
        self.assertEqual(Path(saved['last_mp4_path']).name, 'pv.mp4')


if __name__ == '__main__':
    unittest.main()
