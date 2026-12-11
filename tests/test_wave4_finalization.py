"""Wave 4 finalization tests: GPL pedalboard retirement, legacy migrator/manifest retirement,
lxml/expat xml_engine, LibreSvipSession, StageContext, worker_runner RPC, and build metadata."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for entry in (str(APP), str(SRC)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


class Wave4RetirementTests(unittest.TestCase):
    """Verify retired GPL Pedalboard and legacy migrator/source-files artifacts stay deleted."""

    def test_gpl_pedalboard_fully_retired(self):
        retired = (
            'tools/install_pedalboard_component.py',
            'components/pedalboard.json',
            'components/pedalboard-LICENSE.txt',
            'components/pedalboard-NOTICE.txt',
            'components/pedalboard-THIRD_PARTY_NOTICES.md',
            'packaging/requirements-pedalboard.lock.txt',
        )
        for rel in retired:
            self.assertFalse((APP / rel).exists(), f'Retired GPL Pedalboard artifact returned: {rel}')
        cat = json.loads((APP / 'components/catalog.json').read_text(encoding='utf-8-sig'))
        self.assertNotIn('pedalboard', cat.get('components', {}))

        from vwa.mixdown.mixdown_ffmpeg import MixdownError
        from vwa.mixdown.mixdown_native_core import resolve_mixdown_backend

        with self.assertRaises(MixdownError):
            resolve_mixdown_backend(environment={'VWA_MIXDOWN_ENGINE': 'pedalboard'})

    def test_legacy_migrator_bridge_and_source_files_json_retired(self):
        retired = (
            'src/vwa/app/full_package_migrator.py',
            'src/vwa/ui/full_package_migrator_ui.py',
            'tools/build_migrator_bridge.py',
            'packaging/source-files.json',
        )
        for rel in retired:
            self.assertFalse((APP / rel).exists(), f'Retired legacy file returned: {rel}')
        runtime_src = (SRC / 'vwa/ui/quick_runtime.py').read_text(encoding='utf-8')
        self.assertNotIn('tools.update_apply', runtime_src)

    def test_native_audio_manifest_provenance_and_directory_build_props(self):
        native_path = APP / 'components/native-audio/native-audio.json'
        if native_path.is_file():
            native = json.loads(native_path.read_text(encoding='utf-8-sig'))
            sources = native.get('sources_sha256') or {}
            for key in sources:
                self.assertTrue(key.endswith(('.c', '.h', '.cpp', '.hpp')), f'Non-C/C++ source in native-audio.json: {key}')
                self.assertNotIn('test_', Path(key).name)

        ver = json.loads((APP / 'packaging/version.json').read_text(encoding='utf-8-sig'))['version']
        props = (APP / 'packaging/Directory.Build.props').read_text(encoding='utf-8')
        self.assertIn(f'>{ver}</VwaVersion>', props)


class Wave4XmlAndExternalEngineTests(unittest.TestCase):
    """Verify xml_engine security/parsing, ScoreIR bridge, LibreSvipSession, StageContext, and RPC."""

    def test_xml_engine_parses_safely_and_rejects_dtd_and_bombs(self):
        from vwa.formats import xml_engine

        self.assertIn(xml_engine.xml_backend(), ('lxml', 'elementtree'))
        root = xml_engine.parse_xml_text('<score><note lyric="la">60</note></score>')
        self.assertEqual(root.tag, 'score')
        self.assertEqual(root[0].text, '60')
        out = xml_engine.serialize_xml(root)
        self.assertIn(b'<score>', out)

        with self.assertRaises(ValueError):
            xml_engine.parse_xml_text('<!DOCTYPE foo [<!ENTITY xxe "boom">]><score>&xxe;</score>')
        with self.assertRaises(ValueError):
            xml_engine.parse_xml_text('<a><b><c/></b></a>', max_depth=2)
        with self.assertRaises(ValueError):
            xml_engine.parse_xml_text('<a><b/><c/><d/></a>', max_elements=3)

    def test_score_ir_to_pydantic_model_bridge(self):
        from vwa.app import runtime_deps
        from vwa.formats.score_ir import ScoreNote, ScoreTrack
        from vwa.formats.score_model import score_project_from_ir

        if not runtime_deps.runtime_dependency_report(root=APP)['pydantic_v2_available']:
            self.skipTest('Pydantic v2 export runtime unavailable in minimal CI')

        class _FakeIr:
            source_path = Path('demo.svp')
            format_id = 'svp'
            tempo_map = ((0, 128.0),)
            tracks = (
                ScoreTrack(
                    id='0',
                    name='Lead',
                    role='vocal',
                    notes=(
                        ScoreNote('0:0:0', 0, 480, 0.0, 0.5, 60, 'la', ('l', 'a'), frozenset()),
                        ScoreNote('0:0:1', 480, 960, 0.5, 1.0, 64, 'mi', ('m', 'i'), frozenset()),
                    ),
                    pitch_points=((0, 0.0), (240, 25.0)),
                ),
            )

        model = score_project_from_ir(_FakeIr())
        self.assertEqual(model.title, 'demo')
        self.assertEqual(model.source_format, 'svp')
        self.assertEqual(model.total_notes(), 2)
        self.assertEqual(model.tracks[0].notes[1].lyric, 'mi')
        self.assertEqual(len(model.tracks[0].pitch_curve), 2)

    def test_preset_store_query_indexed_uses_sqlite_wal(self):
        from vwa.state.preset_sqlite_store import PresetSqliteStore
        from vwa.state.preset_store import PresetStore

        with tempfile.TemporaryDirectory(prefix='vwa-w4-preset-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            sql = PresetSqliteStore(root)
            sql.sync_entries([
                {'id': 'p1', 'version': '1', 'type': 'mixdown', 'name': 'Bright Vocal', 'alias': 'bright', 'sha256': 'a' * 64},
                {'id': 'p2', 'version': '1', 'type': 'tuning', 'name': 'Soft Ballad', 'alias': 'soft', 'sha256': 'b' * 64},
            ])
            store = PresetStore(root)
            mix_rows = store.query_indexed(kind='mixdown')
            self.assertEqual([r['id'] for r in mix_rows], ['p1'])
            search_rows = store.query_indexed(query='ballad')
            self.assertEqual([r['id'] for r in search_rows], ['p2'])

    def test_libresvip_session_restores_appdata_environment(self):
        from vwa.formats import libresvip_compat

        with tempfile.TemporaryDirectory(prefix='vwa-w4-svip-', ignore_cleanup_errors=True) as tmp:
            fake_runtime = Path(tmp) / 'export'
            fake_runtime.mkdir()
            prev_app = os.environ.get('APPDATA')
            prev_local = os.environ.get('LOCALAPPDATA')
            with patch.object(libresvip_compat, 'export_runtime', return_value=fake_runtime):
                with libresvip_compat.LibreSvipSession(root=Path(tmp), data_root=Path(tmp)) as info:
                    self.assertEqual(info.runtime_dir, fake_runtime)
                    self.assertEqual(os.environ['APPDATA'], str(Path(tmp) / 'cache' / 'export-app'))
            self.assertEqual(os.environ.get('APPDATA'), prev_app)
            self.assertEqual(os.environ.get('LOCALAPPDATA'), prev_local)

    def test_v2m_stage_context_and_chorus_worker_rpc(self):
        from vwa.app import v2m_runtime
        from vwa.chorus.chorus_model_worker import model_batch

        with tempfile.TemporaryDirectory(prefix='vwa-w4-rpc-', ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            # 1. StageContext (pitch_only mode requires no Qwen/llama installation)
            with patch.object(v2m_runtime, 'load_config', return_value={'ffmpeg': str(tmp_path / 'ffmpeg.exe')}):
                ctx = v2m_runtime.configure_stage_context(tmp_path, pitch_only=True)
            self.assertIsInstance(ctx, v2m_runtime.StageContext)
            self.assertTrue(ctx.pitch_only)
            self.assertEqual(ctx.root, tmp_path.resolve())

            # 2. chorus_model_worker structured JSON-line RPC via worker_runner
            worker_script = tmp_path / 'fake_rpc_worker.py'
            worker_script.write_text(
                "import json, sys\n"
                "from pathlib import Path\n"
                "req = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
                "print(json.dumps({'type': 'progress', 'index': 0, 'label': 'step-0'}), flush=True)\n"
                "print(json.dumps({'type': 'progress', 'index': 1}), flush=True)\n"
                "(Path(sys.argv[1]).parent / 'result.json').write_text(json.dumps({'ok': True, 'tag': req['tag']}), encoding='utf-8')\n",
                encoding='utf-8',
            )
            seen: list[tuple[int, str]] = []
            with model_batch(
                worker_script,
                {'tag': 'rpc-v2'},
                tmp_path / 'cache',
                lambda: None,
                lambda idx, lbl: seen.append((idx, lbl)),
                ('init', 'done'),
                'worker failed',
            ) as out_dir:
                res = json.loads((out_dir / 'result.json').read_text(encoding='utf-8'))
                self.assertEqual(res, {'ok': True, 'tag': 'rpc-v2'})
            self.assertEqual(seen, [(0, 'step-0'), (1, 'done')])


if __name__ == '__main__':
    unittest.main(verbosity=2)
