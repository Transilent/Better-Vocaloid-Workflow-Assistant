"""Wave U3 (PF-1 through PF-5) regression tests for Preparation, Formats, Project Convert & Results unlocks.

Covers every Bucket A/B unlock in Wave U3 while explicitly verifying Bucket C
safety invariants (zip-slip/path traversal, XXE/XML limits, source != output,
delivery vocal protection, binary NUL rejection).
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import numpy as np
import soundfile as sf

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src' if (APP / 'src').is_dir() else APP
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vwa.app import common
from vwa.formats import ace_bridge, lyrics_io, midi_io, musicxml_io, project_exports
from vwa.formats.project_convert_compat import _UFDATA_PITCH_POINT_LIMIT, _emit_ufdata_absolute_runs
from vwa.formats.project_convert_service import normalize_options, plan_output_paths, publish_new_file
from vwa.preparation import (
    artifact_cache,
    bilibili_session,
    dereverb_analysis,
    lyrics_sources,
    pipeline,
    preparation_commands,
    preparation_queue,
    preparation_recommendation,
    score_vocal_injection,
    separation_audition,
    source_contract,
    workflow,
)
from vwa.state import task_actions_service, task_contract, task_store
from vwa.ui import quick_results


def _write_sine(path: Path, frames: int = 4410, sr: int = 44100, channels: int = 2) -> Path:
    t = np.arange(frames, dtype='float32') / sr
    mono = (0.15 * np.sin(2.0 * np.pi * 440.0 * t)).astype('float32')
    data = np.tile(mono[:, None], (1, channels)) if channels > 1 else mono
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), data, sr, subtype='FLOAT')
    return path


class WaveU3PF1ResultsAndTaskContractTests(unittest.TestCase):
    def test_pf1_external_edit_remains_available_openable_and_routable(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'song'
            (job / 'exports').mkdir(parents=True)
            (job / 'audio').mkdir(parents=True)
            common.atomic_json(job / 'request.json', {'voice_mode': 'single', 'source_kind': 'local'})
            common.atomic_json(job / 'status.json', {'state': 'done', 'planned_steps': ['exports'], 'steps': {'exports': {'state': 'done'}}})
            svp = job / 'exports/voices.svp'
            svp.write_text(json.dumps({'tracks': [{'mainGroup': {'notes': [{'onset': 0, 'duration': 480, 'pitch': 60, 'lyrics': 'a'}]}, 'mainRef': {}}]}), encoding='utf-8')
            task_contract.register(job, [{'path': svp, 'role': 'editor_project'}], 'exports', state='ready')

            # Externally edit the project file so its SHA no longer matches artifacts.json.
            svp.write_text(svp.read_text(encoding='utf-8') + ' ', encoding='utf-8')
            with patch.object(task_store, 'is_registered_job', return_value=True):
                detail = quick_results.detail(job)
            art = next(row for row in detail['artifacts'] if row['path'] == str(svp))
            self.assertEqual(art['state'], 'modified')
            self.assertTrue(art['available'])
            self.assertTrue(art['openable'])
            self.assertIn(art['id'], detail['studioTargets'].get('tuning', ()))

            # resolve_checked_artifact_plan verifies file existence, not SHA identity.
            plan = task_actions_service.resolve_checked_artifact_plan(
                detail, detail, str(job), art['id'], 'tuning', [('stale-id',)], None,
            )
            self.assertEqual(plan['action'], 'tuning')
            self.assertEqual(plan['row']['id'], art['id'])

    def test_pf1_broken_task_deadlock_keeps_delete_rename_rebuild_enabled(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'broken'
            job.mkdir()
            common.atomic_json(job / 'request.json', {'source_kind': 'local'})
            (job / 'artifacts.json').write_text('{"schema": 999, "entries": {}, "stages": {}}', encoding='utf-8')
            with patch.object(task_store, 'is_registered_job', return_value=True):
                detail = quick_results.detail(job)
            self.assertTrue(detail['canDelete'])
            self.assertTrue(detail['canRebuildArtifacts'])
            self.assertTrue(detail['canRename'])

        qml = (SRC / 'quick_ui/ResultsDetailPane.qml').read_text(encoding='utf-8')
        self.assertNotIn('page.measured.bytes !== undefined', qml)
        self.assertIn('flac|mp3|ogg|m4a|aac', qml)

    def test_pf1_task_contract_quarantines_malformed_entry_but_blocks_traversal(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'quarantine'
            job.mkdir()
            good = job / 'kept.txt'
            good.write_text('ok', encoding='utf-8')
            task_contract.register(job, [{'path': good, 'role': 'report'}], 'metadata')
            ledger = json.loads((job / 'artifacts.json').read_text(encoding='utf-8'))
            ledger['entries']['bad_malformed_key'] = {'broken': True}
            ledger['stages']['unknown_stage'] = {'state': 'invalid'}
            common.atomic_json(job / 'artifacts.json', ledger)

            loaded = task_contract.read(job)
            self.assertEqual(len(loaded['entries']), 1)
            self.assertIn('bad_malformed_key', loaded.get('quarantined_entries', ()))

            # Bucket C: path traversal MUST still fail closed with ContractError.
            good_key = next(iter(loaded['entries']))
            ledger['entries'] = {good_key: loaded['entries'][good_key]}
            ledger['entries'][good_key]['location']['path'] = '../outside.wav'
            common.atomic_json(job / 'artifacts.json', ledger)
            with self.assertRaises(task_contract.ContractError):
                task_contract.read(job)

    def test_pf1_bind_zero_note_project_replaces_bindings_and_independent_mix(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'song'
            job.mkdir()
            common.atomic_json(job / 'request.json', {})
            empty_svp = root / 'template.svp'
            empty_svp.write_text(json.dumps({'tracks': [{'mainGroup': {'notes': []}, 'mainRef': {}}]}), encoding='utf-8')
            key = task_contract.bind(job, 'project', empty_svp, validate=True)
            self.assertTrue(key)

            mix1 = _write_sine(root / 'mix1.wav')
            mix2 = _write_sine(root / 'mix2.wav')
            k1 = task_contract.bind(job, 'mixdown', mix1, validate=True)
            k2 = task_contract.bind(job, 'mixdown', mix2, validate=True)
            self.assertNotEqual(k1, k2)

            # Replacing an existing Delivery mixdown no longer raises '交付页已有另一份混音'.
            cand, _ = task_actions_service.validate_independent_mix_candidate(
                str(mix2), '', {'job': str(job), 'mix_audio_path': str(mix1)},
            )
            self.assertEqual(cand, mix2.resolve())
            committed = task_actions_service.validate_independent_mix_commit(
                str(mix2), {'job': str(job), 'mix_audio_path': str(mix1)},
            )
            self.assertEqual(committed, mix2.resolve())


class WaveU3PF2StemsBilibiliAuditionTests(unittest.TestCase):
    def test_pf2_imported_stems_accepts_flac_multichannel_and_auto_aligns(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source = _write_sine(root / 'source.wav', frames=44100, channels=2)
            lead_flac = root / 'lead.flac'
            # 4-channel FLAC with 500-sample length delta (> 88 samples, < 2s)
            t = np.arange(44600, dtype='float32') / 44100
            quad = np.tile((0.1 * np.sin(2 * np.pi * 330 * t))[:, None], (1, 4))
            sf.write(str(lead_flac), quad, 44100, format='FLAC')

            draft = preparation_commands.PreparationDraft(voice_mode='import').edit('input_mode', 'local')
            draft = preparation_commands.PreparationDraft(
                music_path=str(source),
                voice_mode='import',
                fields={**draft.fields, 'imported_stems': {'lead': str(lead_flac)}},
            )
            validated = preparation_commands.validate_imported_stems(draft)
            self.assertEqual(validated['lead'], lead_flac.resolve())

            unrelated = Path(r'Z:\VWA-Install-Dummy')
            with patch.object(common, 'ROOT', unrelated), \
                 patch.object(common, 'effective_data_root', return_value=unrelated / 'data'), \
                 patch.object(common, 'effective_components_root', return_value=unrelated / 'components'):
                job = pipeline.create_job(
                    local_music=source, parent=root / 'jobs', voice_mode='import',
                    imported_stems={'lead': str(lead_flac)}, remember=False,
                    workflow_graph=workflow.builtins()['内置 · 仅分离音频']['graph'],
                )
            (job / 'audio').mkdir(parents=True, exist_ok=True)
            _write_sine(job / 'audio/source.wav', frames=44100, channels=2)
            req = json.loads((job / 'request.json').read_text(encoding='utf-8'))
            pipeline.separate(job, req)
            lead_out = sf.info(str(job / 'audio/lead.wav'))
            self.assertEqual(lead_out.frames, 44100)
            self.assertEqual(lead_out.channels, 2)

            # Delta > 2.0s still auto-aligns and emits a non-blocking warning in report.
            short_lead = _write_sine(root / 'short_lead.wav', frames=44100, channels=2)
            _write_sine(job / 'audio/source.wav', frames=44100 * 4, channels=2)
            req['imported_stems'] = {'lead': str(short_lead)}
            pipeline.separate(job, req)
            report = json.loads((job / 'separation-report.json').read_text(encoding='utf-8'))
            self.assertTrue(report.get('warnings'))
            self.assertEqual(sf.info(str(job / 'audio/lead.wav')).frames, 44100 * 4)

    def test_pf2_bilibili_p1_normalized_and_pN_preserved_through_cid(self):
        self.assertEqual(
            source_contract.normalize_source_url('https://www.bilibili.com/video/BV1r668YbEyp/?p=1'),
            'https://www.bilibili.com/video/BV1r668YbEyp/',
        )
        self.assertEqual(
            source_contract.normalize_source_url('https://www.bilibili.com/video/BV1r668YbEyp/?page=1'),
            'https://www.bilibili.com/video/BV1r668YbEyp/',
        )
        self.assertEqual(
            source_contract.normalize_source_url('https://www.bilibili.com/video/BV1r668YbEyp/?p=3'),
            'https://www.bilibili.com/video/BV1r668YbEyp/?p=3',
        )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            unrelated = Path(r'Z:\VWA-Install-Dummy')
            with patch.object(common, 'ROOT', unrelated), \
                 patch.object(common, 'effective_data_root', return_value=unrelated / 'data'), \
                 patch.object(common, 'effective_components_root', return_value=unrelated / 'components'):
                job1 = pipeline.create_job('https://www.bilibili.com/video/BV1r668YbEyp/?p=1', parent=root / 'j1', remember=False)
                req1 = json.loads((job1 / 'request.json').read_text(encoding='utf-8'))
                self.assertEqual(req1['url'], 'https://www.bilibili.com/video/BV1r668YbEyp/')

                job2 = pipeline.create_job('https://www.bilibili.com/video/BV1r668YbEyp/?p=2', parent=root / 'j2', remember=False)
            req2 = json.loads((job2 / 'request.json').read_text(encoding='utf-8'))
            self.assertEqual(req2['url'], 'https://www.bilibili.com/video/BV1r668YbEyp/?p=2')
            common.atomic_json(job2 / 'source-info.json', {'cid': 1001, 'pages': [{'cid': 1001}, {'cid': 2002}]})
            bvid, cid = pipeline._bilibili_cid(job2, req2)
            self.assertEqual((bvid, cid), ('BV1r668YbEyp', 2002))

    def test_pf2_audition_multichannel_and_bilibili_proxy_policy(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            quad = _write_sine(Path(tmp) / 'quad.wav', frames=44100, channels=4)
            with patch.object(separation_audition, 'resolve_tools', return_value={}):
                stereo = separation_audition.read_stereo(quad, 0.0, 0.5)
            self.assertEqual(stereo.shape, (22050, 2))
            self.assertTrue(np.isfinite(stereo).all())

        with patch.object(bilibili_session, 'load_config', return_value={}):
            self.assertEqual(bilibili_session.bilibili_proxy_policy(), (False, ''))
        with patch.object(bilibili_session, 'load_config', return_value={'network_proxy_mode': 'custom', 'proxy_url': 'http://127.0.0.1:7890'}):
            self.assertEqual(bilibili_session.bilibili_proxy_policy(), (True, 'http://127.0.0.1:7890'))
        with patch.object(bilibili_session, 'load_config', return_value={'network_proxy_mode': 'system'}):
            self.assertEqual(bilibili_session.bilibili_proxy_policy(), (True, None))


class WaveU3PF3MidiAndExportUnlockTests(unittest.TestCase):
    def test_pf3_type1_midi_shared_channel_split_lenient_read_and_empty_merge(self):
        import mido

        midi = mido.MidiFile(type=1, ticks_per_beat=480)
        tempo = mido.MidiTrack([mido.MetaMessage('set_tempo', tempo=500000, time=0), mido.MetaMessage('end_of_track', time=0)])
        t1 = mido.MidiTrack([
            mido.Message('note_on', channel=0, note=60, velocity=80, time=0),
            mido.Message('note_off', channel=0, note=60, velocity=0, time=480),
            mido.MetaMessage('end_of_track', time=0),
        ])
        t2 = mido.MidiTrack([
            mido.Message('note_on', channel=0, note=64, velocity=80, time=0),
            mido.Message('note_off', channel=0, note=64, velocity=0, time=480),
            mido.MetaMessage('end_of_track', time=0),
        ])
        midi.tracks.extend([tempo, t1, t2])
        expected, kept, dropped = midi_io.select_midi_events(midi, [1])
        self.assertEqual(kept, (0, 1))
        self.assertEqual(dropped, 0)
        self.assertEqual(len(expected), 2)

        # Unclosed note + zero-length note handled leniently when strict=False.
        events = [
            (0.0, 0, mido.Message('note_on', channel=0, note=60, velocity=80)),
            (0.0, 1, mido.Message('note_off', channel=0, note=60, velocity=0)),
            (0.5, 2, mido.Message('note_on', channel=0, note=62, velocity=80)),
        ]
        paired, unclosed, _, _ = midi_io.pair_track_notes(events, strict=False, close_unclosed=True)
        self.assertEqual(len(paired), 1)
        self.assertEqual(paired[0].pitch, 62)
        self.assertGreater(paired[0].end, paired[0].start)
        self.assertEqual(unclosed, [])

        # merge_voices allows silent/empty vocal stems with warning instead of crashing.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            empty_mid = root / 'empty.mid'
            em = mido.MidiFile(type=1, ticks_per_beat=480)
            em.tracks.append(mido.MidiTrack([mido.MetaMessage('end_of_track', time=0)]))
            em.save(str(empty_mid))
            merged = root / 'voices.mid'
            result = midi_io.merge_voices([('lead', empty_mid)], merged)
            self.assertTrue(merged.is_file())
            self.assertTrue(result.get('warnings'))

    def test_pf3_vsqx_duplicate_notes_match_without_crashing(self):
        from types import SimpleNamespace

        ns = '{http://www.yamaha.co.jp/vocaloid/schema/vsq4/}'
        root = ET.Element(ns + 'vsq4')
        vs_track = ET.SubElement(root, ns + 'vsTrack')
        part = ET.SubElement(vs_track, ns + 'vsPart')
        ET.SubElement(part, ns + 't').text = '1920'
        for lyric in ('a', 'b'):
            note_el = ET.SubElement(part, ns + 'note')
            ET.SubElement(note_el, ns + 't').text = '0'
            ET.SubElement(note_el, ns + 'dur').text = '480'
            ET.SubElement(note_el, ns + 'n').text = '60'
            ET.SubElement(note_el, ns + 'y').text = lyric
            ET.SubElement(note_el, ns + 'p').text = 'a'
        project = SimpleNamespace(
            time_signature_list=[SimpleNamespace(bar_length=lambda: 1920)],
            track_list=[SimpleNamespace(note_list=[
                SimpleNamespace(start_pos=0, length=480, key_number=60, lyric='a'),
                SimpleNamespace(start_pos=0, length=480, key_number=60, lyric='b'),
            ])],
        )
        rows = list(project_exports._vsqx_export_rows(root, project))
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]), 2)


class WaveU3PF4GracefulOptionalAndCacheTests(unittest.TestCase):
    def test_pf4_lyrics_overflow_seconds_out_of_order_and_empty_midi_export(self):
        cues = lyrics_io.lrc('[01:65.50]second\n[00:10.00]first\n')
        self.assertEqual([c.text for c in cues], ['first', 'second'])
        self.assertAlmostEqual(cues[1].start, 125.5, places=3)

        clamped = lyrics_io.validate([lyrics_io.Cue(2.0, 2.0, 'zero'), lyrics_io.Cue(1.0, 1.5, 'earlier')])
        self.assertEqual([c.text for c in clamped], ['earlier', 'zero'])
        self.assertGreater(clamped[1].end, clamped[1].start)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            import mido

            job = Path(tmp) / 'song'
            (job / 'midi').mkdir(parents=True)
            m = mido.MidiFile(type=1, ticks_per_beat=480)
            m.tracks.append(mido.MidiTrack([
                mido.Message('note_on', note=60, velocity=80, time=0),
                mido.Message('note_off', note=60, velocity=0, time=480),
                mido.MetaMessage('end_of_track', time=0),
            ]))
            m.save(str(job / 'midi/vocals.mid'))
            report = lyrics_io.export_job(job, {'voice_mode': 'single'})
            self.assertEqual(report['status'], 'skipped')
            self.assertTrue((job / 'subtitles/report.json').is_file())

    def test_pf4_sparse_nan_sanitization_and_bucket_c_dereverb_guard(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'song'
            (job / 'audio').mkdir(parents=True)
            t = np.arange(4410, dtype='float32') / 44100
            data = np.tile((0.2 * np.sin(2 * np.pi * 440 * t))[:, None], (1, 2))
            data[10, 0] = np.nan
            vocal = job / 'audio/vocals.wav'
            sf.write(str(vocal), data, 44100, subtype='FLOAT')
            sf.write(str(job / 'audio/instrumental.wav'), np.zeros((4410, 2), dtype='float32'), 44100, subtype='FLOAT')
            hashes, gain, peaks = project_exports.audio_inputs(
                job, {'voice_mode': 'single', 'audio_formats': ['flac'], 'wav_bit_depth': 'float32'}, {},
            )
            self.assertIn('vocals', hashes)
            self.assertGreater(peaks['vocals']['peak'], 0.0)
            self.assertEqual(gain, 1.0)

            # Bucket C: dereverb_for_analysis MUST still forbid overwriting delivery vocal.
            fake_model = root / 'foxjoy.onnx'
            fake_meta = root / 'foxjoy.json'
            fake_model.write_bytes(b'm')
            fake_meta.write_text('{}', encoding='utf-8')
            try:
                import onnxruntime  # noqa: F401
            except ImportError:
                # Bare CI L0 runner may not install onnxruntime; verify guard before ORT load if possible.
                pass
            else:
                with patch.object(dereverb_analysis, 'resolve_files', return_value=(fake_model, fake_meta)):
                    with self.assertRaises(ValueError):
                        dereverb_analysis.dereverb_for_analysis(vocal, vocal, job)

    def test_pf4_hardware_independent_resume_signatures(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'job'
            (job / 'audio').mkdir(parents=True)
            _write_sine(job / 'audio/source.wav')
            _write_sine(job / 'audio/lead.wav')
            mdx = root / 'mdx.onnx'
            meta = root / 'meta.json'
            mdx.write_bytes(b'mdx')
            meta.write_bytes(b'meta')
            base_tools = {
                'mdx_model': str(mdx), 'mdx_metadata': str(meta),
                'chorus_model': str(mdx), 'chorus_metadata': str(meta),
                'separation_device': 'dml', 'dml_adapter': 0,
            }
            req_gpu = {'voice_mode': 'dual', 'roformer_device': 'webgpu', 'tools': base_tools}
            req_cpu = {'voice_mode': 'dual', 'roformer_device': 'cpu',
                       'tools': {**base_tools, 'separation_device': 'cpu', 'dml_adapter': 'auto'}}
            self.assertEqual(
                artifact_cache.stage_signature(job, req_gpu, 'separation'),
                artifact_cache.stage_signature(job, req_cpu, 'separation'),
            )

            backend = root / 'vocal2midi2'
            (backend / 'settings').mkdir(parents=True)
            (backend / 'settings/vocal2midi.ini').write_text('[General]\nnsteps = 8\n', encoding='utf-8')
            for sub in ('experiments/GAME-1.0.3-medium-onnx', 'experiments/RMVPE'):
                (backend / sub).mkdir(parents=True, exist_ok=True)
                (backend / sub / 'w.bin').write_bytes(b'w')
            (backend / 'experiments/RMVPE/rmvpe.onnx').write_bytes(b'r')
            m_gpu = {'language': 'zh', 'recognize_lyrics': False, 'project_formats': ['svp'],
                     'tools': {'vocal2midi': str(backend), 'midi_device': 'dml', 'dml_adapter': 1}}
            m_cpu = {**m_gpu, 'tools': {'vocal2midi': str(backend), 'midi_device': 'cpu', 'dml_adapter': 'auto'}}
            self.assertEqual(common.midi_signature(job, m_gpu, 'lead'), common.midi_signature(job, m_cpu, 'lead'))


class WaveU3PF5ConvertInjectionAceAndPrepUITests(unittest.TestCase):
    def test_pf5_musicxml_mimetype_strip_and_bucket_c_zip_slip_xxe_guards(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            mxl = root / 'trailing_nl.mxl'
            score_xml = (
                b'<?xml version="1.0" encoding="UTF-8"?>'
                b'<score-partwise version="3.1"><part-list><score-part id="P1"><part-name>Lead</part-name></score-part></part-list>'
                b'<part id="P1"><measure number="1"><attributes><divisions>1</divisions></attributes>'
                b'<note><pitch><step>C</step><octave>4</octave></pitch><duration>1</duration></note></measure></part></score-partwise>'
            )
            container = (
                b'<?xml version="1.0" encoding="UTF-8"?>'
                b'<container><rootfiles><rootfile full-path="score.xml"/></rootfiles></container>'
            )
            with ZipFile(mxl, 'w') as zf:
                zf.writestr('mimetype', b'application/vnd.recordare.musicxml\n')
                zf.writestr('META-INF/container.xml', container)
                zf.writestr('score.xml', score_xml)
            doc = musicxml_io.read_score_document(mxl)
            self.assertEqual(doc.root.tag, 'score-partwise')

            # Bucket C: zip-slip traversal in .mxl MUST still be rejected.
            bad_mxl = root / 'evil.mxl'
            with ZipFile(bad_mxl, 'w') as zf:
                zf.writestr('../escape.xml', score_xml)
                zf.writestr('META-INF/container.xml', container)
                zf.writestr('score.xml', score_xml)
            with self.assertRaises(ValueError):
                musicxml_io.read_score_document(bad_mxl)

    def test_pf5_ufdata_budget_downsamples_preserving_null_breaks_and_overwrite_bucket_c(self):
        # Exceed _UFDATA_PITCH_POINT_LIMIT across 2 runs; must downsample cleanly without raising.
        half = _UFDATA_PITCH_POINT_LIMIT // 2 + 5000
        run1 = [(i, 60.0 + (i % 5) * 0.1) for i in range(half)]
        run2 = [(half + 100 + i, 64.0) for i in range(half)]
        result = _emit_ufdata_absolute_runs([run1, run2])
        self.assertIsNotNone(result)
        self.assertLessEqual(len(result['ticks']), _UFDATA_PITCH_POINT_LIMIT)
        self.assertIn(None, result['values'])

        # overwrite option in Project Convert: allows overwriting non-source file, forbids source == target (Bucket C).
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            src = root / 'song.svp'
            dst = root / 'song.ustx'
            pending = root / '.pending.ustx'
            src.write_text('{}', encoding='utf-8')
            dst.write_text('old', encoding='utf-8')
            pending.write_text('new', encoding='utf-8')
            self.assertTrue(normalize_options({'overwrite': True})['overwrite'])
            planned = plan_output_paths(src, 'ustx', root, overwrite=True)
            self.assertEqual(Path(planned[0]['path']), dst.resolve())
            publish_new_file(pending, dst, overwrite=True, source_resolved=src.resolve())
            self.assertEqual(dst.read_text(encoding='utf-8'), 'new')
            pending2 = root / '.pending2.svp'
            pending2.write_text('bad', encoding='utf-8')
            with self.assertRaises(ValueError):
                publish_new_file(pending2, src, overwrite=True, source_resolved=src.resolve())

    def test_pf5_vocal_injection_low_confidence_and_bucket_c_source_guard(self):
        warnings = score_vocal_injection._alignment_warnings(0.35, 10.0, 120.0, 0.2)
        self.assertTrue(warnings)
        self.assertTrue(any('0.350' in w for w in warnings))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            src = Path(tmp) / 'score.svp'
            src.write_text('{}', encoding='utf-8')
            # Bucket C: output == source MUST still raise ValueError.
            with self.assertRaises(ValueError):
                score_vocal_injection.inject_reference_vocal_to_score(src, audio_path=src, output_path=src)

    def test_pf5_ace_bridge_overlaps_clamp_identity_and_geometry_tolerance(self):
        trimmed = ace_bridge._trim_note_overlaps([
            {'tickOn': 0, 'tickOff': 500, 'key': 60},
            {'tickOn': 480, 'tickOff': 960, 'key': 62},
        ])
        self.assertEqual(trimmed[0]['tickOff'], 480)
        self.assertEqual(trimmed[1]['tickOn'], 480)

        track = {'notes': [{'tickOn': 0, 'tickOff': 480, 'key': 60}],
                 'pitch': {'ticks': [0, 240], 'values': [150.0, 60.0], 'isAbsolute': True}}
        pts = ace_bridge.pitch_points(track, 0, 480)
        self.assertTrue(pts and all(p[1] is None or 0 < p[1] <= 127.0 for p in pts))

        # _ready excludes mutable projectName (e.g. unsaved '*' suffix)
        call = lambda *args: {'state': 'bridge-ready', 'pid': 123, 'projectUuid': 'u1',
                              'projectPath': 'C:/a.acep', 'projectName': 'Song *'}
        self.assertEqual(ace_bridge._ready(call), (123, 'u1', 'C:/a.acep'))

        # _geometry tolerates ±2 ticks drift
        def geo_call(*args):
            if args[:2] == ('clip', 'note-content'):
                return {'notes': [{'pos': 481, 'pitch': 60, 'dur': 479}]}
            return {}
        uid, shift, dur = ace_bridge._geometry(
            geo_call,
            {'clipUuid': 'c1', 'clipType': 'sing', 'geometry': {'clipPos': 0, 'clipDur': 960}},
            {'notes': [{'tickOn': 480, 'tickOff': 960, 'key': 60}]},
        )
        self.assertEqual((uid, dur), ('c1', 960))
        self.assertEqual(shift, 1)

    def test_pf5_prep_queue_cpu_threads_lyrics_and_recommendation(self):
        self.assertEqual(preparation_queue.MAX_QUEUE_ITEMS, 512)
        draft = preparation_commands.PreparationDraft().edit('cpu_threads', 64)
        self.assertEqual(draft.fields['cpu_threads'], 64)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            # Untimed .lrc with stray \x0b control char succeeds; binary \x00 still rejected.
            lrc = root / 'untimed.lrc'
            lrc.write_text('[ti:Demo]\n你好世界\x0b\n第二行\n', encoding='utf-8')
            ref = lyrics_sources.preparation_lrc(lrc)
            self.assertIn('你好世界', ref.display_text)
            self.assertEqual(ref.cues, [])

            bad_lrc = root / 'bin.lrc'
            bad_lrc.write_bytes(b'abc\x00def')
            with self.assertRaises(ValueError):
                lyrics_sources.preparation_lrc(bad_lrc)

            # .srt / .vtt / .ass in from_file
            srt = root / 'a.srt'
            srt.write_text('1\n00:00:01,000 --> 00:00:03,000\n你好\n', encoding='utf-8')
            self.assertEqual(lyrics_sources.from_file(srt).cues[0].text, '你好')
            vtt = root / 'a.vtt'
            vtt.write_text('WEBVTT\n\n00:00:02.000 --> 00:00:04.000\n世界\n', encoding='utf-8')
            self.assertEqual(lyrics_sources.from_file(vtt).cues[0].text, '世界')
            ass = root / 'a.ass'
            ass.write_text('[Events]\nDialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,{\\b1}测试\n', encoding='utf-8')
            self.assertEqual(lyrics_sources.from_file(ass).cues[0].text, '测试')

        # Low free disk (<512 MiB) keeps can_apply=True with warning flag.
        gib = 1024**3
        res = preparation_recommendation.Resources(ram=16 * gib, output_free=10, install_free=10 * gib)
        ready_catalog = [
            {'id': key, 'status': 'ready', 'title': key, 'can_use': True}
            for key in ('ffmpeg', 'rmvpe', 'builtin', 'tifa', 'qwen3_asr', 'romaji_asr', 'kashi_g2p')
        ]
        plan = preparation_recommendation.recommend(
            preparation_commands.PreparationDraft().edit('project_formats', ['svp']),
            'ja', 'speed', res, ready_catalog,
        )
        self.assertTrue(plan['can_apply'])
        self.assertTrue(plan['low_disk_warning'])

        # NetEase reference_mode without fetched reference falls back to local cleanly.
        net_draft = preparation_commands.PreparationDraft().edit('reference_mode', 'netease').edit('project_formats', ['svp'])
        with patch.object(preparation_commands, 'selected_component_issues', return_value=[]):
            args = preparation_commands._job_arguments(net_draft)
        self.assertEqual(args['reference_mode'], 'local')


if __name__ == '__main__':
    unittest.main()
