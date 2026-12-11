"""Verify Cantonese (yue) preparation options, exports, signatures, and quality guards."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for path in (str(SRC), str(APP)):
    if path not in sys.path:
        sys.path.insert(0, path)

from vwa.analysis import transcription_quality as quality
from vwa.app.common import clean_lyrics, legacy_midi_signature
from vwa.app.dependency_profiles import task_features
from vwa.formats.project_exports import SVP_LANGUAGES, project_output_options
from vwa.preparation.pipeline import create_job
from vwa.preparation.preparation_commands import (
    PreparationDraft, create_from_draft, selected_component_issues,
)
from vwa.preparation.preparation_languages import LANGUAGES, PROFILES, QWEN_FEATURE, lyric_output_mode
from vwa.preparation.workflow import validate_options


class CantonesePreparationTests(unittest.TestCase):
    def test_language_profile_options_and_export_mappings(self):
        self.assertIn('yue', LANGUAGES)
        self.assertIn('yue', PROFILES)
        self.assertEqual(PROFILES['yue'].asr_feature, QWEN_FEATURE)
        self.assertEqual(SVP_LANGUAGES['yue'], 'cantonese')
        self.assertEqual(
            project_output_options('svp', 'yue'),
            {'down_sample': 0, 'language_override': 'cantonese', 'version_compatibility': 135},
        )
        self.assertEqual(
            project_output_options('svp', 'yue', svp_version='sv2_native'),
            {'down_sample': 5, 'language_override': 'cantonese', 'version_compatibility': 182},
        )
        self.assertEqual(project_output_options('vprx', 'yue'), {'default_lang_id': 4})

        opts = validate_options({'language': 'yue', 'yue_lyric_mode': 'jyutping'})
        self.assertEqual(opts['language'], 'yue')
        self.assertEqual(opts['yue_lyric_mode'], 'jyutping')
        with self.assertRaises(ValueError):
            validate_options({'language': 'yue', 'yue_lyric_mode': 'pinyin'})

        self.assertEqual(lyric_output_mode({'language': 'yue'}, lambda _k, d: d), 'hanzi')
        self.assertEqual(
            lyric_output_mode({'language': 'yue', 'yue_lyric_mode': 'jyutping'}, lambda _k, d: d),
            'jyutping',
        )
        with self.assertRaises(ValueError):
            lyric_output_mode({'language': 'yue', 'yue_lyric_mode': 'invalid'}, lambda _k, d: d)

    def test_draft_job_creation_dependencies_and_cache_signature(self):
        with tempfile.TemporaryDirectory(dir=APP, prefix='vwa-yue-prep-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            audio = root / 'cantonese.wav'
            sr = 44100
            sf.write(audio, 0.2 * np.sin(np.arange(sr) * (2 * np.pi * 262 / sr)), sr)

            draft = (
                PreparationDraft(music_path=str(audio), voice_mode='single')
                .edit('language', 'yue')
                .edit('yue_lyric_mode', 'jyutping')
                .edit('lyrics', '海闊天空，喜歡妳！')
                .edit('output_directory', str(root / 'tasks'))
            )
            self.assertEqual(clean_lyrics('海闊天空，喜歡妳！', language='yue'), '海闊天空喜歡妳')

            with (patch('vwa.analysis.expression_component.status', return_value={'ready': True}),
                  patch('vwa.app.feature_components.status', return_value={'ready': False}),
                  patch('vwa.app.vwa_paths.resolve_component_path', side_effect=lambda rel: root / rel)):
                issues = selected_component_issues(draft)
                self.assertTrue(any('Qwen3-ASR' in item for item in issues))
                self.assertFalse(any('日语读音模型' in item for item in issues))

            tifa_marker = root / 'dependencies/vocal2midi2/models/tifa-1.0-onnx/model.onnx'
            tifa_marker.parent.mkdir(parents=True)
            tifa_marker.touch()
            with (patch('vwa.analysis.expression_component.status', return_value={'ready': True}),
                  patch('vwa.app.feature_components.status', return_value={'ready': True}),
                  patch('vwa.app.vwa_paths.resolve_component_path', side_effect=lambda rel: root / rel)):
                self.assertEqual(selected_component_issues(draft), [])
                job = create_from_draft(draft.edit('export_pitch', False))

            request = json.loads((job / 'request.json').read_text(encoding='utf-8'))
            self.assertEqual(request['language'], 'yue')
            self.assertEqual(request['yue_lyric_mode'], 'jyutping')
            self.assertEqual(request['lyrics'], '海闊天空喜歡妳')

            features = task_features(request, {'midi'})
            self.assertTrue({'tifa', QWEN_FEATURE} <= features)
            self.assertNotIn('japanese', features)
            self.assertNotIn('kashi-g2p', features)

            (job / 'audio').mkdir(parents=True, exist_ok=True)
            sf.write(job / 'audio' / 'vocals.wav', np.zeros(sr // 2, dtype=np.float32), sr)
            sig_jp = legacy_midi_signature(job, request, 'vocals')
            sig_hz = legacy_midi_signature(job, {**request, 'yue_lyric_mode': 'hanzi'}, 'vocals')
            self.assertNotEqual(sig_jp, sig_hz)

            # Mandarin jobs do not gain extraneous yue_lyric_mode keys in request.json
            zh_job = create_job(local_music=audio, language='zh', parent=root / 'tasks', remember=False)
            zh_request = json.loads((zh_job / 'request.json').read_text(encoding='utf-8'))
            self.assertNotIn('yue_lyric_mode', zh_request)

    def test_transcription_quality_supports_cantonese_unvoiced_and_boundaries(self):
        self.assertIn('yue', quality._UNVOICED_PHONES)
        self.assertIn('p', quality._UNVOICED_PHONES['yue'])
        self.assertIn('c', quality._UNVOICED_PHONES['yue'])

        class FakeGame:
            _NON_SINGABLE_WORD_TOKENS = {'SP', 'AP'}

            @staticmethod
            def _find_word_nucleus_start(word, language):
                self.assertEqual(language, 'yue')
                return word.start + 0.01

        words = [
            SimpleNamespace(text='海', start=0.0, end=0.25),
            SimpleNamespace(text='闊', start=0.25, end=0.50),
        ]
        self.assertEqual(quality.alignment_coverage(words, FakeGame, language='yue'), 2)


if __name__ == '__main__':
    unittest.main()
