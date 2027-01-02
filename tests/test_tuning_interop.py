"""Tuning interop regression tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]
if os.environ.get('VWA_TEST_QT6_ROOT'):
    sys.path.append(os.environ['VWA_TEST_QT6_ROOT'])
os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', BVWA_TESTING='1', VWA_TESTING='1')

from vwa.app import vwa_config
from vwa.chorus import chorus_project
from vwa.formats import commonnote, score_contract, tunelab_bridge
from vwa.mixdown.reaper_rpp import export_reaper_project

try:
    from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtTest import QTest
except ImportError:
    QGuiApplication = None


class InteropTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_clipboard(self):
        from vwa.tuning.tuning_clock import SV_QUARTER, TempoMap

        note = dict(onset=480, duration=480, pitch=60, lyric='la')
        data = commonnote.export_commonnote([note])
        self.assertEqual(data['notes'], [dict(start=480, length=480, pitch=60, label='la')])
        self.assertEqual(commonnote.parse_commonnote(commonnote.dumps_commonnote(data)), data)
        self.assertEqual(commonnote.to_tuning_notes(data), [note])
        clock = TempoMap([dict(position=0, bpm=120), dict(position=SV_QUARTER, bpm=60)])
        clip = commonnote.from_tuning_notes([dict(start=.5, end=1.5, pitch=60, lyric='la')], clock)
        self.assertEqual(commonnote.to_tuning_notes(clip), [note])
        for bad in ['{', {}, dict(data, header={'resolution': False}), dict(data, notes=[None]),
                    dict(data, notes=data['notes'] * 4097), dict(data, extra=float('nan')),
                    *(dict(data, notes=[dict(data['notes'][0], **change)]) for change in
                      [dict(length=0), dict(start=1.5), dict(pitch=True), dict(pitch=128), dict(label=2)])]:
            with self.assertRaises(ValueError):
                commonnote.parse_commonnote(bad)

    def test_reaper(self):
        import soundfile as sf

        path = self.root / '分轨 one.wav'
        sf.write(path, [0.] * 8000, 8000)
        target = self.root / 'mix.rpp'
        params = dict(vocals=[dict(id='v', name='A "B"', path=path, offset_ms=125, gain_db=-6,
                                   pan=-.25, muted=True)], instrumental_path=path, instrumental_offset_ms=-250,
                      instrumental_solo=True)
        result = export_reaper_project(params, target, bpm=99, sample_rate=48000)
        self.assertTrue(result['relative_paths'])
        text = target.read_text(encoding='utf8')
        for token in ('TEMPO 99', 'SAMPLERATE 48000', 'POSITION 0.125', 'SOFFS 0.25', 'LENGTH 0.75',
                      'MUTESOLO 1 0 0', 'MUTESOLO 0 1 0', 'FILE "分轨 one.wav"', 'NAME \'A "B"\''):
            self.assertIn(token, text)
        volume, pan = text.split('VOLPAN ')[1].split()[:2]
        self.assertAlmostEqual(float(volume), 10 ** (-6 / 20))
        self.assertEqual(float(pan), -.25)
        self.assertEqual(text.count('<'), text.count('>'))
        export_reaper_project(params, target, stem_mode='wet_stems', wet_stems={'v': path, 'instrumental': path})
        text = target.read_text(encoding='utf8')
        for field in ('SOFFS', 'POSITION'):
            self.assertEqual(text.count(field + ' 0.0\n'), 2)
        with patch('vwa.mixdown.reaper_rpp.os.path.relpath', side_effect=ValueError):
            self.assertFalse(export_reaper_project(params, target)['relative_paths'])
        self.assertIn(str(path), target.read_text(encoding='utf8'))
        export_reaper_project(params, target, stem_mode='copy_dry_stems')
        self.assertEqual(len(list((self.root / 'mix_stems').glob('*.wav'))), 2)
        before = target.read_bytes()
        with self.assertRaises(ValueError):
            export_reaper_project(dict(params, instrumental_offset_ms=-1100), target)
        self.assertEqual(target.read_bytes(), before)

    def test_cli(self):
        sample = self.root / 'input.tlpx'
        sample.write_bytes(b'fixture')
        info = dict(gui='TuneLab.exe', cli='TuneLab.Cli.exe', available=True)

        def run(args, **kwargs):
            data = Path(kwargs['env']['TUNELAB_DATA_DIR'])
            self.assertEqual(data.parent.parent, self.root)
            self.assertEqual(kwargs['cwd'], data.parent)
            self.assertEqual(args[1], '--headless')
            self.assertEqual(Path(args[0]).name, info['cli'])
            self.assertIn('creationflags', kwargs)
            if '--project' in args:
                copy = Path(args[args.index('--project') + 1])
                self.assertEqual(copy.read_bytes(), sample.read_bytes())
                self.assertEqual(copy.parent, data.parent)
            if '--path' in args:
                self.assertEqual(Path(args[args.index('--path') + 1]).parent, data.parent)
                return subprocess.CompletedProcess(args, 1, '', 'missing engine')
            return subprocess.CompletedProcess(args, 0, 'tunelab mcp', '')

        with patch.object(tunelab_bridge, 'discover', return_value=info), patch.object(subprocess, 'run', run):
            result = tunelab_bridge.probe_cli_capabilities(sandbox_dir=self.root, sample_project=sample)
        self.assertTrue(result['mcp_listed'])
        self.assertEqual(result['commands']['audio']['returncode'], 1)
        self.assertEqual(list(self.root.iterdir()), [sample])

    def test_real_cli_when_installed(self):
        if not tunelab_bridge.discover()['cli']:
            self.skipTest('TuneLab CLI unavailable')
        result = tunelab_bridge.probe_cli_capabilities(sandbox_dir=self.root)
        self.assertEqual(result['commands']['app_info']['returncode'], 0)
        self.assertFalse(json.loads(result['commands']['app_info']['stdout'])['hasEditor'])

    def test_shared_contracts_and_preferences(self):
        self.assertIs(chorus_project.SCORE_SUFFIXES, score_contract.SCORE_SUFFIXES)
        key = 'show_chorus_workspace'
        self.assertTrue(vwa_config.load_appearance(self.root)[key])
        self.assertTrue(vwa_config.validate_and_migrate({key: 'false'})[0][key])
        vwa_config.save_config_changes({key: False}, self.root)
        self.assertFalse(vwa_config.load_appearance(self.root)[key])

    @unittest.skipUnless(QGuiApplication, 'Qt runtime unavailable')
    def test_copy_paste_undo(self):
        from tests.qt_harness import make_tuning

        app = QGuiApplication.instance() or QGuiApplication([])
        parent, lane, tuning = make_tuning(self.root)
        try:
            initial = list(tuning.project.notes)
            self.assertTrue(tuning.copyNotesAsCommonNote())
            self.assertEqual(len(commonnote.parse_commonnote(app.clipboard().text())['notes']), len(initial))
            tuning._selected_notes = tuple(initial[:2])
            self.assertTrue(tuning.copyNotesAsCommonNote())
            self.assertTrue(tuning.pasteNotesFromCommonNote(), tuning.message)
            self.assertEqual(len(tuning.project.notes), len(initial) + 2)
            tuning.undoRegions()
            self.assertEqual(list(tuning.project.notes), initial)
            tuning.redoRegions()
            self.assertEqual(len(tuning.project.notes), len(initial) + 2)
            app.clipboard().setText('{}')
            self.assertFalse(tuning.pasteNotesFromCommonNote())
        finally:
            tuning.close()
            lane.close()

    @unittest.skipUnless(QGuiApplication, 'Qt runtime unavailable')
    def test_shell(self):
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        previous = qInstallMessageHandler(lambda level, context, msg: warnings.append(msg) if '.qml' in msg else None)
        try:
            engine, window, bridge, _ = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)
            try:
                # The phrase player now owns playAction, including reference playback without a selection.
                for route, item in [('updates', 'settingsShowChorusWorkspace'), ('tuning', 'playPhrase'),
                                    ('audio_mixdown', 'mixdownExportReaperButton')]:
                    bridge.navigate(route, skip_song_apply=True)
                    # PageLoader is asynchronous: poll for the page item instead of
                    # assuming the old synchronous setSource completion time.
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        if window.findChild(QObject, item) is not None:
                            break
                        QTest.qWait(20)
                    self.assertIsNotNone(window.findChild(QObject, item), item)
                bridge.openSettingsTab('hardware')
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    choice = window.findChild(QObject, 'settingsAudioBufferProfile')
                    toggle = window.findChild(QObject, 'settingsAudioExclusiveMode')
                    if choice is not None and toggle is not None and choice.property('count'):
                        break
                    QTest.qWait(20)
                self.assertIsNotNone(choice)
                self.assertIsNotNone(toggle)
                with patch('vwa.state.workspace_settings.DATA_ROOT', self.root):
                    bridge.support.setSetting('audio_buffer_profile', 'low')
                    bridge.support.setSetting('audio_exclusive_mode', False)
                    self.assertEqual(choice.property('currentValue'), 'low')
                    self.assertFalse(toggle.property('checked'))
                    bridge.support.setSetting('audio_buffer_profile', 'safe')
                    bridge.support.setSetting('audio_exclusive_mode', True)
                    self.assertEqual(choice.property('currentValue'), 'safe')
                    self.assertTrue(toggle.property('checked'))

                import soundfile as sf

                wav = self.root / 'dry.wav'
                sf.write(wav, [0.] * 8000, 8000)
                mix = bridge.mixdown
                mix._state.set_source('vocal-1', wav)
                mix._state.set_track('vocal-1', 'offset', .25)
                target = self.root / 'worker.rpp'
                mix.exportReaperProject(QUrl.fromLocalFile(str(target)))
                for _ in range(100):
                    if not mix._active_kind:
                        break
                    QTest.qWait(30)
                self.assertFalse(mix._active_kind)
                self.assertIn('POSITION 0.25', target.read_text(encoding='utf8'))
                bridge.navigate('chorus', skip_song_apply=True)
                QTest.qWait(200)
                self.assertEqual(bridge.route, 'chorus')
                from tests.qt_harness import visual_items
                from PySide6.QtCore import QPointF, Qt

                chorus = bridge.chorus
                chorus._commit(chorus.project.add([chorus_project.Recording.read(wav)]))
                deadline = time.monotonic() + 8
                lane = None
                while time.monotonic() < deadline:
                    lane = next(visual_items(window.contentItem(), 'chorusPitchLane'), None)
                    if lane is not None and lane.isVisible():
                        break
                    QTest.qWait(25)
                self.assertIsNotNone(lane)
                self.assertTrue(lane.isVisible())

                def click_zoom(action, target=window):
                    button = next(visual_items(lane, 'chorusPitchZoom' + action))
                    self.assertTrue(button.isVisible())
                    pos = button.mapToItem(lane, QPointF(button.width(), button.height()))
                    self.assertLessEqual(pos.x(), lane.property('timeInset') + .01)
                    self.assertLessEqual(pos.y(), lane.property('timeRulerHeight') + .01)
                    center = button.mapToScene(QPointF(button.width() / 2, button.height() / 2))
                    QTest.mouseClick(target, Qt.LeftButton, pos=center.toPoint())

                def pitch_span():
                    return lane.property('highNote') - lane.property('lowNote')

                span = pitch_span()
                click_zoom('In')
                self.assertLess(pitch_span(), span)
                click_zoom('Out')
                self.assertGreater(pitch_span(), 8)
                click_zoom('Reset')
                self.assertFalse(lane.property('manualPitchRange'))
                self.assertEqual(pitch_span(), span)
                with patch.object(bridge.support._appearance_writes, 'schedule'):
                    for show in (False, True):
                        bridge.support.setSetting('show_chorus_workspace', show)
                        QTest.qWait(200)
                        self.assertEqual(bridge.route, 'processing')
                        pipeline = window.property('pipeline').toVariant()
                        groups = window.property('navGroups').toVariant()
                        self.assertEqual(any(s['route'] == 'chorus' for s in pipeline), show)
                        self.assertEqual(any(s['route'] == 'chorus' for g in groups for s in g['pages']), show)
            finally:
                window.close()
                QTest.qWait(100)
                del window, engine
        finally:
            qInstallMessageHandler(previous)
        self.assertEqual(warnings, [])


from copy import deepcopy


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vwa.formats.edit_bindings import extract_editable_score
from vwa.formats.svp_curve_codec import DEFAULT_REGISTRY
from vwa.formats.vocaloid_pitch import step_values
from vwa.state.song_edit_contract import normalize, NOTES
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.score_edit_engine import CURVES, ScoreEditEngine


def edit(data, fmt, op="set_anchors", **payload):
    score = extract_editable_score(data, fmt)
    payload.setdefault("placement_id", next(iter(score.placements)))
    plan = EditPlan((EditOperation(op, payload),), timebase="native_ticks")
    return ScoreEditEngine.apply(data, fmt, plan)


class Stage4(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(DEFAULT_REGISTRY.list(), ("acep", "svp", "ustx", "vpr", "vprx", "vsqx"))
        self.assertEqual(len(NOTES), 12)
        self.assertEqual(CURVES, {"set_anchors", "draw_gesture", "nudge_region", "shape_phrase",
                                  "clear_region", "refit_sparse", "decimate_curve"})
        with self.assertRaises(ValueError):
            normalize("edit_notes", operations=[{"op": "set_anchors"}])
        data = dict(tracks=[dict(mainGroup=dict(notes=[]))])
        pid = next(iter(extract_editable_score(data, "svp").placements))
        plan = normalize("batch", operations=[
            dict(action="edit_notes", ops=[
                dict(op="add", placement_id=pid, temp_id="x", note=dict(onset=0, duration=100, pitch=60)),
                dict(op="transpose", note_id="$x", semitones=2)]),
            dict(action="edit_curves", ops=[dict(op="set_anchors", note_id="$x", anchors=[[2, 1], [4, 2]])])])
        result = ScoreEditEngine.apply(data, "svp", plan)
        self.assertTrue(result.ok, result.preview.conflicts)
        self.assertIn("$x", result.preview.created_ids)
        self.assertEqual(result.output_data["tracks"][0]["mainGroup"]["notes"][0]["pitch"], 62)

    def test_ace(self):
        rows = [dict(type="anchor", points=[0, 60, 5, 62, 10, 60], pointsVUV=[0, 1], another=3),
                dict(type="data", offset=0, values=[.1, .2, .3])]
        part = dict(notes=[dict(pos=0, dur=20, pitch=60, brLen=4)], parameters=dict(pitchDelta=rows))
        data = dict(version=9, tracks=[dict(patterns=[part])])
        original = deepcopy(data)
        result = edit(data, "acep", anchors=[[5, 63]], value_basis="absolute_pitch")
        self.assertTrue(result.ok, result.preview.conflicts)
        out = result.output_data["tracks"][0]["patterns"][0]
        self.assertEqual(out["notes"], part["notes"])
        self.assertEqual(out["parameters"]["pitchDelta"], [dict(rows[0], points=[0, 60, 5, 63, 10, 60]), rows[1]])
        result = edit(data, "acep", "clear_region", start=1, end=2, value_basis="relative_pitch")
        self.assertEqual(result.output_data["tracks"][0]["patterns"][0]["parameters"]["pitchDelta"][1]["values"],
                         [.1, None, .3])
        self.assertEqual(data, original)
        # Wave T2 (A10): ACEP v9 versionRevision >= 0 is writable; ACEP2 CBOR / stateBlob / unsupported major stay blocked.
        rev1 = edit(dict(data, versionRevision=1), "acep", anchors=[[5, 63]], value_basis="absolute_pitch")
        self.assertTrue(rev1.ok, rev1.preview.conflicts)
        for field in [dict(container="acep2"), dict(plugin=dict(stateBlob=b"opaque")), dict(version=10)]:
            result = edit(dict(data, **field), "acep", anchors=[[1, 62]])
            self.assertEqual(result.preview.conflicts[0].code, "UNSAFE_CONTAINER_WRITE")

    def test_ace_gaps_and_type_conflict(self):
        row = dict(type="anchor", points=[0, 60, 10, 62, 11, 0, 20, 58, 25, 59])
        data = dict(version=9, tracks=[dict(patterns=[dict(notes=[], parameters=dict(pitchDelta=[row]))])])
        curve_id = next(iter(extract_editable_score(data, "acep").curves))
        result = edit(data, "acep", anchors=[[5, 61]], curve_id=curve_id, value_basis="relative_pitch")
        self.assertFalse(result.ok)
        result = edit(data, "acep", "clear_region", start=5, end=7, curve_id=curve_id,
                      clear_mode="value", value=60)
        self.assertTrue(result.ok, result.preview.conflicts)
        points = result.output_data["tracks"][0]["patterns"][0]["parameters"]["pitchDelta"][0]["points"]
        self.assertEqual(points, [0, 60, 5, 60, 6, 60, 10, 62, 11, 0, 20, 58, 25, 59])

    def test_ustx(self):
        note = dict(position=0, duration=480, tone=60, pitch=dict(data=[dict(x=0, y=0, shape="o")]))
        part = dict(track_no=0, position=0, notes=[note], curves=[
            dict(abbr="pitd", xs=[0, 10, 20], ys=[5, 80, 7]), dict(abbr="clr", xs=[0], ys=[2])])
        data = dict(tracks=[{}], voice_parts=[part])
        nid = next(iter(extract_editable_score(data, "ustx").notes))
        result = edit(data, "ustx", channel="note.pitch.data", note_id=nid, anchors=[[-10, 4, "i"]])
        self.assertTrue(result.ok, result.preview.conflicts)
        out = result.output_data["voice_parts"][0]
        self.assertEqual(out["curves"], part["curves"])
        self.assertEqual(out["notes"][0]["pitch"]["data"][0], dict(x=-10, y=4, shape="i"))
        for op in CURVES:
            kw = dict(samples=[[x, 2*x] for x in range(1, 20)]) if op in ("set_anchors", "draw_gesture") else {}
            result = edit(data, "ustx", op, channel="pitd", start=1, end=20, **kw)
            self.assertTrue(result.ok, (op, result.preview.conflicts))
            out = result.output_data["voice_parts"][0]
            self.assertEqual(out["notes"], [note])
            self.assertEqual(out["curves"][1], part["curves"][1])
            if op == "clear_region":
                self.assertEqual(out["curves"][0]["ys"], [5, 7])
            if op == "draw_gesture":
                self.assertEqual(len(out["curves"][0]["xs"]), 4)
                self.assertEqual(result.curve_receipts[0]["max_error"], 0)

    def test_held_pitch(self):
        for fmt in ("vpr", "vprx", "vsqx"):
            controls = [dict(name="pitchBend", events=[dict(pos=0, value=100), dict(pos=20, value=-50)]),
                        dict(name="pitchBendSens", events=[dict(pos=0, value=2), dict(pos=25, value=3)])]
            data = dict(tracks=[dict(parts=[dict(notes=[], controllers=controls)])])
            result = edit(data, fmt, "draw_gesture", samples=[[x, 450] for x in range(10, 40)])
            self.assertTrue(result.ok, result.preview.conflicts)
            out = result.output_data["tracks"][0]["parts"][0]["controllers"]
            for row, original in zip(out, controls):
                self.assertEqual([e["pos"] for e in row["events"]], [0, 10, 40])
                self.assertEqual(row["events"][-1]["value"], original["events"][-1]["value"])
            self.assertLess(result.curve_receipts[0]["max_error"], .031)

    def test_controller_aliases_and_limits(self):
        for channel, value in (("D", 71), ("B", 104), ("P", -8192), ("S", 24)):
            data = dict(tracks=[dict(parts=[dict(notes=[], controllers=[
                dict(name=channel, events=[dict(pos=0, value=value)])])])])
            result = edit(data, "vsqx", "clear_region", channel=channel, start=0, end=5)
            self.assertTrue(result.ok, result.preview.conflicts)
            rows = result.output_data["tracks"][0]["parts"][0]["controllers"]
            self.assertEqual(rows[0]["events"], [dict(pos=5, value=value)])
            self.assertFalse(edit(data, "vsqx", channel=channel, anchors=[[1, 8192]]).ok)

    def test_xml(self):
        from tests.factories import write_vsqx_fixture as write_fixture
        from vwa.formats.vsqx_adapter import Layout, read
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            for version in (3, 4):
                path = Path(folder) / "song.vsqx"
                write_fixture(path, version)
                data = read(path.read_bytes())
                pid = extract_editable_score(data, "vsqx").tracks[1].placements[0].placement_id
                result = edit(data, "vsqx", placement_id=pid, start=120, end=550, anchors=[[120, 720]])
                self.assertTrue(result.ok, result.preview.conflicts)
                rows = Layout(result.output_data).sequence["tracks"][1]["parts"][0]["controllers"]
                for name, value in (("pitchBend", -157), ("pitchBendSens", 5)):
                    events = next(r["events"] for r in rows if r["name"] == name)
                    self.assertEqual(step_values([550], events, 0)[0], value)


from dataclasses import replace

from time import perf_counter


import numpy as np

from vwa.formats.curve_codec import validate_noop_roundtrip, CurveCodecRegistry
from vwa.formats.edit_bindings import extract_editable_score, rebind_binding
from vwa.formats.edit_ir import (
    QUARTER,
    CurveSegment,
    EditableCurve,
    SplineAnchor,
    ticks_to_music_time,
    music_time_to_ticks,
    semitones_to_cents,
    cents_to_semitones,
    freeze_mapping,
    bytes_sha256,
)
from vwa.tuning.curve_evaluator import evaluate_anchors, evaluate_curve, project_viewport
from vwa.tuning.tuning_clock import ProjectClock, SV_QUARTER
from vwa.tuning.tuning_pitch_layer import _pchip_values


class EditTests(unittest.TestCase):
    def test_clock(self):
        self.assertEqual(QUARTER, SV_QUARTER)
        for ppq in (480, 997, QUARTER):
            for x in (-13, 0, 10**9 + 1):
                self.assertEqual(music_time_to_ticks(ticks_to_music_time(x, ppq), ppq), x)
        self.assertEqual(cents_to_semitones(semitones_to_cents(62.25)), 62.25)
        clock = ProjectClock(
            dict(tempo=[dict(position=0, bpm=120), dict(position=QUARTER, bpm=60)]),
            step=QUARTER // 480,
            native_origin=1920,
        )
        self.assertEqual(clock.native_tick_to_music_time(2400), QUARTER)
        self.assertEqual(clock.music_time_to_native_tick(QUARTER), 2400)
        self.assertEqual(clock.interval_to_seconds(0, 2 * QUARTER), 1.5)
        with self.assertRaises(TypeError):
            freeze_mapping({"a": [{}]})["a"][0]["k"] = 1

    def test_identity(self):
        notes = [dict(id="a", onset=1, pitch=60), dict(onset=2, pitch=61)]
        data = {"tracks": [{"mainGroup": {"notes": notes}}]}
        score = extract_editable_score(data, "svp", source_bytes=b"original")
        self.assertEqual(score.source_sha256, bytes_sha256(b"original"))
        self.assertTrue(validate_noop_roundtrip(score, original_data=data).ok)
        a, b = score.notes.values()
        notes.insert(0, dict(onset=0, pitch=58))
        notes[2]["pitch"] += 1
        ids = {b.binding.fingerprint: b.note_id, a.binding.fingerprint: "ignored"}
        updated = extract_editable_score(data, "svp", persisted_ids=ids)
        self.assertIn(a.note_id, updated.notes)
        self.assertEqual(updated.notes[b.note_id].pitch_cents, 6200)
        self.assertEqual(rebind_binding(b.binding, updated.bindings.values()).status, "moved")
        self.assertEqual(rebind_binding(b.binding, [b.binding, b.binding]).status, "ambiguous")
        notes.pop(1)
        self.assertEqual(
            rebind_binding(a.binding, extract_editable_score(data, "svp").bindings.values()).status, "missing"
        )
        self.assertFalse(validate_noop_roundtrip(score).ok)
        registry = CurveCodecRegistry()

        class Codec:
            host = "svp"

        codec = Codec()
        registry.register(codec)
        self.assertEqual(registry.list(), ("svp",))
        self.assertIs(registry.get("svp"), codec)

    def test_invalid(self):
        score = extract_editable_score({"tracks": [{"notes": [{"pitch": 61}]}]}, "ufdata")
        track = score.tracks[0]
        p = track.placements[0]
        n = replace(p.notes[0], pitch_cents=np.nan, native_payload_ref="missing")
        broken = replace(score, tracks=(replace(track, placements=(replace(p, notes=(n, n)),)),))
        self.assertTrue(
            {"duplicate_id", "non_finite", "unresolved_payload"}
            <= {i.code for i in validate_noop_roundtrip(broken).issues}
        )

    def test_modes(self):
        x = np.array([0, 4, 8, 12])
        y = np.array([0.0, 4.0, 6.0, 1.0])
        a = tuple(SplineAnchor(str(i), int(t), v) for i, (t, v) in enumerate(zip(x, y)))
        grid = np.arange(13)
        np.testing.assert_allclose(
            evaluate_anchors(a, grid, mode="pchip"), _pchip_values(x, y, grid), atol=1e-10
        )
        self.assertAlmostEqual(evaluate_anchors(a, [1], mode="cosine")[0], 2 - np.sqrt(2))
        self.assertEqual(evaluate_anchors(a, [1])[0], 1.0)
        self.assertEqual(evaluate_anchors(a, [2], mode="cubic")[0], 2.125)
        np.testing.assert_equal(
            evaluate_anchors((*a, SplineAnchor("last", 4, 99)), [-2, 4, 7, 13], mode="step", default=-1),
            [-1, 99, 99, 1],
        )
        s = CurveSegment("s", 0, 5, "linear", a[:2])
        curve = EditableCurve(
            "c",
            "p",
            "dyn",
            "native",
            "native",
            0,
            "placement",
            (),
            (s, replace(s, start=8, end=13, anchors=a[2:])),
            "native",
        )
        np.testing.assert_equal(evaluate_curve(curve, [4, 5, 7, 8], default=np.nan), [4, np.nan, np.nan, 6])
        view = project_viewport(curve, 0, 13, 1)
        self.assertEqual((view.segment_count, view.values_min[0], view.values_max[0]), (2, 0, 6))

    def test_baseline(self):
        class Native(dict):
            def __deepcopy__(self, memo):
                raise AssertionError("Native document copied")

        points = [v for i in range(400000) for v in (i * 1470000, i % 100)]
        param = Native(mode="linear", points=points)
        notes = [Native(onset=i * QUARTER, duration=QUARTER, pitch=60) for i in range(5000)]
        data = Native(tracks=[dict(mainGroup=dict(notes=notes, parameters=dict(loudness=param)))])
        size = len(json.dumps(data))
        start = perf_counter()
        score = extract_editable_score(data, "svp")
        elapsed = (perf_counter() - start) * 1000
        curve = next(iter(score.curves.values()))
        self.assertIs(score.payloads[curve.segments[0].native_payload_ref], param)
        self.assertEqual(len(score.notes), 5000)
        timings = []
        for i in range(60):
            start = i * QUARTER
            before = perf_counter()
            view = project_viewport(curve, start, start + 4 * QUARTER, 1024)
            timings.append(1000 * (perf_counter() - before))
            self.assertEqual(len(view.visible_anchors), 1920)
        p95 = np.percentile(timings, 95)
        overview = []
        for _ in range(25):
            before = perf_counter()
            view = project_viewport(curve, 0, points[-2] + 1, 1024)
            overview.append(1000 * (perf_counter() - before))
            self.assertEqual(len(view.visible_anchors), 400000)
            self.assertEqual(view.values_max.min(), 99)
        print(f"Overview P95 {np.percentile(overview, 95):.3f} ms")
        self.assertLess(np.percentile(overview, 95), 16)
        print(f"{size} bytes, 5000 notes, 400000 anchors, index {elapsed:.2f} ms, viewport P95 {p95:.3f} ms")
        self.assertLess(elapsed, 15000)
        self.assertLess(p95, 16)


from vwa.tuning.score_edit_engine import ScoreEditEngine


def op(action, **payload):
    return EditOperation(action, payload)


from vwa.tuning.edit_policy import HARD_BOUNDARY_CODES, HardBoundaryError, EditPolicy


class Transactions(unittest.TestCase):
    def setUp(self):
        self.group = dict(
            uuid="g",
            notes=[dict(onset=x, duration=10, pitch=60, lyrics="la") for x in (0, 20, 50)],
            parameters=dict(pitchDelta=dict(mode="linear", points=[0, 2, 52, 9])),
        )
        self.data = dict(
            library=[self.group],
            tracks=[dict(groups=[dict(groupID="g", blickAbsoluteBegin=20, blickAbsoluteEnd=50), dict(groupID="g")])],
        )
        score = extract_editable_score(self.data, "svp")
        self.pid = next(iter(score.placements))
        self.ids = list(score.notes)

    def test_scopes(self):
        operation = op("update", note_id=self.ids[1], patch=dict(pitch=65))
        preview = ScoreEditEngine.validate(self.data, "svp", EditPlan((operation,)))
        self.assertEqual(preview.conflicts[0].code, "SHARED_SCOPE_REQUIRED")
        linked = ScoreEditEngine.apply(self.data, "svp", EditPlan((operation,), EditPolicy(shared_scope="linked")))
        self.assertEqual(len(linked.preview.affected_placements), 2)
        detached = ScoreEditEngine.apply(
            self.data, "svp", EditPlan((op("detach_group", placement_id=self.pid), operation))
        )
        self.assertTrue(detached.ok, detached.preview.conflicts)
        old, new = detached.output_data["library"]
        self.assertEqual(old, self.group)
        self.assertEqual(new["notes"][1]["pitch"], 65)
        self.assertEqual(new["parameters"], old["parameters"])
        self.assertEqual(new["notes"][::2], old["notes"][::2])
        self.assertEqual(detached.output_data["tracks"][0]["groups"][1], dict(groupID="g"))

    def test_atomic(self):
        before = deepcopy(self.data)
        operations = (
            op("add", placement_id=self.pid, temp_id="x", note=dict(onset=32, duration=10, pitch=65, lyric="a")),
            op("transpose", note_ids=["$x"], semitones=2),
            op("set_anchors", note_id="$x", anchors=[[33, 1], [39, 3]]),
        )
        policy = EditPolicy(shared_scope="detach")
        plan = EditPlan(operations, policy)
        preview = ScoreEditEngine.preview(self.data, "svp", plan)
        self.assertTrue(preview.ok, preview.conflicts)
        result = ScoreEditEngine.apply(self.data, "svp", plan)
        self.assertEqual(result.preview, preview)
        self.assertIn(preview.created_ids["$x"], extract_editable_score(result.output_data, "svp").notes)
        self.assertEqual(result.output_data["library"][1]["notes"][2]["pitch"], 67)
        self.assertEqual(result.curve_receipts[0]["untouched_max_drift"], 0)
        self.assertIsNone(
            ScoreEditEngine.apply(self.data, "svp", EditPlan(operations, policy, dry_run=True)).output_data
        )
        for patch in (dict(pitch=128), dict(duration=0), dict(onset=25), dict(onset=48), dict(duration=float("nan"))):
            failed = ScoreEditEngine.apply(
                self.data, "svp", EditPlan((*operations, op("update", note_id="$x", patch=patch)), policy)
            )
            self.assertFalse(failed.ok)
            self.assertIsNone(failed.output_data)
        self.assertEqual(before, self.data)

    def test_curve_operations_and_failure(self):
        policy = EditPolicy(shared_scope="detach")

        def curve(action, **args):
            return op(action, placement_id=self.pid, start=22, end=40, channel="pitchDelta", **args)

        operations = (
            curve("draw_gesture", samples=[[23, 1], [30, 4], [35, 0]]),
            curve("nudge_region", delta=3),
            curve("shape_phrase", scale=0.9),
            curve("refit_sparse"),
            curve("clear_region"),
        )
        receipt = ScoreEditEngine.apply(self.data, "svp", EditPlan(operations, policy))
        self.assertTrue(receipt.ok, receipt.preview.conflicts)
        self.assertEqual(len(receipt.curve_receipts), 5)
        failed = ScoreEditEngine.apply(
            self.data,
            "svp",
            EditPlan(
                (
                    *operations,
                    op("draw_gesture", placement_id=self.pid, channel="systemPitchDelta", samples=[[23, 1], [25, 2]]),
                ),
                policy,
            ),
        )
        self.assertEqual(failed.preview.conflicts[0].code, "UNREPRESENTABLE_CURVE")
        self.assertIsNone(failed.output_data)

    def test_recovery(self):
        self.assertEqual(len(HARD_BOUNDARY_CODES), 12)
        for code in HARD_BOUNDARY_CODES:
            self.assertTrue(HardBoundaryError(code).conflict.recovery_suggestions)
        for fmt, plan, code in [
            ("svp", EditPlan((), expected_source_sha256="bad"), "STALE_REVISION"),
            ("acep2", EditPlan(()), "UNSAFE_CONTAINER_WRITE"),
            ("svp", EditPlan((op("delete", note_ids=["missing"]),)), "AMBIGUOUS_TARGET"),
            ("svp", EditPlan((op("add"),) * 4097), "RESOURCE_LIMIT"),
        ]:
            self.assertEqual(ScoreEditEngine.preview(self.data, fmt, plan).conflicts[0].code, code)


if __name__ == '__main__':
    unittest.main()
