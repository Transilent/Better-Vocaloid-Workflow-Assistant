"""Desktop transaction, local MCP and Qt Quick regression coverage."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import tomllib
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from test_wave4_3_piano_roll_ux import _sample_svp_dict
from test_ui_experience_regressions import find_item
from vwa.app.i18n import set_language
from vwa.state.mcp_setup_helper import CLIENTS, check_mcp_readiness, config_snippet
from vwa.state.negotiation_summary import negotiation_summary
from vwa.tuning.tuning_timeline import ProjectNotes
from vwa.ui.quick_app import create_workspace
from vwa.ui.quick_tuning import QuickTuning
from vwa.ui.quick_work import WorkerLane


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def wait(self, check):
        end = time.monotonic() + 12
        while not check() and time.monotonic() < end:
            QTest.qWait(10)
        self.assertTrue(check())

    def test_receipt(self):
        for bad in (None, 3, [], {'projects': [None, {'features': 7}]}):
            self.assertFalse(negotiation_summary(bad)['available'])
        report = dict(projects=dict(capability_negotiation=dict(svp=dict(summary=dict(
            direct=['loudness'], approximated=['falsetto'], unsupported=['vocal_modes']))),
            outputs=[dict(file='a.svp', expression_density=dict(mode='editable', points_after=3, points_before=42))]))
        labels = set()
        self.addCleanup(set_language, 'zh-CN')
        for language in ('zh-CN', 'en', 'ja'):
            set_language(language)
            receipt = negotiation_summary(report)
            self.assertTrue(all(receipt[k] for k in ('direct', 'approximated', 'unsupported')))
            self.assertIn('42 → 3', receipt['curves'][0])
            labels.add(receipt['curves'][0])
        self.assertEqual(len(labels), 3)
        proposal = dict(tracks=[dict(curves=dict(loudness=dict(point_count=25)))])
        self.assertIn('25', negotiation_summary(expression_proposal=proposal)['proposals'][0])
        for mode in ('dense', 'original'):
            self.assertTrue(negotiation_summary(tuning_receipt=dict(expression_density=mode))['available'])

    def test_clients_and_stdio(self):
        folder = str(self.root / 'exchange space')
        for name in CLIENTS:
            text = config_snippet(name, folder)
            config = (tomllib.loads(text)['mcp_servers'] if name == 'Codex CLI' else json.loads(text)['mcpServers'])
            self.assertEqual(config['vwa']['args'][-1], folder)
            self.assertNotIn('LIVE_BRIDGE', text)
            self.assertIn('LIVE_BRIDGE', config_snippet(name, folder, True))
        report = check_mcp_readiness(folder)
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['toolCount'], 10)

    def test_settings_and_guidance(self):
        engine, window, bridge, _ = create_workspace(self.app, root=Path.cwd(), show=True, scale=150)
        try:
            self.wait(lambda: find_item(window, 'shellLoader_processing').property('item') is not None)
            bridge.openSettingsTab('agent')
            self.wait(lambda: find_item(window, 'agentSettings'))
            panel = find_item(window, 'agentSettings')
            self.assertFalse(panel.property('info')['liveBridge'])
            client = find_item(window, 'mcpClient')
            self.wait(lambda: client.property('count') == 4)
            self.assertEqual(client.property('currentText'), 'Claude Desktop')
            bridge.support.state.values['mcp_exchange_dir'] = str(self.root / 'exchange')
            bridge.support.copyMcpConfig('Cursor')
            self.wait(lambda: not bridge.support.mcpInfo['busy'])
            self.assertIn('mcpServers', QGuiApplication.clipboard().text())
            bridge.support.runMcpSelfCheck()
            self.wait(lambda: not bridge.support.mcpInfo['busy'])
            self.assertTrue(bridge.support.mcpInfo['result']['ok'])
            from vwa.state.project_state import update_project
            job = self.root / 'song'
            job.mkdir()
            update_project(job, {'title': 'Test'})
            bridge.songs._set_job(job, persist=False)
            self.wait(lambda: bridge.songs.nextSteps)
            self.assertFalse(bridge.songs.readiness['prepared'])
            self.assertEqual(bridge.songs.nextSteps[0]['action_id'], 'run_preparation')
            bridge.songs._set_job(None, persist=False)
            bridge.songs._guidance = dict(next_steps=[dict(action_id='inspect_tuning', stage='tuning',
                                                         title_zh='检查并精调唱腔', reason_zh='已有可编辑乐谱。')])
            bridge.songs.runNextStep('inspect_tuning')
            self.wait(lambda: bridge.route == 'tuning')
            self.wait(lambda: find_item(window, 'shellLoader_tuning').property('item') is not None)
            source = self.root / 'tuning.svp'
            source.write_text(json.dumps(_sample_svp_dict()), encoding='utf-8')
            tuning = bridge.tuning
            tuning.load_song_project(str(source), '')
            self.wait(lambda: tuning.project is not None and not tuning.worker.kind)
            identity = next(iter(tuning.project.notes))
            tuning.selectNote(identity)
            find_item(window, 'tuningDetails').clicked.emit()
            self.wait(lambda: find_item(window, 'tuningNoteInspector').property('visible'))
            actions = []
            bridge.toastActionRequested.connect(lambda *args: actions.append(args))
            self.assertTrue(tuning.editNoteField(identity, 'pitch', 68), tuning.message)
            self.assertEqual(len(actions), 1)
            bridge.triggerToastAction('stale')
            self.assertEqual(tuning.project.notes[identity]['pitch'], 68)
            bridge.triggerToastAction(actions[0][-1])
            self.assertEqual(tuning.project.notes[identity]['pitch'], 60)
        finally:
            bridge.close()
            window.close()
            engine.deleteLater()
            self.app.processEvents()

    def load(self, large=False, shared=False):
        data = _sample_svp_dict()
        group = data['tracks'][0]['mainGroup']
        group['parameters'] = dict(pitchDelta=dict(mode='cubic', points=[
            v for i in range(100000 if large else 8) for v in (i*20000, i % 90)]))
        for note in group['notes']:
            note['duration'] //= 10
            note['onset'] //= 10
        if shared:
            data['version'] = 196
            from copy import deepcopy
            copy = deepcopy(group)
            copy['uuid'] = '00000000-0000-0000-0000-000000000002'
            data['library'].append(copy)
            track = data['tracks'][0]
            track['groups'] = [dict(track['mainRef'], groupID=copy['uuid'], blickOffset=i*705600000)
                               for i in (2, 4)]
        path = self.root / 'test.svp'
        if large:
            data['opaque'] = ''
            data['opaque'] = 'x' * (8*1024**2 - len(json.dumps(data).encode()))
        path.write_bytes(json.dumps(data).encode())
        if large:
            self.assertEqual(path.stat().st_size, 8*1024**2)
        self.owner = QObject()
        self.lane = WorkerLane(self.owner, 'test-edit')
        panel = QuickTuning(self.owner, self.lane, root=self.root)
        panel.project = ProjectNotes.load(path, allow_curve_edits=True)
        panel._active = panel.project.editable[0]
        panel._selected = [panel._active]
        panel._mode = 'single'
        panel._left, panel._span = 0., 4.
        panel._update_notes(schedule_curves=False, notify_pitch=False)
        identity = next(iter(panel.project.notes))
        panel._selected_notes = (identity,)
        self.addCleanup(panel.close)
        return panel, identity

    def test_fields_and_drag(self):
        panel, identity = self.load()
        fields = {row['key']: row for row in panel.inspectorSelection()['fields']}
        self.assertIn('expression.take_id', fields)
        self.assertTrue(panel.editNoteField(identity, 'vibrato.depth_cents', 25), panel.message)
        self.assertEqual(panel._history.count, 1)
        self.assertTrue(panel.beginCurveGesture(identity, 3))
        for _ in range(12):
            self.assertTrue(panel.updateCurveGesturePreview(.000043, 120))
        self.assertTrue(panel.commitCurveGesture(.000043, 120))
        self.wait(lambda: not self.lane.kind)
        self.assertEqual(panel._history.count, 2, panel.message)
        self.assertEqual(panel.sparseAnchors(identity, 0, 1)[3]['value'], 120)
        result, _ = panel.project.score_editor.materialize(panel.project.snapshot.data, list(panel.project.note_edits))
        self.assertEqual(result['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points'][7], 120)
        from vwa.tuning.tuning_workflow import apply_snapshot
        opts = {**panel._draft_options(), 'expression_mode': 'preserve', 'track_indices': [0]}
        output, _ = apply_snapshot(panel.project.snapshot, opts, cancel=lambda: None, progress=lambda _: None)
        group = output['tracks'][0]['mainGroup']
        self.assertEqual(group['parameters']['pitchDelta']['points'][7], 120)
        self.assertEqual(group['notes'][0]['attributes']['dF0Vbr'], result['tracks'][0]['mainGroup']['notes'][0]['attributes']['dF0Vbr'])
        panel.undo()
        self.assertEqual(panel.sparseAnchors(identity, 0, 1)[3]['value'], 3)
        panel.undo()
        self.assertFalse(panel.project.note_edits)
        self.assertTrue(panel.insertSparseAnchor(identity, .001, -1120))
        self.wait(lambda: not self.lane.kind)
        self.assertEqual(len(panel.sparseAnchors(identity, 0, 1)), 9)
        self.assertTrue(panel.deleteSparseAnchor(identity, 8))
        self.wait(lambda: not self.lane.kind)
        self.assertEqual(len(panel.sparseAnchors(identity, 0, 1)), 8)
        self.assertTrue(panel.editNoteField(identity, 'pitch', 68), panel.message)
        self.assertEqual(panel.project.notes[identity]['pitch'], 68)

    def test_shared(self):
        panel, _ = self.load(shared=True)
        editor = panel.project.score_editor
        self.assertTrue(editor.shared_ids)
        identity = next(iter(editor.shared_ids))
        self.assertFalse(panel.editNoteField(identity, 'pitch', 71))
        self.assertIn('SHARED_SCOPE_REQUIRED', panel.message)
        self.assertTrue(panel.detachSharedGroup(identity), panel.message)
        self.assertTrue(panel.editNoteField(identity, 'pitch', 71), panel.message)
        data, _ = editor.materialize(panel.project.snapshot.data, list(panel.project.note_edits))
        self.assertEqual(len(data['library']), 2)
        self.assertIn(71, [n['pitch'] for n in data['library'][1]['notes']])
        self.assertNotIn(71, [n['pitch'] for n in data['library'][0]['notes']])

    def test_style_undo(self):
        from vwa.tuning.style_catalog import VISIBLE_STYLES
        panel, _ = self.load()
        previous = panel._options['performance_style']
        new = next(style for style in VISIBLE_STYLES if style != previous)
        self.assertTrue(panel.applyStudioStyle(new))
        self.assertEqual(panel._options['performance_style'], new)
        panel.undo()
        self.assertEqual(panel._options['performance_style'], previous)

    def test_short_cross_note(self):
        panel, _ = self.load()
        self.assertTrue(panel.brushPitchAbsolute(panel._active, 'draw', [[0., 72.], [.2, 79.]]), panel.message)
        self.assertEqual(len(panel.project.pitch_strokes), 4)
        self.assertEqual(max(y for row in panel.project.pitch_strokes for x, y in row['points']), 1200)
        self.assertEqual(panel._history.count, 1)
        panel.undo()
        self.assertFalse(panel.project.pitch_strokes)

    def test_preview_8mb(self):
        panel, identity = self.load(large=True)
        self.assertTrue(panel.beginCurveGesture(identity, 5000))
        seconds = panel.project.score_editor.clock.to_seconds(100000000)
        timings = []
        for i in range(200):
            start = time.perf_counter_ns()
            curve = panel.updateCurveGesturePreview(seconds, i)
            timings.append((time.perf_counter_ns()-start)/1e6)
            self.assertEqual(len(curve), 49)
        p95 = sorted(timings)[189]
        print(f'8 MiB SVP drag preview P95 {p95:.3f} ms')
        self.assertLessEqual(p95, 16)


if __name__ == '__main__':
    unittest.main()
