"""Preparation cache keys regression tests."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src' if (APP / 'src').is_dir() else APP
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vwa.app import common
from vwa.analysis import expression_component, pitch_accuracy, vocal_analyzer
from vwa.formats import export_receipts, project_exports
from vwa.preparation import artifact_cache, workflow_graph
from vwa.tuning import (
    style_pitch,
    style_presets,
    tuning_execution,
    tuning_expression_helpers,
    tuning_plan_core,
    tuning_workflow,
    vocal_expression,
    vocal_partition,
    vocal_timbre,
)

_HASH_CALL_NAMES = frozenset({'file_hash', 'cached_file_hash', 'file_sha256', '_sha'})
_HASHLIB_METHODS = frozenset({'sha256', 'md5', 'file_digest'})


def _assert_no_py_path_hashing(observed_paths):
    py_paths = [str(p) for p in observed_paths if str(p).casefold().endswith('.py')]
    assert not py_paths, f'Runtime cache key hashed .py source file(s): {py_paths}'


class Wave2BCacheKeyTests(unittest.TestCase):
    def test_ast_guard_zero_py_source_hashing_in_src_vwa(self):
        vwa_dir = SRC / 'vwa'
        offenders = []
        for path in sorted(vwa_dir.rglob('*.py')):
            if '__pycache__' in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding='utf-8-sig'))
            rel = path.relative_to(SRC).as_posix()
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                is_hash_call = (
                    (isinstance(func, ast.Name) and func.id in _HASH_CALL_NAMES)
                    or (isinstance(func, ast.Attribute) and func.attr in _HASH_CALL_NAMES)
                    or (
                        isinstance(func, ast.Attribute)
                        and func.attr in _HASHLIB_METHODS
                        and isinstance(func.value, ast.Name)
                        and func.value.id == 'hashlib'
                    )
                )
                if not is_hash_call:
                    continue
                snippet = ast.unparse(node)
                # Legitimate non-cache uses (e.g. expression_component wheel staging) must not
                # hash src/ or vendor/ .py files into runtime cache keys.
                suspicious_tokens = (
                    '.py',
                    '__file__',
                    'loader_file',
                    'src/vwa/',
                    'vendor/',
                    'CONTRIBUTORS',
                    "rglob('*.py')",
                    'rglob("*.py")',
                )
                if any(token in snippet for token in suspicious_tokens):
                    offenders.append(f'{rel}:{node.lineno}: {snippet}')
        self.assertEqual(offenders, [], f'Found .py source-hash calls in src/vwa/: {offenders}')
        self.assertFalse(hasattr(tuning_workflow, 'CONTRIBUTORS'))

    def test_midi_signature_ignores_py_files_and_tracks_version_bumps_and_audio(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            backend = root / 'vocal2midi2'
            (backend / 'settings').mkdir(parents=True)
            (backend / 'settings/vocal2midi.ini').write_text('[General]\nnsteps = 16\n', encoding='utf-8')
            (backend / 'backend-version.json').write_text('{"backend": "v2", "revision": 1}', encoding='utf-8')
            (backend / 'application').mkdir()
            (backend / 'inference').mkdir()
            app_py = backend / 'application/pipeline.py'
            inf_py = backend / 'inference/engine.py'
            app_py.write_text('VERSION = 1\n', encoding='utf-8')
            inf_py.write_text('ENGINE = 1\n', encoding='utf-8')
            for sub in (
                'experiments/GAME-1.0.3-medium-onnx',
                'experiments/Qwen3-ASR-1.7B-dml',
                'experiments/RMVPE',
                'models/tifa-1.0-onnx',
            ):
                p = backend / sub
                p.mkdir(parents=True, exist_ok=True)
                (p / 'weights.bin').write_bytes(b'model-bytes')
            (backend / 'experiments/RMVPE/rmvpe.onnx').write_bytes(b'rmvpe-bytes')

            job = root / 'job'
            (job / 'audio').mkdir(parents=True)
            (job / 'midi/lead').mkdir(parents=True)
            (job / 'audio/lead.wav').write_bytes(b'lead-audio-1')
            (job / 'audio/backing.wav').write_bytes(b'backing-audio-1')
            (job / 'midi/lead/lead.pitch.npz').write_bytes(b'lead-pitch-1')
            (job / 'separation-report.json').write_text('{"status": "ok"}', encoding='utf-8')

            request = {
                'language': 'zh',
                'recognize_lyrics': True,
                'lyrics': '你好',
                'backing_lyrics': '和声',
                'midi_steps': 16,
                'export_pitch': True,
                'project_formats': ['svp'],
                'tools': {'vocal2midi': str(backend), 'midi_device': 'cpu', 'dml_adapter': 'auto'},
            }

            hashed_paths = []
            orig_file_hash = common.file_hash

            def spy_file_hash(path, *, check=None):
                hashed_paths.append(Path(path))
                return orig_file_hash(path, check=check)

            with patch.object(common, 'file_hash', side_effect=spy_file_hash):
                sig_lead = common.midi_signature(job, request, 'lead')
                sig_backing = common.midi_signature(job, request, 'backing')
            _assert_no_py_path_hashing(hashed_paths)

            changed = dict(request, auto_harmony_mode='dual_3rd')
            self.assertEqual(common.midi_signature(job, changed, 'lead'), sig_lead)
            self.assertEqual(common.midi_signature(job, changed, 'backing'), sig_backing)
            # Editing vocal2midi .py files must NOT poison midi_signature.
            app_py.write_text('# comment changed\nVERSION = 2\n', encoding='utf-8')
            inf_py.write_text('# refactored\nENGINE = 2\n', encoding='utf-8')
            self.assertEqual(common.midi_signature(job, request, 'lead'), sig_lead)
            self.assertEqual(common.midi_signature(job, request, 'backing'), sig_backing)

            # Explicit version bumps MUST invalidate midi_signature.
            for attr, val in (
                ('MIDI_SIGNATURE_SCHEMA_VERSION', common.MIDI_SIGNATURE_SCHEMA_VERSION + 1),
                ('MIDI_WORKER_VERSION', common.MIDI_WORKER_VERSION + 1),
                ('MIDI_PITCH_ADAPTER_VERSION', common.MIDI_PITCH_ADAPTER_VERSION + 1),
                ('MIDI_TRANSCRIPTION_ADAPTER_VERSION', common.MIDI_TRANSCRIPTION_ADAPTER_VERSION + 1),
            ):
                with patch.object(common, attr, val):
                    self.assertNotEqual(common.midi_signature(job, request, 'lead'), sig_lead, attr)

            with patch.object(common, 'MIDI_PARTITION_ADAPTER_VERSION', common.MIDI_PARTITION_ADAPTER_VERSION + 1):
                self.assertNotEqual(common.midi_signature(job, request, 'backing'), sig_backing)

            # User audio content changes MUST still invalidate midi_signature.
            (job / 'audio/lead.wav').write_bytes(b'lead-audio-2')
            self.assertNotEqual(common.midi_signature(job, request, 'lead'), sig_lead)

    def test_harmony_redo_reuses_verified_inference(self):
        from vwa.state.task_contract import requirements

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            old, new = Path(temp) / 'previous', Path(temp) / 'new'
            for job in (old, new):
                (job / 'audio').mkdir(parents=True)
                sf.write(job / 'audio/source.wav', np.zeros((4410, 2)), 44100)
            stems = {}
            for voice in ('lead', 'backing'):
                path = old / f'audio/{voice}.wav'
                sf.write(path, np.full((4410, 2), .01), 44100)
                stems[voice] = str(path)
            sf.write(old / 'audio/vocals.wav', np.full((4410, 2), .02), 44100)
            common.atomic_json(old / 'separation-report.json', {})
            request = dict(voice_mode='import', imported_stems=stems, tools={'vocal2midi': str(old)},
                           language='zh', recognize_lyrics=False, project_formats=['svp'])
            for voice in stems:
                folder = old / 'midi' / voice
                folder.mkdir(parents=True)
                midi, score = folder / f'{voice}.mid', folder / f'{voice}.ustx'
                midi.write_bytes(b'midi fixture')
                score.write_bytes(b'project fixture')
                common.atomic_json(folder / 'report.json', dict(
                    midi_sha256=common.file_hash(midi), native_sha256={'ustx': common.file_hash(score)},
                    input_signature=common.midi_signature(old, request, voice)))
            for name in requirements('midi', request):
                if not (old / name).exists():
                    (old / name).write_bytes(b'merged fixture')
            saved = artifact_cache.receipt(old, request, 'separation', requirements('separation', request))
            prior = dict(separation=dict(state='done', receipt=saved), midi=dict(state='done'))
            changed = dict(request, auto_harmony_mode='dual_3rd')
            steps = {}
            artifact_cache.reuse_harmony_inputs(old, new, request, changed, prior, steps)
            self.assertEqual(set(steps), {'separation', 'midi'})
            self.assertTrue(artifact_cache.valid_receipt(new, changed, 'separation',
                                                        requirements('separation', changed), saved))
            for voice in stems:
                self.assertTrue(common.completed_voice(new, changed, voice))

    def test_artifact_stage_signature_ignores_py_files_and_tracks_version_bumps(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'job'
            (job / 'audio').mkdir(parents=True)
            (job / 'midi/lead').mkdir(parents=True)
            (job / 'midi/backing').mkdir(parents=True)
            (job / 'audio/source.wav').write_bytes(b'source-wav')
            (job / 'midi/lead/lead.mid').write_bytes(b'lead-mid')
            (job / 'midi/backing/backing.mid').write_bytes(b'backing-mid')
            mdx = root / 'mdx.onnx'
            meta = root / 'meta.json'
            mdx.write_bytes(b'mdx')
            meta.write_bytes(b'meta')
            tools = {
                'mdx_model': str(mdx),
                'mdx_metadata': str(meta),
                'chorus_model': str(mdx),
                'chorus_metadata': str(meta),
                'separation_device': 'cpu',
                'dml_adapter': 'auto',
            }

            req_dual = {'voice_mode': 'dual', 'tools': tools}
            req_roformer = {'voice_mode': 'single', 'single_separator': 'roformer', 'tools': tools}
            req_roformer_onnx = {'voice_mode': 'single', 'single_separator': 'roformer_onnx', 'tools': tools}

            hashed_paths = []
            orig_hash = artifact_cache.file_hash

            def spy_hash(path, *, check=None):
                hashed_paths.append(Path(path))
                return orig_hash(path, check=check)

            fake_roformer_manifest = {'weights': [{'name': 'r.ckpt', 'sha256': 'a' * 64}]}
            fake_onnx_status = {'precision': 'fp16_10s'}
            fake_onnx_manifest = {
                'weights': {'fp16_10s': {'name': 'r.onnx', 'sha256': 'b' * 64}},
                'config': {'sha256': 'c' * 64},
            }

            with (
                patch.object(artifact_cache, 'file_hash', side_effect=spy_hash),
                patch('vwa.app.optional_components.manifest', return_value=fake_roformer_manifest),
                patch('vwa.preparation.roformer_onnx_component.status', return_value=fake_onnx_status),
                patch('vwa.preparation.roformer_onnx_component.manifest', return_value=fake_onnx_manifest),
            ):
                sig_dual = artifact_cache.stage_signature(job, req_dual, 'separation')
                sig_rof = artifact_cache.stage_signature(job, req_roformer, 'separation')
                sig_onnx = artifact_cache.stage_signature(job, req_roformer_onnx, 'separation')
                sig_sub = artifact_cache.stage_signature(job, req_dual, 'subtitles')

            _assert_no_py_path_hashing(hashed_paths)

            changed = dict(req_dual, auto_harmony_mode='upper_3rd')
            self.assertEqual(artifact_cache.stage_signature(job, changed, 'separation'), sig_dual)
            with patch.object(artifact_cache, 'ARTIFACT_CACHE_SCHEMA_VERSION', artifact_cache.ARTIFACT_CACHE_SCHEMA_VERSION + 1):
                self.assertNotEqual(artifact_cache.stage_signature(job, req_dual, 'separation'), sig_dual)
            with patch.object(artifact_cache, 'MDX_ADAPTER_VERSION', artifact_cache.MDX_ADAPTER_VERSION + 1):
                self.assertNotEqual(artifact_cache.stage_signature(job, req_dual, 'separation'), sig_dual)
            with patch.object(vocal_partition, 'ALGORITHM_VERSION', vocal_partition.ALGORITHM_VERSION + 1):
                self.assertNotEqual(artifact_cache.stage_signature(job, req_dual, 'separation'), sig_dual)
            with patch('vwa.app.optional_components.manifest', return_value=fake_roformer_manifest), patch.object(
                artifact_cache, 'ROFORMER_ADAPTER_VERSION', artifact_cache.ROFORMER_ADAPTER_VERSION + 1
            ):
                self.assertNotEqual(artifact_cache.stage_signature(job, req_roformer, 'separation'), sig_rof)
            with (
                patch('vwa.preparation.roformer_onnx_component.status', return_value=fake_onnx_status),
                patch('vwa.preparation.roformer_onnx_component.manifest', return_value=fake_onnx_manifest),
                patch.object(artifact_cache, 'ROFORMER_ONNX_ADAPTER_VERSION', artifact_cache.ROFORMER_ONNX_ADAPTER_VERSION + 1),
            ):
                self.assertNotEqual(artifact_cache.stage_signature(job, req_roformer_onnx, 'separation'), sig_onnx)
            with patch.object(artifact_cache, 'SUBTITLES_ADAPTER_VERSION', artifact_cache.SUBTITLES_ADAPTER_VERSION + 1):
                self.assertNotEqual(artifact_cache.stage_signature(job, req_dual, 'subtitles'), sig_sub)

            # User audio change invalidates separation signature.
            (job / 'audio/source.wav').write_bytes(b'source-wav-updated')
            self.assertNotEqual(artifact_cache.stage_signature(job, req_dual, 'separation'), sig_dual)

    def test_export_receipts_and_style_target_ignore_py_files_and_track_versions(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'job'
            (job / 'audio').mkdir(parents=True)
            (job / 'midi').mkdir(parents=True)
            (job / 'input').mkdir(parents=True)
            (job / 'exports').mkdir(parents=True)
            (job / 'audio/source.wav').write_bytes(b'source')
            (job / 'audio/vocals.wav').write_bytes(b'vocals')
            (job / 'audio/instrumental.wav').write_bytes(b'inst')
            (job / 'midi/vocals.ustx').write_bytes(b'ustx')
            (job / 'midi/vocals.pitch.npz').write_bytes(b'pitch')
            (job / 'midi/report.json').write_text('{"aligned_phonemes": []}', encoding='utf-8')
            retained = job / 'input/retained-vocals.svp'
            retained.write_bytes(b'retained-svp')

            request = {
                'voice_mode': 'single',
                'language': 'zh',
                'project_formats': ['svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'acep', 'svip'],
                'export_pitch': True,
                'stabilize_pitch_intonation': True,
                'expression_tier': 'full_reference',
                'dynamics_strength': 0.7,
                'performance_style': 'gentle',
                'style_strength': 0.6,
                'style_scope': 'lead',
                'retained_expression': {
                    'source_audio_sha256': export_receipts.file_hash(job / 'audio/source.wav'),
                    'tracks': {
                        'vocals': {
                            'file': 'input/retained-vocals.svp',
                            'sha256': export_receipts.file_hash(retained),
                        }
                    },
                },
            }

            hashed_paths = []
            orig_hash = export_receipts.file_hash

            def spy_hash(path, *, check=None):
                hashed_paths.append(Path(path))
                return orig_hash(path, check=check)

            baseline = {'sha256': 'a' * 64}
            with patch.object(export_receipts, 'file_hash', side_effect=spy_hash):
                inp_sig = export_receipts.project_input(job, request)
                sigs = export_receipts.project_signatures(job, request)
                _, style_sig = project_exports._style_target(job, request, baseline)

            _assert_no_py_path_hashing(hashed_paths)

            with patch.object(export_receipts, 'EXPORT_RECEIPT_SCHEMA_VERSION', export_receipts.EXPORT_RECEIPT_SCHEMA_VERSION + 1):
                self.assertNotEqual(export_receipts.project_input(job, request), inp_sig)
                self.assertNotEqual(export_receipts.project_signatures(job, request), sigs)
            with patch.object(export_receipts, 'PROJECT_EXPORTS_VERSION', export_receipts.PROJECT_EXPORTS_VERSION + 1):
                self.assertNotEqual(export_receipts.project_input(job, request), inp_sig)
            with patch.object(pitch_accuracy, 'ALGORITHM_VERSION', pitch_accuracy.ALGORITHM_VERSION + 1):
                self.assertNotEqual(export_receipts.project_input(job, request), inp_sig)
            with patch.object(export_receipts, 'VPRX_ADAPTER_VERSION', export_receipts.VPRX_ADAPTER_VERSION + 1):
                self.assertNotEqual(export_receipts.project_signatures(job, request)['vprx'], sigs['vprx'])
            with patch.object(export_receipts, 'SVIP_COMPAT_VERSION', export_receipts.SVIP_COMPAT_VERSION + 1):
                self.assertNotEqual(export_receipts.project_signatures(job, request)['svip'], sigs['svip'])
            with patch.object(export_receipts, 'VOCALOID_PITCH_VERSION', export_receipts.VOCALOID_PITCH_VERSION + 1):
                self.assertNotEqual(export_receipts.project_signatures(job, request)['vsqx'], sigs['vsqx'])
            with patch.object(vocal_expression, 'ALGORITHM_VERSION', vocal_expression.ALGORITHM_VERSION + 1):
                self.assertNotEqual(export_receipts.project_signatures(job, request)['svp'], sigs['svp'])
                self.assertNotEqual(project_exports._style_target(job, request, baseline)[1], style_sig)
            with patch.object(expression_component, 'LOADER_VERSION', expression_component.LOADER_VERSION + 1):
                self.assertNotEqual(export_receipts.project_signatures(job, request)['svp'], sigs['svp'])
            with patch.object(tuning_expression_helpers, 'RETAINED_CACHE_SCHEMA_VERSION', tuning_expression_helpers.RETAINED_CACHE_SCHEMA_VERSION + 1):
                self.assertNotEqual(export_receipts.project_signatures(job, request)['svp'], sigs['svp'])
            with patch.object(project_exports, 'STYLE_CANDIDATE_CACHE_VERSION', project_exports.STYLE_CANDIDATE_CACHE_VERSION + 1):
                self.assertNotEqual(project_exports._style_target(job, request, baseline)[1], style_sig)
            with patch.object(style_presets, 'VERSION', style_presets.VERSION + 1):
                self.assertNotEqual(project_exports._style_target(job, request, baseline)[1], style_sig)
            with patch.object(style_pitch, 'VERSION', style_pitch.VERSION + 1):
                self.assertNotEqual(project_exports._style_target(job, request, baseline)[1], style_sig)

    def test_tuning_dependencies_and_style_receipt_ignore_py_files_and_track_versions(self):
        options = tuning_execution.normalize_options({'expression_mode': 'preserve'})
        deps = tuning_workflow._dependencies(options, 'svp')
        self.assertEqual(deps['files'], {})
        self.assertEqual(deps['code']['schema'], tuning_workflow.TUNING_CACHE_SCHEMA_VERSION)
        self.assertTrue(all(not str(k).endswith('.py') for k in deps['code']))

        with patch.object(tuning_workflow, 'TUNING_CACHE_SCHEMA_VERSION', tuning_workflow.TUNING_CACHE_SCHEMA_VERSION + 1):
            self.assertNotEqual(tuning_workflow._dependencies(options, 'svp'), deps)
        with patch.object(tuning_plan_core, 'VERSION', tuning_plan_core.VERSION + 1):
            self.assertNotEqual(tuning_workflow._dependencies(options, 'svp'), deps)
        with patch.object(style_presets, 'VERSION', style_presets.VERSION + 1):
            self.assertNotEqual(tuning_workflow._dependencies(options, 'svp'), deps)

        # Direct tuning_execution.dependencies rejects .py file paths.
        with self.assertRaises(ValueError):
            tuning_execution.dependencies(options, ['src/vwa/tuning/tuning_workflow.py'])
        with self.assertRaises(ValueError):
            tuning_execution.dependencies(options, [('bad', Path(__file__))])

        # Style candidate receipts derive producer hashes from explicit version constants, not .py bytes.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            src_svp = root / 'source.svp'
            dst_svp = root / 'styled.svp'
            svp_doc = {
                'version': '1.0.0',
                'time': {'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}], 'tempo': [{'position': 0, 'bpm': 120}]},
                'tracks': [{
                    'mainRef': {'blickOffset': 0, 'isInstrumental': False},
                    'mainGroup': {
                        'notes': [{'onset': 0, 'duration': 705600000, 'pitch': 60, 'lyrics': 'a'}],
                        'parameters': {
                            'loudness': {'mode': 'linear', 'points': [0, 0.0, 705600000, 0.0]},
                            'tension': {'mode': 'linear', 'points': [0, 0.0, 705600000, 0.0]},
                            'breathiness': {'mode': 'linear', 'points': [0, 0.0, 705600000, 0.0]},
                            'voicing': {'mode': 'linear', 'points': [0, 0.0, 705600000, 0.0]},
                            'pitchDelta': {'mode': 'linear', 'points': []},
                        },
                    },
                }],
            }
            src_svp.write_text(json.dumps(svp_doc), encoding='utf-8')
            receipt = style_presets.apply_style_svp(src_svp, dst_svp, preset='power_pop', pitch_enabled=True)
            with patch.object(style_presets, 'VERSION', style_presets.VERSION + 1):
                bumped_dst = root / 'styled2.svp'
                bumped = style_presets.apply_style_svp(src_svp, bumped_dst, preset='power_pop', pitch_enabled=True)
            self.assertNotEqual(bumped['producer_sha256'], receipt['producer_sha256'])
            with patch.object(style_pitch, 'VERSION', style_pitch.VERSION + 1):
                bumped_pitch_dst = root / 'styled3.svp'
                bumped_pitch = style_presets.apply_style_svp(src_svp, bumped_pitch_dst, preset='power_pop', pitch_enabled=True)
            self.assertNotEqual(bumped_pitch['pitch_producer_sha256'], receipt['pitch_producer_sha256'])

    def test_vocal_timbre_extractor_signature_ignores_py_text_and_tracks_versions(self):
        base = vocal_timbre._feature_code_signature('def feature_frames(): pass')
        edited = vocal_timbre._feature_code_signature('def feature_frames(): return 42')
        self.assertEqual(base, edited)
        with patch.object(vocal_timbre, 'FEATURE_EXTRACTION_VERSION', vocal_timbre.FEATURE_EXTRACTION_VERSION + 1):
            self.assertNotEqual(vocal_timbre._feature_code_signature(), base)
        with patch.object(vocal_analyzer, 'FORMAT_VERSION', vocal_analyzer.FORMAT_VERSION + 1):
            self.assertNotEqual(vocal_timbre._feature_code_signature(), base)

    def test_workflow_graph_ordered_linear_stage_descriptor(self):
        self.assertEqual(workflow_graph.STAGE_ORDER, ('source', 'separation', 'midi', 'subtitles'))
        self.assertEqual(workflow_graph.VALID_TARGETS, ('separation', 'midi', 'subtitles'))
        self.assertEqual(workflow_graph.stage_sequence('separation'), ('source', 'separation'))
        self.assertEqual(workflow_graph.stage_sequence('midi'), ('source', 'separation', 'midi'))
        self.assertEqual(workflow_graph.stage_sequence('subtitles'), ('source', 'separation', 'midi', 'subtitles'))
        with self.assertRaises(ValueError):
            workflow_graph.stage_sequence('source')
        with self.assertRaises(ValueError):
            workflow_graph.stage_sequence('unknown')

        midi_graph = workflow_graph.default_graph(False)
        sub_graph = workflow_graph.default_graph(True)
        sep_graph = {'nodes': {'source': [60, 150], 'separation': [295, 150]}, 'edges': [['source', 'separation']]}
        self.assertEqual(workflow_graph.validate_graph(sep_graph), 'separation')
        self.assertEqual(workflow_graph.validate_graph(midi_graph), 'midi')
        self.assertEqual(workflow_graph.validate_graph(sub_graph), 'subtitles')

        # Reject skipped stages, reversed links, duplicate edges, unknown nodes, and invalid coords.
        bad_graphs = [
            {'nodes': {'source': [0, 0]}, 'edges': []},
            {'nodes': {'source': [0, 0], 'midi': [100, 0]}, 'edges': [['source', 'midi']]},
            {'nodes': {'source': [0, 0], 'separation': [100, 0]}, 'edges': [['separation', 'source']]},
            {
                'nodes': {'source': [0, 0], 'separation': [100, 0]},
                'edges': [['source', 'separation'], ['source', 'separation']],
            },
            {'nodes': {'source': [0, 0], 'separation': [100, 0], 'extra': [200, 0]}, 'edges': [['source', 'separation']]},
            {'nodes': {'source': [True, 0], 'separation': [100, 0]}, 'edges': [['source', 'separation']]},
            {'nodes': {'source': [float('nan'), 0], 'separation': [100, 0]}, 'edges': [['source', 'separation']]},
        ]
        for bad in bad_graphs:
            with self.assertRaises(ValueError):
                workflow_graph.validate_graph(bad)


import os


from unittest import mock

import numpy as np
import soundfile as sf


for entry in (str(APP), str(SRC)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


class DirectMLHardeningTests(unittest.TestCase):
    def test_no_bare_ort_inference_session_without_providers(self):
        roots = [APP / "src" / "vwa", APP / "dependencies" / "vocal2midi2" / "inference"]
        violations = []
        for root in roots:
            if not root.is_dir():
                continue
            for path in root.rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    func = node.func
                    is_ort_session = (
                        (isinstance(func, ast.Attribute) and func.attr == "InferenceSession")
                        or (isinstance(func, ast.Name) and func.id == "InferenceSession")
                    )
                    if not is_ort_session:
                        continue
                    kw_names = {kw.arg for kw in node.keywords if kw.arg}
                    if "providers" not in kw_names and len(node.args) < 3:
                        rel = path.relative_to(APP).as_posix()
                        # device_utils.py explicitly uses ORT add_provider_for_devices() on WebGPU
                        if rel == "dependencies/vocal2midi2/inference/device_utils.py" and "sess_options" in kw_names:
                            continue
                        violations.append(f"{rel}:{node.lineno}")
        self.assertEqual(violations, [], f"Bare InferenceSession calls without explicit providers=: {violations}")

    def test_asr_timeout_triggers_local_fallback(self):
        from vwa.preparation.pipeline import _worker_gpu_fault_reason
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            (job/'midi_lead.log').write_text('TimeoutError: ASR batch 4/16 timed out after 420s', encoding='utf8')
            self.assertIn('ASR batch', _worker_gpu_fault_reason(job, 'midi_lead', RuntimeError('exit')))

    def test_worker_gpu_fault_reason_detects_native_and_log_dml_errors(self):
        from vwa.preparation.pipeline import _worker_gpu_fault_reason

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            # Native 0xC0000005 crash exit code
            reason = _worker_gpu_fault_reason(job, "midi_voices", RuntimeError("midi_voices 失败（退出码 3221225477）；详情见 midi_voices.log。"))
            self.assertIsNotNone(reason)
            self.assertIn("0xC0000005", reason)

            # Python-level DirectML exception inside log with exit code 1
            (job / "midi_lead.log").write_text(
                "Loading model...\nRuntimeError: DmlExecutionProvider failed: 0x887A0005 device removed\n",
                encoding="utf-8",
            )
            reason = _worker_gpu_fault_reason(job, "midi_lead", RuntimeError("midi_lead 失败（退出码 1）；详情见 midi_lead.log。"))
            self.assertIsNotNone(reason)

            # Non-GPU error should NOT trigger silent CPU retry
            (job / "midi_other.log").write_text(
                "ValueError: unsupported sample rate 12345\n",
                encoding="utf-8",
            )
            self.assertIsNone(_worker_gpu_fault_reason(job, "midi_other", RuntimeError("midi_other 失败（退出码 1）；详情见 midi_other.log。")))


class PreparationSafePauseTests(unittest.TestCase):
    def test_pause_vs_cancel_flag_precedence(self):
        from vwa.app.vwa_io import PausedError, cancellation_requested, cancelled, pause_requested

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            self.assertFalse(pause_requested(job))
            self.assertFalse(cancellation_requested(job))

            # Pause flag raises PausedError (subclass of InterruptedError)
            (job / "pause.flag").write_text("", encoding="utf-8")
            self.assertTrue(pause_requested(job))
            self.assertTrue(cancellation_requested(job))
            with self.assertRaises(PausedError):
                cancelled(job)

            # Cancel flag takes precedence over pause flag
            (job / "cancel.flag").write_text("", encoding="utf-8")
            with self.assertRaises(InterruptedError) as ctx:
                cancelled(job)
            self.assertNotIsInstance(ctx.exception, PausedError)

            # Tokenized pause flag
            (job / "cancel.flag").unlink()
            (job / "pause.flag").unlink()
            token = "a" * 32
            with mock.patch.dict(os.environ, {"VWA_RUN_CANCEL_TOKEN": token}):
                (job / f".pause-{token}.flag").write_text("", encoding="utf-8")
                self.assertTrue(pause_requested(job))
                with self.assertRaises(PausedError):
                    cancelled(job)

    def test_paused_state_contract_recovery_and_stale_flag_cleanup(self):
        from vwa.app.error_recovery import failure
        from vwa.app.vwa_io import PausedError
        from vwa.preparation import pipeline
        from vwa.state import project_state, task_contract

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / "Local_pause_test"
            job.mkdir()
            (job / "request.json").write_text(
                json.dumps({
                    "version": 3,
                    "source_kind": "local",
                    "source_title": "TestSong",
                    "input_file": "input/source.wav",
                    "language": "zh",
                    "lyrics": "",
                    "recognize_lyrics": False,
                    "voice_mode": "single",
                    "tools": {"python": sys.executable, "ffmpeg": sys.executable, "mdx_model": sys.executable, "mdx_metadata": sys.executable},
                    "workflow_graph": {"nodes": ["metadata", "download", "audio", "separation"], "edges": []},
                    "audio_formats": ["wav"],
                    "project_formats": [],
                }),
                encoding="utf-8",
            )
            (job / "pause.flag").write_text("", encoding="utf-8")

            with mock.patch.object(pipeline, "validate_dependencies", return_value=None):
                with mock.patch.object(pipeline, "planned_steps", return_value=(
                    [("metadata", "准备本地音乐资料", lambda j, r: (_ for _ in ()).throw(PausedError("paused")))],
                    "separation",
                    "separation",
                )):
                    # Clear pause.flag just before step so _run enters metadata and hits PausedError inside step
                    (job / "pause.flag").unlink()
                    with self.assertRaises(PausedError):
                        pipeline._run(job, None)

            status = project_state.read_preparation_status(job)
            self.assertEqual(status["state"], "paused")
            self.assertNotIn("error", status)
            self.assertEqual(status["steps"]["metadata"]["state"], "paused")
            self.assertEqual(task_contract.handoff(job), "continue")

            rec = failure(job)
            self.assertEqual(rec["title"], "任务已暂停")
            self.assertEqual(rec["action"], "resume")

            # A pause.flag older than terminal paused status is cleaned up on resume
            flag = job / "pause.flag"
            flag.write_text("", encoding="utf-8")
            status_path = job / "project.vwa.json"
            if not status_path.is_file():
                status_path = job / "status.json"
            old_ns = status_path.stat().st_mtime_ns - 5_000_000_000
            os.utime(flag, ns=(old_ns, old_ns))
            self.assertTrue(pipeline.discard_obsolete_cancel_request(job))
            self.assertFalse(flag.exists())

    def test_separation_pass1_checkpoint_skips_recompute_after_pause(self):
        from vwa.app.vwa_io import PausedError
        from vwa.preparation import mdx, pipeline
        from vwa.tuning import vocal_partition

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / "Local_sep_resume"
            audio_dir = job / "audio"
            audio_dir.mkdir(parents=True)
            sr = 44100
            frames = 4410
            wave = np.zeros((frames, 2), dtype=np.float32)
            wave[:, 0] = 0.2
            sf.write(str(audio_dir / "source.wav"), wave, sr, subtype="FLOAT")

            request = {
                "voice_mode": "dual",
                "tools": {
                    "mdx_model": "dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx",
                    "mdx_metadata": "dependencies/models/mdx-model-data.json",
                    "chorus_model": "models/UVR_MDXNET_KARA_2.onnx",
                    "chorus_metadata": "models/mdx-model-data.json",
                    "mdx_overlap": 0.5,
                    "mdx_denoise": True,
                },
            }

            calls = []

            def fake_separate(src, out_dir, cfg, j, output_names=("vocals.wav", "instrumental.wav")):
                calls.append(tuple(output_names))
                if output_names == ("lead.wav", "backing.wav") and len(calls) == 2:
                    raise PausedError("paused during pass2")
                for name in output_names:
                    sf.write(str(Path(out_dir) / name), wave * 0.5, sr, subtype="FLOAT")
                return {"model": Path(cfg["mdx_model"]).name, "names": list(output_names)}

            with mock.patch.object(mdx, "separate", side_effect=fake_separate), \
                 mock.patch.object(vocal_partition, "repair", return_value={"repaired": True}):
                with self.assertRaises(PausedError):
                    pipeline.separate(job, request)
                self.assertTrue((job / "separation-checkpoints.json").is_file())
                self.assertEqual(calls, [("vocals.wav", "instrumental.wav"), ("lead.wav", "backing.wav")])

                # Resume: Pass 1 must be skipped, only Pass 2 runs
                pipeline.separate(job, request)
                self.assertEqual(calls, [
                    ("vocals.wav", "instrumental.wav"),
                    ("lead.wav", "backing.wav"),
                    ("lead.wav", "backing.wav"),
                ])
                self.assertTrue((job / "separation-report.json").is_file())
                self.assertFalse((job / "separation-checkpoints.json").is_file())


class CustomJobStorageTests(unittest.TestCase):
    def _patch_root(self, fake_root: Path):
        from vwa.app import common, vwa_config, vwa_paths
        from vwa.preparation import pipeline
        from vwa.state import task_store

        stack = []
        for mod in (vwa_paths, vwa_config, common, pipeline, task_store):
            for attr, value in (
                ("ROOT", fake_root),
                ("DATA_ROOT", fake_root),
                ("COMPONENTS_ROOT", fake_root),
                ("DEFAULT_JOBS_ROOT", fake_root / "jobs"),
            ):
                if hasattr(mod, attr):
                    p = mock.patch.object(mod, attr, value)
                    p.start()
                    stack.append(p)
        return stack

    def test_custom_output_dir_registration_and_validation(self):
        from vwa.app import common
        from vwa.preparation import pipeline
        from vwa.state import task_store

        # Windows' default TEMP is inside AppData, a forbidden task root.
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).resolve()
            fake_root = base / "app"
            (fake_root / "jobs").mkdir(parents=True)
            (fake_root / "src").mkdir(parents=True)
            (fake_root / "cache").mkdir(parents=True)
            custom_root = base / "external_jobs"
            custom_root.mkdir()
            orphan_parent = base / "moved_archive"
            orphan_job = orphan_parent / "Local_20261201-120000-000001"
            orphan_job.mkdir(parents=True)
            (orphan_job / "request.json").write_text(
                json.dumps({"version": 3, "source_kind": "local", "source_title": "ArchivedSong"}),
                encoding="utf-8",
            )
            single_parent = base / "single_box"
            single_job = single_parent / "Local_20261201-120000-000002"
            single_job.mkdir(parents=True)
            (single_job / "request.json").write_text(
                json.dumps({"version": 3, "source_kind": "local", "source_title": "SingleSong"}),
                encoding="utf-8",
            )

            patches = self._patch_root(fake_root)
            try:
                # 1. Forbidden paths rejected
                with self.assertRaises(ValueError):
                    common.validate_job_root(fake_root)
                with self.assertRaises(ValueError):
                    common.validate_job_root(fake_root / "src")
                with self.assertRaises(ValueError):
                    common.validate_job_root(fake_root / "cache")

                # 2. Save custom default output dir -> create_job(parent=None) MUST use it!
                common.save_output_directory(custom_root)
                self.assertEqual(common.output_directory(), custom_root.resolve())

                audio_file = base / "demo.wav"
                sf.write(str(audio_file), np.zeros((4410, 2), dtype=np.float32), 44100)
                created = pipeline.create_job(
                    local_music=str(audio_file),
                    voice_mode="single",
                    recognize_lyrics=False,
                    parent=None,
                )
                self.assertEqual(created.parent.resolve(), custom_root.resolve())
                self.assertIn(created.resolve(), common.job_directories())
                self.assertEqual(task_store.record(created)["path"], created.resolve())

                # 3. Register external parent folder & single task folder
                info_root = common.register_job_folder(orphan_parent)
                self.assertEqual(info_root["kind"], "root")
                self.assertEqual(info_root["found"], 1)
                info_single = common.register_job_folder(single_job)
                self.assertEqual(info_single["kind"], "job")

                # 4. Wipe volatile cache/ui-state.json -> durable config.json keeps all registered folders!
                ui_state_path = fake_root / "cache" / "ui-state.json"
                if ui_state_path.exists():
                    ui_state_path.unlink()
                found = set(common.job_directories())
                self.assertIn(created.resolve(), found)
                self.assertIn(orphan_job.resolve(), found)
                self.assertIn(single_job.resolve(), found)

                # 5. Reset output directory restores default jobs while keeping custom_root registered
                restored = common.reset_output_directory()
                self.assertEqual(restored, (fake_root / "jobs").resolve())
                self.assertIn(created.resolve(), common.job_directories())

                # 6. Unregister custom root works without deleting files on disk; default root refused
                with self.assertRaises(ValueError):
                    common.unregister_job_root(fake_root / "jobs")
                self.assertTrue(common.unregister_job_root(orphan_parent))
                self.assertTrue(orphan_job.is_dir())
                self.assertNotIn(orphan_job.resolve(), common.job_directories())

                # 7. Missing/offline root in config does not crash job_directories or registered_job_roots
                cfg = common.load_config(False)
                from vwa.app.vwa_config import save_config_changes
                save_config_changes(
                    {"registered_job_roots": [*cfg.get("registered_job_roots", []), str(base / "offline_drive_missing")]},
                    fake_root,
                )
                roots_view = common.registered_job_roots()
                offline = [row for row in roots_view if "offline_drive_missing" in row["path"]]
                self.assertEqual(len(offline), 1)
                self.assertFalse(offline[0]["exists"])
                self.assertTrue(offline[0]["removable"])
                _ = common.job_directories()  # must not raise
            finally:
                for p in reversed(patches):
                    p.stop()


if __name__ == '__main__':
    unittest.main()
