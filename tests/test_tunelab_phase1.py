"""Tests for TuneLab Phase 1 integration (.tlpx/.tlp registration, conversion, PV lyrics, and CLI/GUI bridge)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from vwa.delivery import pv_lyrics
from vwa.formats import conversion_registry, project_exports, project_io, tunelab_bridge
from vwa.preparation import preparation_commands
from vwa.state import project_state, task_contract
from vwa.tuning import preset_documents
from vwa.ui import quick_results


class TuneLabPhase1Tests(unittest.TestCase):
    def test_tlpx_and_tlp_registered_consistently(self):
        for fmt, ext in (('tlpx', '.tlpx'), ('tlp', '.tlp')):
            self.assertIn(fmt, conversion_registry.SPECS_BY_ID)
            self.assertIn(fmt, conversion_registry.CONVERTER_REGISTRY)
            self.assertEqual(conversion_registry.EXTENSION_TO_FORMAT.get(ext), fmt)
            self.assertIn(fmt, project_io.PROJECT_FORMATS)
            self.assertIn(ext, quick_results.OPENABLE_SUFFIXES)
            self.assertIn(ext, pv_lyrics.ALL_LYRIC_SOURCE_EXTENSIONS)
        self.assertEqual(project_exports.project_output_options('tlpx', 'zh'), {'version_compatibility': 1})

    def test_all_project_formats_unified_across_contract_state_presets_and_results(self):
        for fmt in project_io.PROJECT_FORMATS:
            suffix = conversion_registry.SPECS_BY_ID[fmt].extensions[0]
            rel = f'exports/voices{suffix}'
            role = task_contract._role(rel)
            expected_role = 'midi' if suffix == '.mid' else 'editor_project'
            self.assertEqual(role, expected_role, f'{fmt} ({rel}) role mismatch')
            self.assertIn(suffix, project_state.PREPARATION_SCORE_SUFFIXES, f'{fmt} missing in PREPARATION_SCORE_SUFFIXES')
            self.assertIn(suffix, quick_results.OPENABLE_SUFFIXES, f'{fmt} missing in OPENABLE_SUFFIXES')
            draft = preparation_commands.PreparationDraft().edit('project_formats', [fmt])
            doc = preparation_commands.make_preset_document(draft, f'Preset {fmt}')
            preset_documents.validate_document(doc)
            self.assertEqual(doc['payload']['options']['project_formats'], [fmt])

    def test_tlpx_only_and_svp_only_exports_isolate_intermediate_midi_files(self):
        for fmt, suffix in (('tlpx', '.tlpx'), ('svp', '.svp')):
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory(prefix=f'vwa-export-{fmt}-', ignore_cleanup_errors=True) as td:
                job = Path(td) / 'demo-song'
                (job / 'audio').mkdir(parents=True)
                (job / 'midi' / 'lead').mkdir(parents=True)
                (job / 'exports').mkdir(parents=True)
                (job / 'audio' / 'lead.wav').write_bytes(b'RIFF')
                (job / 'midi' / 'lead' / 'lead.ustx').write_text('name: lead\n', encoding='utf-8')
                (job / 'midi' / 'lead' / 'lead.mid').write_bytes(b'MThd')
                exported = job / 'exports' / f'voices{suffix}'
                exported.write_bytes(b'\xa0' if fmt == 'tlpx' else b'{}')

                request = {
                    'source_title': 'Demo Song',
                    'voice_mode': 'single',
                    'project_formats': [fmt],
                    'prepare_only': False,
                }
                manifest = {
                    'state': 'completed',
                    'artifacts': [
                        {'path': 'audio/lead.wav', 'state': 'active'},
                        {'path': 'midi/lead/lead.ustx', 'state': 'active'},
                        {'path': 'midi/lead/lead.mid', 'state': 'active'},
                        {'path': f'exports/voices{suffix}', 'state': 'active'},
                    ],
                }
                (job / 'request.json').write_text(json.dumps(request), encoding='utf-8')
                (job / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
                (job / 'status.json').write_text(
                    json.dumps({'state': 'done', 'current_stage': 'export'}),
                    encoding='utf-8',
                )
                task_contract.index_stage(job, 'audio', ['audio/lead.wav'])
                task_contract.index_stage(job, 'midi', ['midi/lead/lead.ustx', 'midi/lead/lead.mid'])
                task_contract.index_stage(job, 'exports', [f'exports/voices{suffix}'])

                # 1. project_state records ONLY the exported project, not midi/lead/lead.ustx
                state = project_state.read_project(job)
                self.assertEqual(state['preparation']['projects'], [f'exports/voices{suffix}'])

                # 2. quick_song_workspace & quick_history (Qt6-dependent; run whenever PySide6 is provisioned)
                try:
                    from vwa.ui import quick_history, quick_song_workspace
                except ImportError:
                    quick_history = quick_song_workspace = None
                if quick_song_workspace is not None:
                    resolved_state = project_state.resolve_paths(job, state)
                    stages = {section['stage']: [Path(item['path']).resolve() for item in section['files']]
                              for section in quick_song_workspace._song_files(job, resolved_state)}
                    self.assertIn(exported.resolve(), stages.get('tuning', []))
                    self.assertNotIn((job / 'midi' / 'lead' / 'lead.ustx').resolve(), stages.get('tuning', []))
                    self.assertNotIn((job / 'midi' / 'lead' / 'lead.mid').resolve(), stages.get('tuning', []))
                if quick_history is not None:
                    self.assertIn(suffix, quick_history.SCORES)
                    groups = {group['title']: [Path(item['path']).resolve() for item in group['files']]
                              for group in quick_history._group_rows(job)}
                    self.assertEqual(groups.get('虚拟歌手工程与调音'), [exported.resolve()])
                    self.assertIn((job / 'midi' / 'lead' / 'lead.ustx').resolve(), groups.get('素材与分轨', []))
                    self.assertIn((job / 'midi' / 'lead' / 'lead.mid').resolve(), groups.get('素材与分轨', []))

                # 4. task_contract + quick_results._delivery expose exports/voices.<ext> as openable editor_project
                rows = task_contract.inspect(job)
                delivery, open_path = quick_results._delivery(job, 'awaiting_tuning', rows)
                self.assertIn(exported.resolve(), [Path(item['path']).resolve() for item in delivery])
                self.assertEqual(Path(open_path).resolve(), exported.resolve())
                exported_row = next(row for row in rows if Path(row['path']).resolve() == exported.resolve())
                self.assertEqual(exported_row['role'], 'editor_project')
                self.assertTrue(quick_results._artifact(job, exported_row)['openable'])

    def test_save_preparation_status_two_stage_and_legacy_410_purification(self):
        with tempfile.TemporaryDirectory(prefix='vwa-two-stage-', ignore_cleanup_errors=True) as td:
            job = Path(td) / 'two-stage-song'
            (job / 'audio').mkdir(parents=True)
            (job / 'midi' / 'lead').mkdir(parents=True)
            (job / 'exports').mkdir(parents=True)
            (job / 'audio' / 'lead.wav').write_bytes(b'RIFF')
            (job / 'midi' / 'lead' / 'lead.ustx').write_text('name: lead\n', encoding='utf-8')
            (job / 'midi' / 'lead' / 'lead.mid').write_bytes(b'MThd')
            request = {'source_title': 'Two Stage', 'voice_mode': 'single', 'project_formats': ['svp']}
            (job / 'request.json').write_text(json.dumps(request), encoding='utf-8')
            task_contract.index_stage(job, 'audio', ['audio/lead.wav'])
            task_contract.index_stage(job, 'midi', ['midi/lead/lead.ustx', 'midi/lead/lead.mid'])

            # Stage 1: midi finishes before exports has run -> must NOT stick midi/* into preparation.projects
            project_state.save_preparation_status(job, {'state': 'running', 'current_stage': 'midi'})
            mid_state = project_state.read_project(job)
            self.assertEqual(mid_state['preparation']['projects'], [])

            # Stage 2: exports finishes -> preparation.projects records ONLY exports/voices.svp
            (job / 'exports' / 'voices.svp').write_text('{}', encoding='utf-8')
            task_contract.index_stage(job, 'exports', ['exports/voices.svp'])
            project_state.save_preparation_status(job, {'state': 'done', 'current_stage': 'exports'})
            done_state = project_state.read_project(job)
            self.assertEqual(done_state['preparation']['projects'], ['exports/voices.svp'])

            # Legacy 4.1.0 project.vwa.json with polluted midi/* alongside exports/voices.svp is purified
            raw = json.loads((job / project_state.PROJECT_FILE).read_text(encoding='utf-8'))
            raw['preparation']['projects'] = ['midi/lead/lead.ustx', 'midi/lead/lead.mid', 'exports/voices.svp']
            (job / project_state.PROJECT_FILE).write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
            self.assertEqual(project_state.read_project(job)['preparation']['projects'], ['exports/voices.svp'])
            project_state.save_preparation_status(job, {'state': 'done', 'current_stage': 'exports'})
            persisted = json.loads((job / project_state.PROJECT_FILE).read_text(encoding='utf-8'))
            self.assertEqual(persisted['preparation']['projects'], ['exports/voices.svp'])

    def test_bridge_discover_and_open_project_modes(self):
        with tempfile.TemporaryDirectory(prefix='vwa-tl-bridge-', ignore_cleanup_errors=True) as td:
            root = Path(td)
            gui = root / ('TuneLab.exe' if tunelab_bridge._GUI_NAME.endswith('.exe') else 'TuneLab')
            cli = root / tunelab_bridge._CLI_NAME
            proj = root / 'song.tlpx'
            gui.write_bytes(b'MZ')
            cli.write_bytes(b'MZ')
            proj.write_bytes(b'\xa0')

            found = tunelab_bridge.discover(str(gui))
            self.assertTrue(found['available'])
            self.assertEqual(Path(found['gui']), gui)
            self.assertEqual(Path(found['cli']), cli)

            # 1. CLI attaches to running TuneLab (exit 0)
            ok_proc = subprocess.CompletedProcess([], 0, stdout='{"ok": true}', stderr='')
            with patch.object(subprocess, 'run', return_value=ok_proc):
                res = tunelab_bridge.open_project(proj, configured_path=str(gui))
            self.assertEqual((res['ok'], res['mode']), (True, 'cli_attached'))

            # 2. Running TuneLab has unsaved changes -> never force-overwrite
            dirty_proc = subprocess.CompletedProcess([], 1, stdout='{"error": "unsaved_changes"}', stderr='')
            with patch.object(subprocess, 'run', return_value=dirty_proc), patch.object(subprocess, 'Popen') as popen:
                res = tunelab_bridge.open_project(proj, configured_path=str(gui))
            self.assertEqual((res['ok'], res['mode']), (False, 'unsaved_changes'))
            popen.assert_not_called()

            # 3. CLI exit 3 (not reachable) -> launches GUI with file argument
            off_proc = subprocess.CompletedProcess([], 3, stdout='', stderr='not running')
            with patch.object(subprocess, 'run', return_value=off_proc), patch.object(subprocess, 'Popen') as popen:
                res = tunelab_bridge.open_project(proj, configured_path=str(gui))
            self.assertEqual((res['ok'], res['mode']), (True, 'gui_launch'))
            popen.assert_called_once()
            self.assertEqual(Path(popen.call_args[0][0][0]), gui)
            self.assertEqual(Path(popen.call_args[0][0][1]), proj.resolve())

    def test_tlpx_roundtrip_remove_pitch_pv_lyrics_and_real_cli_if_present(self):
        from vwa.app.common import ROOT, bundled_export_module

        try:
            converters, Project, SingingTrack, _ = project_io.library()
        except FileNotFoundError:
            self.skipTest('Bundled export runtime not present')

        from libresvip.model.base import Note, ParamCurve, Point, Points, SongTempo, TimeSignature
        proj = Project(
            song_tempo_list=[SongTempo(position=0, bpm=120.0)],
            time_signature_list=[TimeSignature(bar_index=0, numerator=4, denominator=4)],
            track_list=[
                SingingTrack(
                    title='Lead',
                    note_list=[
                        Note(start_pos=480, length=480, key_number=60, lyric='你'),
                        Note(start_pos=960, length=480, key_number=62, lyric='好'),
                    ],
                    edited_params={
                        'pitch': ParamCurve(points=Points(root=[
                            Point.start_point(-100),
                            Point(x=2400, y=6000),
                            Point(x=2880, y=6050),
                            Point.end_point(-100),
                        ])),
                    },
                )
            ],
        )
        with tempfile.TemporaryDirectory(prefix='vwa-tl-rt-', ignore_cleanup_errors=True) as td:
            tdir = Path(td)
            p_tlpx = tdir / 'demo.tlpx'
            p_tlp = tdir / 'demo.tlp'
            converters['tlpx']().dump(p_tlpx, proj, {'version_compatibility': 1})
            converters['tlp']().dump(p_tlp, proj, {})

            # PV lyrics extraction from .tlpx and .tlp
            cues_x = pv_lyrics.load_timed_cues(p_tlpx)
            cues_j = pv_lyrics.load_timed_cues(p_tlp)
            self.assertIn('你', ''.join(c.text for c in cues_x))
            self.assertIn('你', ''.join(c.text for c in cues_j))

            # ensure_tlpx_project returns existing .tlpx unchanged and converts .ustx -> .tlpx
            self.assertEqual(tunelab_bridge.ensure_tlpx_project(p_tlpx), p_tlpx.resolve())
            p_ustx = tdir / 'src.ustx'
            converters['ustx']().dump(p_ustx, proj, {})
            converted = tunelab_bridge.ensure_tlpx_project(p_ustx, tdir / 'out.tlpx')
            self.assertTrue(converted.is_file())

            # remove_pitch_data clears MIDI part pitch while keeping sequential key order
            project_exports.remove_pitch_data(p_tlpx, 'tlpx')
            cbor2 = bundled_export_module(ROOT, 'cbor2')
            decoded = cbor2.loads(p_tlpx.read_bytes())
            self.assertEqual(list(decoded.keys())[0], 'version')
            midi_part = decoded['tracks'][0]['parts'][0]
            part_keys = list(midi_part.keys())
            self.assertLess(part_keys.index('type'), part_keys.index('notes'))
            self.assertLess(part_keys.index('type'), part_keys.index('pitch'))
            self.assertEqual(midi_part['pitch'], [])

            project_exports.remove_pitch_data(p_tlp, 'tlp')
            decoded_j = json.loads(p_tlp.read_text(encoding='utf-8'))
            self.assertEqual(decoded_j['tracks'][0]['parts'][0]['pitch'], [])

            # If real TuneLab.Cli is installed, verify headless load of real_lead.ustx -> .tlpx!
            info = tunelab_bridge.discover()
            real_ustx = Path(r'C:\vwa\work\fixtures\harness-e2e\convert_projects\real_lead.ustx')
            if info['cli'] and real_ustx.is_file():
                real_tlpx = tunelab_bridge.ensure_tlpx_project(real_ustx, tdir / 'real_lead.tlpx')
                sandbox = tdir / 'tl_sandbox'
                sandbox.mkdir()
                status = tunelab_bridge.headless_project_status(real_tlpx, data_dir=sandbox)
                self.assertEqual(status.get('ppq'), 480)
                self.assertEqual(status['tracks'][0]['notes'], 380)


if __name__ == '__main__':
    unittest.main()
