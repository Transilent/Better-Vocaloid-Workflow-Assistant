"""Ui navigation and controls regression tests."""
from __future__ import annotations

import unittest
import json
import os
from pathlib import Path
import tempfile

APP = Path(__file__).resolve().parents[1]


class Tier3UxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert os.environ.get("BVWA_TESTING") == "1"

    def test_config_migration(self):
        from vwa.app import vwa_config as sp
        with tempfile.TemporaryDirectory(dir=APP / "work", prefix="tier3-m1-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            (root / "config.json").write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
            prefs = sp.load_preferences(root)
            # New users see onboarding tour first, NOT What's New simultaneously
            assert sp.tour_due(prefs) is True
            assert sp.whats_new_due("3.0.0", prefs) is False

            # Existing users who already completed tour see What's New once per feature version
            sp.finish_tour(root, "completed")
            prefs2 = sp.load_preferences(root)
            assert sp.tour_due(prefs2) is False
            assert sp.whats_new_due("3.0.0", prefs2) is True
            sp.dismiss_whats_new(root, "3.0.0")
            prefs3 = sp.load_preferences(root)
            assert sp.whats_new_due("3.0.0", prefs3) is False
            assert sp.whats_new_due("9.9.9", prefs3) is True

            # Per-page micro-tips persistence & reset
            assert sp.page_tip_seen(prefs3, "chorus") is False
            sp.mark_page_tip_seen(root, "chorus")
            assert sp.page_tip_seen(sp.load_preferences(root), "chorus") is True
            sp.reset_page_tips(root)
            assert sp.page_tip_seen(sp.load_preferences(root), "chorus") is False

    def test_window_geometry(self):
        # --- T3-M2: Multi-monitor-safe window geometry & route persistence ---
        from vwa.state import ui_state as ui_state

        with tempfile.TemporaryDirectory(dir=APP / "work", prefix="tier3-m2-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            ui_state.save_last_route("chorus", root=root)
            assert ui_state.load_last_route(root) == "chorus"
            ui_state.save_last_route("nonexistent_route", root=root)
            assert ui_state.load_last_route(root) == "chorus", "Invalid routes must not overwrite last_route"

            # Valid window on primary screen clamps cleanly
            screens = [(0, 0, 1920, 1080)]
            geo = ui_state.clamp_window_geometry({"x": 100, "y": 80, "width": 1440, "height": 900, "maximized": True}, screens)
            assert geo == {"x": 100, "y": 80, "width": 1440, "height": 900, "maximized": True}

            # Unplugged second monitor (saved at x=2400) safely falls back to None (primary centered)
            offscreen = ui_state.clamp_window_geometry({"x": 2400, "y": 100, "width": 1280, "height": 800}, screens)
            assert offscreen is None, "Offscreen unplugged-monitor geometry must not be restored blindly"

            # Oversized window clamps to screen bounds
            clamped = ui_state.clamp_window_geometry({"x": 50, "y": 50, "width": 2560, "height": 1440}, screens)
            assert clamped is not None and clamped["width"] == 1920 and clamped["height"] == 1080

    def test_draft_recovery(self):
        # --- T3-M3: Crash-safe draft recovery, Windows taskbar progress & Toast stack ---
        from vwa.state import draft_recovery as dr
        from vwa.chorus.chorus_project import ChorusProject
        from vwa.mixdown.mixdown_workspace_state import MixdownWorkspaceState

        with tempfile.TemporaryDirectory(dir=APP / "work", prefix="tier3-m3-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            # 1. Chorus draft write / read / clear
            proj = ChorusProject.fresh("测试合唱草稿")
            assert dr.has_draft("chorus", root) is False
            dr.write_chorus_draft(proj, source_path="demo.vwachorus", root=root)
            assert dr.has_draft("chorus", root) is True
            meta = dr.read_draft_meta("chorus", root)
            assert meta is not None and "测试合唱草稿" in meta["label"]
            assert dr.chorus_draft_project_path(root).is_file()
            assert dr.clear_draft("chorus", root) is True
            assert dr.has_draft("chorus", root) is False

            # 2. Mixdown draft save / apply roundtrip
            fake_wav = root / "vocal.wav"
            fake_wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
            st = MixdownWorkspaceState()
            st.set_source("vocal-1", str(fake_wav))
            st.set_track("vocal-1", "gain", -3.5)
            st.set_option("reverb_enabled", True)
            st.set_option("reverb_mix", 0.22)
            payload = dr.mixdown_state_to_draft(st)
            dr.save_draft("mixdown", payload, label="vocal", root=root)
            assert dr.has_draft("mixdown", root) is True

            restored_st = MixdownWorkspaceState()
            loaded = dr.load_draft("mixdown", root)
            assert loaded is not None
            restored_count = dr.apply_mixdown_draft(restored_st, loaded["payload"])
            assert restored_count == 1
            assert restored_st.reverb_enabled is True
            assert abs(restored_st.reverb_mix - 0.22) < 1e-6
            v1 = next(t for t in restored_st.tracks if t["id"] == "vocal-1")
            assert abs(v1["gain"] - (-3.5)) < 1e-6
            assert dr.clear_draft("mixdown", root) is True

    def test_taskbar_and_toasts(self):
        from vwa.ui import win_taskbar as wt
        # 3. Windows taskbar pure state reducer & safe disabled no-op
        assert wt.compute_taskbar_state([]) == ("none", 0, 0)
        assert wt.compute_taskbar_state([], has_recent_error=True) == ("error", 0, 0)
        assert wt.compute_taskbar_state([{"kind": "preparation"}]) == ("indeterminate", 0, 0)
        assert wt.compute_taskbar_state([{"fraction": 0.425}]) == ("progress", 425, 1000)
        assert wt.compute_taskbar_state([{"done": 3, "total": 10}]) == ("progress", 3, 10)
        tb = wt.TaskbarProgress(hwnd=0, enabled=False)
        tb.sync_operations([{"fraction": 0.5}])
        tb.sync_operations([])
        tb.close()

        # 4. Toast stack & RecoveryBanner QML contracts
        toast_qml = (APP / "src/quick_ui/UiToastStack.qml").read_text(encoding="utf-8")
        assert 'objectName: "uiToastStack"' in toast_qml and "onToastRequested" in toast_qml
        banner_qml = (APP / "src/quick_ui/RecoveryBanner.qml").read_text(encoding="utf-8")
        assert 'objectName: "recoveryBanner"' in banner_qml and "restoreChorusDraft" in banner_qml and "restoreMixdownDraft" in banner_qml

    def test_recent_files_and_drop(self):
        # --- T3-M4: Global MRU, window-level smart drop & full Ctrl+K palette ---
        from vwa.state import ui_state as ri

        with tempfile.TemporaryDirectory(dir=APP / "work", prefix="tier3-m4-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            f1 = root / "song_a.vwachorus"
            f2 = root / "song_b.svp"
            f3 = root / "missing.ustx"
            f1.write_text("{}", encoding="utf-8")
            f2.write_text("{}", encoding="utf-8")
            f3.write_text("{}", encoding="utf-8")

            ri.record_recent(f1, "chorus", title="Song A", root=root)
            ri.record_recent(f2, "tuning", title="Song B", root=root)
            ri.record_recent(f3, "project_convert", title="Song C", root=root)
            ri.record_recent(f1, "chorus", title="Song A Updated", root=root)
            rows = ri.list_recent(root=root)
            assert len(rows) == 3 and rows[0]["title"] == "Song A Updated"

            # Missing file auto-prunes cleanly
            f3.unlink()
            rows2 = ri.list_recent(root=root)
            assert len(rows2) == 2 and all(r["fileName"] != "missing.ustx" for r in rows2)
            ri.clear_recent(root=root)
            assert ri.list_recent(root=root) == []

        # Smart drop classifier
        d_chorus = ri.classify_dropped_files(["/tmp/test.vwachorus"])
        assert d_chorus["category"] == "chorus_project" and len(d_chorus["targets"]) == 1
        d_svp = ri.classify_dropped_files(["/tmp/song.svp"])
        assert d_svp["category"] == "vocal_project" and {t["id"] for t in d_svp["targets"]} == {"tuning_project", "convert_project", "chorus_score"}
        d_wav = ri.classify_dropped_files(["/tmp/vocal.wav"])
        assert d_wav["category"] == "audio" and {t["id"] for t in d_wav["targets"]} == {"prep_audio", "chorus_audio", "mixdown_vocal"}
        d_mp4 = ri.classify_dropped_files(["/tmp/pv.mp4"])
        assert d_mp4["category"] == "video" and {t["id"] for t in d_mp4["targets"]} == {"video_source", "prep_audio"}

        drop_qml = (APP / "src/quick_ui/GlobalDropOverlay.qml").read_text(encoding="utf-8")
        assert 'objectName: "globalDropOverlay"' in drop_qml and "inspectDropUrls" in drop_qml

    def test_device_recovery(self):
        # --- T3-M5: WASAPI device recovery, 60fps Canvas overlays, Happy Eyeballs mirror race & Prep queue ---
        from vwa.mixdown import audio_device_recovery as adr

        # 1. WASAPI reconnect guard (bounded 1-shot + cooldown)
        now_box = [100.0]
        guard = adr.DeviceReconnectGuard(max_attempts=1, cooldown_seconds=2.0, clock=lambda: now_box[0])
        assert adr.is_recoverable_device_error("WASAPI playback device stopped or was disconnected unexpectedly") is True
        assert adr.is_recoverable_device_error("invalid wav header") is False
        assert guard.should_attempt("WASAPI playback device stopped") is True
        guard.mark_attempt()
        assert guard.should_attempt("WASAPI playback device stopped") is False, "Must not loop reconnects"
        now_box[0] = 105.0
        guard.reset()
        assert guard.should_attempt("WASAPI playback device stopped") is True

        # Device name resolution
        fake_devs = [{"index": 0, "name": "Speakers (Realtek)", "is_default": True}, {"index": 1, "name": "USB DAC", "is_default": False}]
        assert adr.resolve_device_index("", devices=fake_devs) == -1
        assert adr.resolve_device_index("USB DAC", devices=fake_devs) == 1
        assert adr.resolve_device_index("Missing Headset", devices=fake_devs) == -1

    def test_mirror_racing(self):
        from vwa.preparation import download_sources as ds
        from vwa.app import mirror_probe as mp
        # 2. Happy Eyeballs mirror racing with 24h health cache
        with tempfile.TemporaryDirectory(dir=APP / "work", prefix="tier3-m5-mirror-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            cands = [
                "https://github.com/org/repo/releases/download/v1/a.zip",
                "https://api.gitproxy.dev/github.com/org/repo/releases/download/v1/a.zip",
                "https://gh-proxy.com/https://github.com/org/repo/releases/download/v1/a.zip",
            ]
            latencies = {
                "github.com": (False, 9999.0),
                "api.gitproxy.dev": (True, 180.0),
                "gh-proxy.com": (True, 45.0),
            }
            def fake_probe(url, timeout):
                from urllib.parse import urlsplit
                return latencies[urlsplit(url).hostname]

            import time as _t
            from urllib.parse import urlsplit as _urlsplit
            ranked = mp.rank_candidates(cands, root=root, allow_probe=True, probe_fn=fake_probe, now=_t.time())
            assert [_urlsplit(u).hostname for u in ranked] == ["gh-proxy.com", "api.gitproxy.dev", "github.com"]
            # Cached hit works without re-probing
            ranked_cached = ds.ranked_download_urls(cands[0], "auto", allow_probe=False, root=root)
            assert _urlsplit(ranked_cached[0]).hostname == "gh-proxy.com" and _urlsplit(ranked_cached[-1]).hostname == "github.com"

    def test_queue_and_canvas(self):
        from vwa.preparation.preparation_queue import PrepQueueStore
        # 3. Multi-song Preparation Queue persistence
        with tempfile.TemporaryDirectory(dir=APP / "work", prefix="tier3-m5-queue-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            q = PrepQueueStore(root)
            s1 = root / "first.wav"
            s2 = root / "second.flac"
            s1.write_bytes(b"0")
            s2.write_bytes(b"1")
            e1 = q.enqueue(s1, title="Song 1")
            e2 = q.enqueue(s2, title="Song 2")
            assert [r["title"] for r in q.list_items()] == ["Song 1", "Song 2"]
            assert q.move(e2["id"], -1) is True
            assert [r["title"] for r in q.list_items()] == ["Song 2", "Song 1"]
            popped = q.dequeue()
            assert popped is not None and popped["title"] == "Song 2"
            assert q.remove(e1["id"]) is True
            assert q.list_items() == []

        # 4. Dual-layer GPU-composited Canvas / native SceneGraph verification
        pitch_qml = (APP / "src/quick_ui/ChorusPitchLane.qml").read_text(encoding="utf-8")
        assert "schedulePlotPaint" in pitch_qml and "id: marqueeOverlay" in pitch_qml and "id: splitHoverLine" in pitch_qml
        tuning_qml = (APP / "src/quick_ui/TuningTimeline.qml").read_text(encoding="utf-8")
        assert "TuningScorePaintItem" in tuning_qml and "id: tuningMarqueeOverlay" in tuning_qml

        print("PASS: Tier 3 M1-M5 (full UX infra, WASAPI recovery, 60fps Canvas, mirror racing, prep queue)")


import sys


SRC = APP / 'src'
for entry in (str(APP), str(SRC)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


class Wave3CUiBaseTests(unittest.TestCase):
    """Static & pure-Python verification of 3C-1 UI base unification and RouteSpec."""

    def test_workspace_theme_clone_removed(self):
        self.assertFalse((SRC / 'quick_ui' / 'core' / 'WorkspaceTheme.qml').exists())
        for qml in (SRC / 'quick_ui').rglob('*.qml'):
            text = qml.read_text(encoding='utf-8')
            self.assertNotIn('WorkspaceTheme', text, f'Stale WorkspaceTheme reference in {qml.name}')

    def test_main_qml_uses_hibernation_not_45s_pruner(self):
        main_qml = (SRC / 'quick_ui' / 'Main.qml').read_text(encoding='utf-8')
        self.assertNotIn('pagePruner', main_qml)
        self.assertNotIn('prunePages', main_qml)
        self.assertNotIn('45000', main_qml)
        self.assertRegex(main_qml, r'\bactive\s*:\s*visited\b')
        self.assertIn('pageActive', main_qml)
        self.assertRegex(main_qml, r'\bproperty\s*:\s*"translator"')

    def test_uislider_uses_qt6_binding_restore_mode(self):
        slider_qml = (SRC / 'quick_ui' / 'UiSlider.qml').read_text(encoding='utf-8')
        self.assertRegex(slider_qml, r'\brestoreMode\s*:\s*Binding\.RestoreBinding\b')
        self.assertNotIn('adjustmentStep', slider_qml)

    def test_tuning_timeline_eliminated_json_binding_churn(self):
        timeline_qml = (SRC / 'quick_ui' / 'TuningTimeline.qml').read_text(encoding='utf-8')
        self.assertNotIn('JSON.stringify', timeline_qml)
        self.assertNotIn('JSON.parse', timeline_qml)

    def test_typed_route_spec_registry(self):
        from vwa.state.workspace_routes import (
            PAGE_SPECS,
            ROUTE_BY_ID,
            ROUTE_SPECS,
            RouteSpec,
            canonical_route,
            is_stage_tool,
            resolve_route,
            restorable_routes,
            same_section,
        )

        self.assertEqual(len(ROUTE_SPECS), len(PAGE_SPECS))
        self.assertIsInstance(ROUTE_BY_ID['processing'], RouteSpec)
        self.assertEqual(canonical_route('workflow'), 'processing')
        self.assertEqual(canonical_route('subtitles'), 'processing')
        self.assertEqual(canonical_route('storage'), 'updates')
        self.assertEqual(canonical_route('unknown_route', default='processing'), 'processing')
        self.assertTrue(is_stage_tool('components'))
        self.assertFalse(is_stage_tool('audio_mixdown'))
        self.assertFalse(same_section('publishing', 'video_mixdown'))
        self.assertTrue({'publishing', 'video_mixdown'} <= restorable_routes())
        self.assertTrue(same_section('workflow', 'processing'))
        self.assertFalse(same_section('tuning', 'chorus'))
        self.assertIsNotNone(resolve_route(ROUTE_BY_ID['audio_mixdown']))
        restorable = restorable_routes()
        self.assertIn('audio_mixdown', restorable)
        self.assertNotIn('components', restorable)

    def test_vertical_controller_decomposition_bounds(self):
        # Exact facade line ceilings are enforced once in test_architecture_guards.py;
        # keep this test focused on verifying the decomposed vertical slice files exist.
        slices = (
            'quick_tuning_studio.py',
            'quick_tuning_review.py',
            'quick_tuning_edits.py',
            'quick_tuning_presets.py',
            'quick_bridge_preparation.py',
            'quick_bridge_tasks.py',
            'quick_chorus_edits.py',
            'quick_chorus_playback.py',
            'quick_mixdown_controls.py',
            'quick_mixdown_presets.py',
            'quick_undo.py',
            'quick_models.py',
        )
        for name in slices:
            self.assertTrue((SRC / 'vwa' / 'ui' / name).is_file(), f'Missing Wave 3C slice {name}')


class Wave3CQtRuntimeTests(unittest.TestCase):
    """Qt6 offscreen verification of QUndoStack, TypedDictListModel, UiSlider bindings, and controller MRO."""

    @classmethod
    def _qt_available(cls) -> bool:
        try:
            import PySide6  # noqa: F401
            return True
        except ImportError:
            return False

    def test_qt_undo_history_snapshot_and_command_modes(self):
        if not self._qt_available():
            self.skipTest('PySide6 not provisioned in this light environment')
        from PySide6.QtGui import QGuiApplication, QUndoStack
        from vwa.ui.quick_undo import QtUndoHistory

        _app = QGuiApplication.instance() or QGuiApplication([])
        history = QtUndoHistory(limit=2)
        self.assertIsInstance(history.stack, QUndoStack)
        self.assertFalse(history.can_undo)
        self.assertFalse(history.can_redo)

        state = {'v': 0}
        undo_signals: list[bool] = []
        history.canUndoChanged.connect(undo_signals.append)

        # Record 3 edits against limit=2 -> oldest (v=0) is evicted by QUndoStack
        for nxt in (1, 2, 3):
            history.record(state['v'])
            state['v'] = nxt
        self.assertTrue(history.can_undo)
        self.assertEqual(history.count, 2)
        self.assertIn(True, undo_signals)

        # Undo 3 -> 2 -> 1, then further undo returns False
        self.assertTrue(history.undo(state['v'], lambda prev: state.__setitem__('v', prev)))
        self.assertEqual(state['v'], 2)
        self.assertTrue(history.can_redo)
        self.assertTrue(history.undo(state['v'], lambda prev: state.__setitem__('v', prev)))
        self.assertEqual(state['v'], 1)
        self.assertFalse(history.undo(state['v'], lambda prev: state.__setitem__('v', prev)))

        # Redo 1 -> 2 -> 3
        self.assertTrue(history.redo(state['v'], lambda nxt: state.__setitem__('v', nxt)))
        self.assertEqual(state['v'], 2)
        self.assertTrue(history.redo(state['v'], lambda nxt: state.__setitem__('v', nxt)))
        self.assertEqual(state['v'], 3)
        self.assertFalse(history.can_redo)

        # Explicit QUndoCommand callback mode
        history.clear()
        self.assertEqual(history.count, 0)
        box = [10]
        history.push_command('Add 5', lambda: box.__setitem__(0, box[0] - 5), lambda: box.__setitem__(0, box[0] + 5))
        self.assertEqual(box[0], 15)
        self.assertEqual(history.undo_text, 'Add 5')
        self.assertTrue(history.undo())
        self.assertEqual(box[0], 10)
        self.assertTrue(history.redo())
        self.assertEqual(box[0], 15)

    def test_typed_list_model_incremental_diff_and_proxy_filter(self):
        if not self._qt_available():
            self.skipTest('PySide6 not provisioned in this light environment')
        from PySide6.QtGui import QGuiApplication
        from vwa.ui.quick_models import FilteredListProxyModel, TypedDictListModel

        _app = QGuiApplication.instance() or QGuiApplication([])
        model = TypedDictListModel(
            None,
            (('id', 'id'), ('title', 'title'), ('state', 'state')),
            key_field='id',
        )
        resets = []
        inserts = []
        updates = []
        model.modelReset.connect(lambda: resets.append(1))
        model.rowsInserted.connect(lambda _p, first, last: inserts.append((first, last)))
        model.dataChanged.connect(lambda tl, br, _r: updates.append((tl.row(), br.row())))

        model.replace_rows([
            {'id': 'a', 'title': 'Song Alpha', 'state': 'done'},
            {'id': 'b', 'title': 'Song Beta', 'state': 'running'},
        ])
        self.assertEqual(model.count, 2)
        self.assertEqual(model.rowAt(0)['title'], 'Song Alpha')

        # Incremental update + append should NOT trigger full modelReset
        resets.clear()
        inserts.clear()
        updates.clear()
        model.replace_rows([
            {'id': 'a', 'title': 'Song Alpha', 'state': 'done'},
            {'id': 'b', 'title': 'Song Beta v2', 'state': 'done'},
            {'id': 'c', 'title': 'Song Gamma', 'state': 'failed'},
        ])
        self.assertEqual(len(resets), 0)
        self.assertTrue(inserts or updates)
        self.assertEqual(model.count, 3)

        proxy = FilteredListProxyModel(search_fields=('title', 'state'))
        proxy.setSourceModel(model)
        self.assertEqual(proxy.rowCount(), 3)
        proxy.setQuery('gamma')
        self.assertEqual(proxy.rowCount(), 1)
        proxy.setQuery('')
        proxy.set_predicate(lambda row: row.get('state') == 'done')
        self.assertEqual(proxy.rowCount(), 2)

    def test_uislider_preserves_external_binding_on_edit(self):
        if not self._qt_available():
            self.skipTest('PySide6 not provisioned in this light environment')
        from PySide6.QtCore import QObject, QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtTest import QTest

        _app = QGuiApplication.instance() or QGuiApplication([])
        engine = QQmlApplicationEngine()
        engine.addImportPath(str(SRC / 'quick_ui'))
        qml = '''
        import QtQuick
        import QtQuick.Window
        import VwaTheme

        Window {
            id: win
            width: 320; height: 120; visible: true
            property real modelGain: 0.25
            property real lastMoved: -1
            UiSlider {
                id: boundSlider
                objectName: "boundSlider"
                width: 280
                from: 0; to: 1; stepSize: 0.01
                value: win.modelGain
                onMoved: {
                    win.lastMoved = value
                    win.modelGain = value
                }
            }
        }
        '''
        engine.loadData(qml.encode('utf-8'), QUrl.fromLocalFile(str(SRC / 'quick_ui' / '_bound_slider_test.qml')))
        roots = engine.rootObjects()
        self.assertTrue(roots, 'Failed to load bound UiSlider scene')
        win = roots[0]
        try:
            QTest.qWait(30)
            slider = win.findChild(QObject, 'boundSlider')
            self.assertIsNotNone(slider)
            # Trigger editValue through QML meta-object
            slider.editValue(0.75, True)
            QTest.qWait(20)
            self.assertAlmostEqual(win.property('lastMoved'), 0.75, places=3)
            self.assertAlmostEqual(slider.property('value'), 0.75, places=3)
            # Verify external binding is STILL intact after editValue!
            win.setProperty('modelGain', 0.40)
            QTest.qWait(20)
            self.assertAlmostEqual(slider.property('value'), 0.40, places=3)
        finally:
            win.close()

    def test_decomposed_controllers_expose_mixin_slots_on_metaobject(self):
        if not self._qt_available():
            self.skipTest('PySide6 not provisioned in this light environment')
        from vwa.ui.quick_bridge import QuickBridge
        from vwa.ui.quick_bridge_preparation import QuickBridgePreparationMixin
        from vwa.ui.quick_bridge_tasks import QuickBridgeTasksMixin
        from vwa.ui.quick_chorus import QuickChorus
        from vwa.ui.quick_chorus_edits import QuickChorusEditsMixin
        from vwa.ui.quick_chorus_playback import QuickChorusPlaybackMixin
        from vwa.ui.quick_mixdown import QuickMixdown
        from vwa.ui.quick_mixdown_controls import QuickMixdownControlsMixin
        from vwa.ui.quick_mixdown_presets import QuickMixdownPresetsMixin
        from vwa.ui.quick_tuning import QuickTuning
        from vwa.ui.quick_tuning_edits import QuickTuningEditsMixin
        from vwa.ui.quick_tuning_presets import QuickTuningPresetsMixin
        from vwa.ui.quick_tuning_review import QuickTuningReviewMixin
        from vwa.ui.quick_tuning_studio import QuickTuningStudioMixin

        self.assertTrue(issubclass(QuickTuning, (QuickTuningStudioMixin, QuickTuningReviewMixin, QuickTuningEditsMixin, QuickTuningPresetsMixin)))
        self.assertTrue(issubclass(QuickBridge, (QuickBridgePreparationMixin, QuickBridgeTasksMixin)))
        self.assertTrue(issubclass(QuickChorus, (QuickChorusEditsMixin, QuickChorusPlaybackMixin)))
        self.assertTrue(issubclass(QuickMixdown, (QuickMixdownControlsMixin, QuickMixdownPresetsMixin)))

        for cls, expected_slots in (
            (QuickTuning, ('applyStudioStyle', 'applyReviewFix', 'undoRegions', 'exportCandidate')),
            (QuickBridge, ('startPreparation', 'refreshTasks', 'installSelected', 'deleteSelectedTask')),
            (QuickChorus, ('autoAlignScore', 'analyze', 'exportStems', 'togglePlay')),
            (QuickMixdown, ('setBand', 'alignStudioTrack', 'exportMix', 'undoPreset')),
        ):
            meta = cls.staticMetaObject
            method_names = {bytes(meta.method(i).name()).decode('utf-8') for i in range(meta.methodCount())}
            for slot_name in expected_slots:
                self.assertIn(slot_name, method_names, f'{cls.__name__} missing Qt meta-object slot {slot_name}')


if __name__ == '__main__':
    unittest.main()
