"""Synthetic coverage for Quick preparation preset save/apply/remove parity."""
import gc
import json
import os
import sys
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch
import wave

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP / 'src'))

from vwa.state.ui_state import load_ui_state
from vwa.preparation import preparation_commands as preparation
from vwa.tuning.preset_documents import PREPARATION_KEYS, PresetError
from vwa.state.preset_store import PresetStore
from vwa.preparation.workflow import DEFAULT_OPTIONS, REFERENCE_FLAGS, default_graph, request_options


class PreparationPresetTests(unittest.TestCase):
    def setUp(self):
        work = APP / 'work'
        work.mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix='preparation-presets-', dir=work))
        self.addCleanup(self._cleanup_root)
        self.library = PresetStore(self.root / 'library')
        self.legacy = {
            '旧版 · 日语字幕': {
                'graph': default_graph(True),
                'options': dict(DEFAULT_OPTIONS, language='ja'),
            }
        }

    def _cleanup_root(self):
        if self.root.parent != APP / 'work' or not self.root.name.startswith('preparation-presets-'):
            raise RuntimeError('Test cleanup path escaped its owned directory.')
        self.library = None
        gc.collect()
        for attempt in range(20):
            try:
                shutil.rmtree(self.root)
                return
            except FileNotFoundError:
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(.1 * (attempt + 1))

    @staticmethod
    def draft(name=None):
        value = preparation.PreparationDraft(music_path='C:/synthetic/current.wav')
        value = value.edit('input_mode', 'local')
        value = value.edit('source', 'private-source-token')
        value = value.edit('lyrics', 'private lyric text')
        value = value.edit('output_directory', 'C:/private/output')
        value = value.edit('target', 'subtitles')
        value = value.edit('language', 'ja')
        value = value.edit('voice_mode', 'single')
        value = value.edit('midi_steps', 32)
        value = value.edit('project_formats', ['svp'])
        value = value.edit('audio_formats', ['flac'])
        return value

    def test_reference_tiers_roundtrip_and_restore_legacy_options(self):
        from vwa.tuning.tuning_expression_helpers import REFERENCE_DETAIL_DEFAULTS
        from vwa.tuning.preset_documents import validate_document

        draft = preparation.PreparationDraft()
        self.assertEqual(draft.view['expression_tier'], 'pitch_only')
        for tier, pitch, reference in (('notes_only', False, False), ('full_reference', True, True),
                                       ('pitch_only', True, False)):
            draft = draft.edit('expression_tier', tier)
            self.assertIs(draft.view['export_pitch'], pitch)
            self.assertTrue(all(draft.view[key] is reference for key in REFERENCE_FLAGS))
        draft = draft.edit('expression_tier', 'full_reference').edit('dynamics_strength', .8)
        for name, default in REFERENCE_DETAIL_DEFAULTS.items():
            self.assertIs(draft.view[name], default)
            draft = draft.edit(name, not default)
        document = preparation.make_preset_document(draft, 'Reference setup')
        payload = document['payload']
        restored = preparation.apply_preset(preparation.PreparationDraft(), payload)
        self.assertEqual(restored.view['expression_tier'], 'full_reference')
        self.assertEqual(restored.view['dynamics_strength'], .8)
        for name, default in REFERENCE_DETAIL_DEFAULTS.items():
            self.assertIs(restored.view[name], not default)
        legacy = dict(payload['options'])
        for name in REFERENCE_DETAIL_DEFAULTS:
            legacy.pop(name)
        validate_document({**document, 'payload': {**payload, 'options': legacy}})
        legacy_options = preparation.apply_preset(draft, {**payload, 'options': legacy}).view
        for name, default in REFERENCE_DETAIL_DEFAULTS.items():
            self.assertIs(legacy_options[name], default)
        legacy.pop('expression_tier')
        legacy.update(export_pitch=False)
        self.assertEqual(preparation.apply_preset(draft, {**payload, 'options': legacy}).view['expression_tier'],
                         'notes_only')
        legacy['reference_voicing'] = True
        self.assertEqual(request_options(legacy)['expression_tier'], 'full_reference')
        self.assertEqual(request_options({})['expression_tier'], 'pitch_only')
        with self.assertRaises(ValueError):
            draft.edit('dynamics_strength', float('nan'))

    def test_wav_bit_depth_preferences(self):
        from vwa.preparation.workflow import validate_options

        draft = self.draft()
        self.assertEqual(validate_options({})['wav_bit_depth'], 'float32')
        with self.assertRaises(ValueError):
            draft.edit('wav_bit_depth', 'pcm8')
        with self.assertRaises(ValueError):
            validate_options({'wav_bit_depth': 'pcm8'})
        for depth in ('float32', 'pcm24', 'pcm16'):
            selected = draft.edit('wav_bit_depth', depth)
            payload = preparation.make_preset_document(selected, 'WAV')['payload']
            self.assertEqual(preparation.apply_preset(draft, payload).view['wav_bit_depth'], depth)
            self.assertEqual(request_options(selected.preferences())['wav_bit_depth'], depth)
            payload['options'].pop('wav_bit_depth')
            self.assertEqual(preparation.apply_preset(selected, payload).view['wav_bit_depth'], 'float32')

    def test_auto_harmony_preferences(self):
        draft = self.draft()
        self.assertEqual(draft.view['auto_harmony_mode'], 'none')
        with self.assertRaises(ValueError):
            draft.edit('auto_harmony_mode', 'upper_6th')
        for mode in ('upper_3rd', 'lower_3rd', 'dual_3rd', 'octave_up', 'octave_down'):
            selected = draft.edit('auto_harmony_mode', mode)
            payload = preparation.make_preset_document(selected, 'Harmony')['payload']
            self.assertEqual(preparation.apply_preset(draft, payload).view['auto_harmony_mode'], mode)
            self.assertEqual(request_options(selected.preferences())['auto_harmony_mode'], mode)
            payload['options'].pop('auto_harmony_mode')
            self.assertEqual(preparation.apply_preset(selected, payload).view['auto_harmony_mode'], 'none')

    def local_entries(self):
        return [row for row in self.library.snapshot()['entries'] if not row['builtin']]

    def test_append_keeps_builtins_prior_saves_and_legacy_catalog(self):
        before = self.library.snapshot()
        first = preparation.append_preset(self.library, self.draft(), '合成准备一')
        second = preparation.append_preset(self.library, self.draft(), '合成准备二')

        after = self.library.snapshot()
        self.assertEqual(after['entries'][:len(before['entries'])], before['entries'])
        local = self.local_entries()
        self.assertEqual(len(local), 2)
        self.assertEqual({row['id'] for row in local},
                         {first['entry']['id'], second['entry']['id']})
        self.assertNotEqual(first['entry']['id'], second['entry']['id'])

        entries = preparation.preset_catalog(after, self.legacy)
        self.assertEqual(sum(row['type'] == 'preparation' for row in before['entries']), 4)
        self.assertEqual(sum(row['type'] == 'preparation' for row in after['entries']), 6)
        self.assertTrue(any(row['source'] == 'legacy' and row['preset_name'] == '旧版 · 日语字幕'
                            for row in entries))
        self.assertTrue(all(not row['removable'] for row in entries if row['builtin']))
        self.assertTrue(all(row['removable'] for row in entries if not row['builtin']))

    def test_document_is_portable_and_apply_retains_current_inputs(self):
        added = preparation.append_preset(self.library, self.draft(), '合成应用')
        document = self.library.get_document(added['entry']['id'], added['entry']['version'])
        self.assertEqual(document['type'], 'preparation')
        self.assertEqual(set(document['payload']['options']), set(PREPARATION_KEYS))
        self.assertIn('subtitles', document['payload']['graph']['nodes'])
        rendered = repr(document)
        self.assertNotIn('private-source-token', rendered)
        self.assertNotIn('private lyric text', rendered)
        self.assertNotIn('C:/private/output', rendered)
        self.assertNotIn('current.wav', rendered)

        current = preparation.PreparationDraft(music_path='D:/keep/song.wav')
        current = current.edit('input_mode', 'local')
        current = current.edit('source', 'keep-source')
        current = current.edit('lyrics', 'keep lyrics')
        current = current.edit('reference_mode', 'netease')
        applied = preparation.apply_preset(current, document['payload'])
        self.assertEqual(applied.music_path, 'D:/keep/song.wav')
        self.assertEqual(applied.view['source'], 'keep-source')
        self.assertEqual(applied.view['lyrics'], 'keep lyrics')
        self.assertEqual(applied.view['reference_mode'], 'netease')
        self.assertEqual(applied.view['target'], 'subtitles')
        self.assertEqual(applied.view['language'], 'ja')
        self.assertEqual(applied.view['midi_steps'], 32)

    def test_remove_only_selected_user_row_and_reject_builtin(self):
        first = preparation.append_preset(self.library, self.draft(), '删除目标')
        second = preparation.append_preset(self.library, self.draft(), '保留目标')
        preparation.remove_preset(self.library, first['entry']['id'], first['entry']['version'])

        after = self.library.snapshot()
        local = [row for row in after['entries'] if not row['builtin']]
        self.assertEqual([row['id'] for row in local], [second['entry']['id']])
        catalog = preparation.preset_catalog(after, self.legacy)
        self.assertTrue(any(row['source'] == 'legacy' for row in catalog))
        builtin = next(row for row in catalog if row['builtin'])
        self.assertFalse(builtin['removable'])

        with self.assertRaises(PresetError) as caught:
            preparation.remove_preset(self.library, builtin['id'], builtin['version'])
        self.assertEqual(caught.exception.code, 'preset_builtin_readonly')

    def test_invalid_custom_name_is_rejected_before_write(self):
        revision = self.library.snapshot()['revision']
        with self.assertRaises(ValueError):
            preparation.append_preset(self.library, self.draft(), '内置 · 不允许')
        self.assertEqual(self.library.snapshot()['revision'], revision)

    def test_restart_settings_persist_choices_but_not_song_or_lyrics(self):
        root = self.root
        configured = self.draft()
        configured = configured.edit('input_mode', 'bilibili')
        configured = configured.edit('dml_adapter', 2)
        configured = configured.edit('cpu_threads', 8)
        configured = configured.edit('advanced_expanded', True)
        with (patch.object(preparation, 'ROOT', root),
              patch.object(preparation, 'workspace_state', side_effect=lambda: load_ui_state(root))):
            preparation.save_draft_settings(configured)
            saved = json.loads((root / 'cache/ui-state.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['quick_preparation']['options']['dml_adapter'], 2)
            self.assertEqual(saved['quick_preparation']['options']['cpu_threads'], 8)
            serialized = json.dumps(saved, ensure_ascii=False)
            self.assertNotIn('private-source-token', serialized)
            self.assertNotIn('private lyric text', serialized)
            self.assertNotIn('current.wav', serialized)
            self.assertEqual(saved['quick_preparation']['output_directory'], '')

            # Simulate a legacy ui-state.json carrying a stale per-run output override:
            # restore_draft_settings must automatically revert it to Settings default ('').
            saved['quick_preparation']['output_directory'] = 'C:/stale/old-vwa/jobs'
            (root / 'cache/ui-state.json').write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
            restored = preparation.restore_draft_settings(preparation.PreparationDraft())
        self.assertEqual(restored.view['dml_adapter'], 2)
        self.assertEqual(restored.view['cpu_threads'], 8)
        self.assertTrue(restored.view['advanced_expanded'])
        self.assertEqual(restored.view['language'], 'ja')
        self.assertEqual(restored.view['target'], 'subtitles')
        self.assertEqual(restored.view['output_directory'], '')
        self.assertEqual(restored.view['input_mode'], 'bilibili')
        self.assertEqual(restored.music_path, '')
        self.assertEqual(restored.view['source'], '')
        self.assertEqual(restored.view['lyrics'], '')

    def test_intermediate_bpm_keeps_last_valid_settings(self):
        root = self.root
        valid = preparation.PreparationDraft().edit('cpu_threads', 4)
        with patch.object(preparation, 'ROOT', root):
            preparation.save_draft_settings(valid)
            previous = load_ui_state(root)
            preparation.save_draft_settings(valid.edit('bpm', '12e'))
        self.assertEqual(load_ui_state(root), previous)

    def test_inference_choices_are_bounded(self):
        value = preparation.PreparationDraft().edit('dml_adapter', 3).edit('cpu_threads', 16)
        self.assertEqual(value.view['dml_adapter'], 3)
        self.assertEqual(value.view['cpu_threads'], 16)
        # Wave U3 (PF-5): cpu_threads clamps to max(64, os.cpu_count() or 64) instead of hard-failing at 65.
        clamped = preparation.PreparationDraft().edit('cpu_threads', 999)
        self.assertEqual(clamped.view['cpu_threads'], max(64, os.cpu_count() or 64))
        invalid = (('dml_adapter', True), ('dml_adapter', -1), ('cpu_threads', True),
                   ('cpu_threads', -1))
        for name, item in invalid:
            with self.subTest(name=name, item=item), self.assertRaises(ValueError):
                preparation.PreparationDraft().edit(name, item)

    @staticmethod
    def write_wav(path, *, channels=1):
        with wave.open(str(path), 'wb') as stream:
            stream.setparams((channels, 2, 16000, 0, 'NONE', 'not compressed'))
            stream.writeframes(bytes(320 * channels))
        return path

    def test_wav_set_is_validated_before_command_side_effects(self):
        root = self.root
        source = self.write_wav(root / 'source.wav')
        lead = self.write_wav(root / 'lead.wav')
        backing = self.write_wav(root / 'backing.wav')
        broken = root / 'instrumental.wav'
        broken.write_bytes(b'not a wav file')
        output = root / 'jobs'
        value = preparation.PreparationDraft(music_path=str(source))
        value = value.edit('input_mode', 'local')
        value = value.edit('output_directory', str(output))
        value = value.edit('voice_mode', 'import')
        value = value.set_stem('lead', str(lead))
        value = value.set_stem('backing', str(backing))
        value = value.set_stem('instrumental', str(broken))
        with self.assertRaisesRegex(ValueError, '完整 WAV'):
            preparation.create_from_draft(value)
        self.assertFalse(output.exists())

        # Wave U3 (PF-2): stems accept any FFmpeg-readable audio format (.mp3/.flac/.m4a/etc.),
        # while non-audio extensions (e.g. .txt) remain rejected.
        not_audio = root / 'instrumental.txt'
        not_audio.write_bytes(b'fake')
        value = value.set_stem('instrumental', str(not_audio))
        with self.assertRaisesRegex(ValueError, '格式不受支持'):
            preparation.validate_imported_stems(value)

        value = value.set_stem('instrumental', str(self.write_wav(root / 'instrumental-ok.wav')))
        validated = preparation.validate_imported_stems(value)
        self.assertEqual(set(validated), {'lead', 'backing', 'instrumental'})

    def test_full_reference_supports_individual_parameter_toggles(self):
        draft = preparation.PreparationDraft().edit('expression_tier', 'full_reference')
        self.assertTrue(all(draft.view[k] for k in REFERENCE_FLAGS))
        draft = draft.edit('reference_tension', False).edit('reference_voicing', False)
        self.assertEqual(draft.view['expression_tier'], 'full_reference')
        self.assertTrue(draft.view['reference_dynamics'])
        self.assertTrue(draft.view['reference_breathiness'])
        self.assertFalse(draft.view['reference_tension'])
        self.assertFalse(draft.view['reference_voicing'])
        # Unchecking every parameter automatically steps down to pitch_only
        for key in REFERENCE_FLAGS:
            if draft.view[key]:
                draft = draft.edit(key, False)
        self.assertEqual(draft.view['expression_tier'], 'pitch_only')
        self.assertTrue(draft.view['export_pitch'])

    def test_breath_alone_keeps_reference_mapping_enabled(self):
        from vwa.preparation.workflow import requires_world
        draft = preparation.PreparationDraft().edit('expression_tier', 'pitch_only')
        draft = draft.edit('reference_auto_breath', True)
        self.assertEqual(draft.view['expression_tier'], 'full_reference')
        self.assertFalse(any(draft.view[key] for key in REFERENCE_FLAGS))
        self.assertFalse(requires_world({**draft.view, 'project_formats': ['svp']}))
        draft = draft.edit('reference_dynamics', True).edit('reference_dynamics', False)
        self.assertEqual(draft.view['expression_tier'], 'full_reference')
        self.assertEqual(draft.edit('reference_auto_breath', False).view['expression_tier'], 'pitch_only')


if __name__ == '__main__':
    unittest.main(verbosity=2)
