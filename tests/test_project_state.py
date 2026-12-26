"""v3 state is read in place and a v4 song is portable across directories."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from vwa.app.vwa_config import load_validated_config, save_config_changes
from vwa.state import legacy_reader, project_state
from vwa.state.ui_state import load_ui_state, save_last_route


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


class ProjectStateTests(unittest.TestCase):
    def test_v3_files_survive_read_and_explicit_save(self):
        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            job = root / 'jobs' / 'old'
            config = root / 'config.json'
            status = job / 'status.json'
            preset = root / 'user-presets' / 'singing' / 'my-style.json'
            write(config, {'schema_version': 2, 'theme': 'dark', 'unknown': {'keep': True}})
            write(root / 'cache/workspace.json', {'appearance': {'ui_language': 'ja', 'ui_scale': 115}})
            write(root / 'cache/ui-state.json', {'last_route': 'chorus'})
            write(status, {'state': 'done', 'steps': {'midi': {'state': 'done'}}, 'extra': [1, 2]})
            write(job / 'request.json', {'source_kind': 'local', 'source_title': '老歌', 'input_file': 'input/source.wav'})
            write(preset, {'name': '原风格', 'payload': {'unrecognized': ['keep']}})
            old_bytes = {path: path.read_bytes() for path in (config, status, preset, job / 'request.json')}

            cfg, _ = load_validated_config(root)
            self.assertEqual(cfg['general']['language'], 'ja')
            self.assertEqual(cfg['general']['ui_scale'], 1.15)
            self.assertEqual(load_ui_state(root)['last_page'], 'chorus')
            song = project_state.read_project(job)
            self.assertEqual(song['title'], '老歌')
            self.assertEqual(song['preparation']['status'], 'done')
            self.assertEqual(song['preparation']['processor']['extra'], [1, 2])
            self.assertEqual(dict(legacy_reader.read_presets(preset.parents[1]))[preset]['payload'],
                             {'unrecognized': ['keep']})
            self.assertFalse((job / project_state.PROJECT_FILE).exists())
            self.assertEqual(old_bytes, {path: path.read_bytes() for path in old_bytes})

            save_config_changes({'theme': 'system'}, root)
            save_last_route('tuning', root)
            project_state.update_project(job, {'mixdown': {'master': {'target_lufs': -16}}})
            new = json.loads(config.read_bytes())
            self.assertEqual(new['schema_version'], 4)
            self.assertEqual(new['general']['theme'], 'system')
            self.assertEqual(new['unknown'], {'keep': True})
            self.assertEqual((root / 'config.json.v2.bak').read_bytes(), old_bytes[config])
            self.assertEqual(status.read_bytes(), old_bytes[status])
            self.assertEqual(preset.read_bytes(), old_bytes[preset])

    def test_entire_song_moves_with_all_stage_paths(self):
        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder).resolve()
            job = root / 'first' / 'song'
            audio = job / 'audio' / 'dry.wav'
            audio.parent.mkdir(parents=True)
            audio.write_bytes(b'wave fixture')
            outside = root / 'external.wav'
            changes = {
                'source': {'media_path': str(audio)},
                'preparation': {'stems': {'lead': str(audio)}},
                'tuning': {'reference_vocal_path': str(audio), 'manual_overrides': {'note': .5}},
                'chorus': {'tracks': [{'audio_path': str(audio), 'offset_ms': 25}]},
                'mixdown': {'tracks': [{'path': str(audio), 'gain': -2}]},
                'delivery': {'mix_audio_path': str(audio), 'last_pack_dir': str(audio.parent)},
                'linked_external_files': [{'path': str(outside), 'stage': 'stems'}],
            }
            saved = project_state.update_project(job, changes)
            self.assertEqual(saved['preparation']['stems']['lead'], 'audio/dry.wav')
            project_state.save_preparation_status(job, {'state': 'running', 'steps': {}})
            project_state.save_preparation_status(job, {'state': 'done', 'steps': {}})
            copy = root / 'second' / 'working copy'
            before_move = project_state.read_project(job)
            copy.parent.mkdir()
            job.rename(copy)
            self.assertFalse(job.exists())
            loaded = project_state.read_project(copy)
            self.assertEqual(loaded, before_move)
            resolved = project_state.resolve_paths(copy, loaded)
            expected = copy / 'audio' / 'dry.wav'
            for candidate in (resolved['source']['media_path'], resolved['preparation']['stems']['lead'],
                              resolved['tuning']['reference_vocal_path'], resolved['chorus']['tracks'][0]['audio_path'],
                              resolved['mixdown']['tracks'][0]['path'], resolved['delivery']['mix_audio_path']):
                self.assertEqual(Path(candidate), expected)
            self.assertEqual(Path(resolved['delivery']['last_pack_dir']), expected.parent)
            self.assertEqual(resolved['tuning']['manual_overrides'], {'note': .5})
            self.assertEqual(resolved['chorus']['tracks'][0]['offset_ms'], 25)
            self.assertEqual(project_state.resolve_path(copy, loaded['mixdown']['tracks'][0]['path']).read_bytes(),
                             b'wave fixture')
            self.assertEqual(loaded['linked_external_files'][0]['path'], str(outside))
            self.assertEqual(project_state.read_preparation_status(copy)['state'], 'done')


if __name__ == '__main__':
    unittest.main()
