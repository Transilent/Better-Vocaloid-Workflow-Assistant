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

    def test_bridge_discover_and_open_project_modes(self):
        with tempfile.TemporaryDirectory(prefix='vwa-tl-bridge-') as td:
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
        with tempfile.TemporaryDirectory(prefix='vwa-tl-rt-') as td:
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
