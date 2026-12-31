"""Regression coverage for the VWA 4.1.0 interface-experience handoff.

Covers the structural fixes for Issue A (text is not part of the liquid-glass
capture layer), Issue B (optimistic/non-blocking navigation, async/hibernating
PageLoader, hidden idle prefetch, lazy ResultsPage detail/dialogs, background
history groups and deferred size scans) and Issue C's bridge filtering side.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('VWA_TESTING', '1')
os.environ.setdefault('BVWA_TESTING', '1')
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from vwa.ui.quick_app import create_workspace
from vwa.ui.quick_history import MEASURE_DELAY_MS
from vwa.ui.win_taskbar import TaskbarProgress
from vwa.state.project_state import update_project


APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'


from tests.qt_harness import _visual_walk
from tests.qt_harness import find_item


def _texts(root):
    values = []
    for node in _visual_walk(root):
        try:
            value = node.property('text')
        except (AttributeError, TypeError):
            continue
        if isinstance(value, str) and value:
            values.append(value)
    return values


def _descendant(root, target):
    stack = [root]
    seen = set()
    refs = []
    while stack:
        node = stack.pop()
        if node is None or id(node) in seen:
            continue
        if node is target:
            return True
        seen.add(id(node))
        refs.append(node)
        try:
            stack.extend(node.childItems())
        except (AttributeError, TypeError):
            pass
    return False


class UiExperienceRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self._workspaces = []

    def tearDown(self):
        for engine, window, bridge in reversed(self._workspaces):
            try:
                bridge.close()
            finally:
                window.close()
                engine.deleteLater()
        self.app.processEvents()

    def open_workspace(self, *, viewport=(1440, 900), scale=100, defer_song_apply=False):
        engine, window, bridge, _ = create_workspace(
            self.app, root=Path.cwd(), show=True, viewport=viewport, scale=scale,
            defer_song_apply=defer_song_apply,
        )
        self._workspaces.append((engine, window, bridge))
        return window, bridge

    def wait_until(self, predicate, *, timeout=8.0, message='condition did not settle'):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            value = predicate()
            if value:
                return value
            QTest.qWait(10)
        self.fail(message)

    def page_ready(self, window, route, *, timeout=8.0):
        loader = find_item(window, 'shellLoader_' + route)
        pages = find_item(window, 'shellPages')

        def ready():
            return (loader is not None and loader.property('item') is not None
                    and loader.property('visible')
                    and (pages is None or pages.property('currentRoute') == route))

        self.wait_until(ready, timeout=timeout, message=f'page {route} did not become ready')
        return loader

    # ------------------------------------------------------------------ Issue A + sidebar
    def test_segmented_and_sidebar_liquid_glass_lens_refraction_and_warmup(self):
        seg = (SRC / 'quick_ui/core/UiSegmentedControl.qml').read_text(encoding='utf-8')
        # Structural proof from source: segmented control preserves real CNDY1390/liquid-glass-surfaces
        # refraction (choices inside trackLayer, glass lens above at z: 10, pointer at z: 20)
        # while guaranteeing non-empty first-frame / offscreen-prefetch captures via 2-frame warmup.
        self.assertIn('id: trackLayer', seg)
        self.assertIn('objectName: "segmentTrackLayer"', seg)
        self.assertIn('objectName: "segmentChoices"', seg)
        self.assertIn('sourceItem: trackLayer', seg)
        self.assertIn('choices', seg[seg.index('id: trackLayer'):seg.index('// Real-time Liquid Glass')])
        self.assertNotIn('live: true', seg)
        self.assertIn('live: segments.glassLive', seg)
        self.assertIn('property int glassWarmupFrames: 0', seg)
        self.assertIn('segments.glassWarmupFrames = 2', seg)
        self.assertIn('running: segments.glassLive && segments.glassWarmupFrames > 0', seg)
        self.assertIn('segments.finishGlassWarmup()', seg)
        self.assertNotIn('function onFrameSwapped()', seg)
        self.assertIn('readonly property bool liquidGlassMounted:', seg)
        self.assertIn('active: segments.liquidGlassMounted', seg)
        self.assertIn('visible: segments.liquidGlassActive', seg)
        self.assertIn('function onFontChanged()', seg)
        self.assertIn('glassSource.scheduleUpdate()', seg)
        self.assertIn('onTextChanged:', seg)

        menu_item = (SRC / 'quick_ui/core/UiMenuItem.qml').read_text(encoding='utf-8')
        self.assertNotIn('implicitWidth: visible ?', menu_item)

        main = (SRC / 'quick_ui/Main.qml').read_text(encoding='utf-8')
        sidebar_qml = (SRC / 'quick_ui/ShellSidebar.qml').read_text(encoding='utf-8')
        # Sidebar look is restored to the 1d3699f baseline: lens sits above the full
        # content (including labels/icons), no backdrop-only capture and no 2D capsule.
        self.assertIn('color: theme.glassSidebar', sidebar_qml)
        self.assertNotIn('sidebarNavBackdrop', sidebar_qml)
        self.assertNotIn('sidebarNavLiquidGlassBackdrop', sidebar_qml)
        self.assertNotIn('navMotionCapsule', sidebar_qml)
        self.assertIn('sourceItem: sidebarNavContent', sidebar_qml)
        self.assertIn('live: sidebar.navGlassLive', sidebar_qml)
        loader = re.search(r'Loader\s*\{[^{}]*\bid\s*:\s*sidebarNavGlassLoader\b[^{}]*', sidebar_qml)
        self.assertIsNotNone(loader)
        self.assertRegex(loader.group(), r'\bz\s*:\s*5\b')
        self.assertRegex(loader.group(), r'\bonLoaded\s*:')
        self.assertNotIn('navGlassPill.visible', sidebar_qml)
        self.assertNotRegex(sidebar_qml, r'\bz\s*:\s*2\s*;?\s*ColumnLayout\b')
        # First-frame / content-change warmup: live two frames, then one cached capture.
        self.assertIn('property int navGlassWarmupFrames: 0', sidebar_qml)
        self.assertIn('live: sidebar.navGlassLive', sidebar_qml)
        self.assertIn('sidebar.navGlassWarmupFrames = 2', sidebar_qml)
        self.assertIn('running: sidebar.navGlassLive && sidebar.navGlassWarmupFrames > 0', sidebar_qml)
        self.assertIn('sidebar.navGlassWarmupFrames -= 1', sidebar_qml)
        self.assertIn('sidebar.finishNavGlassWarmup()', sidebar_qml)
        self.assertNotIn('function onFrameSwapped()', sidebar_qml)
        self.assertIn('function hasLoadingPage(excludeRoute)', main)
        self.assertIn('function drainPendingPageLoad()', main)
        self.assertIn('function onFontChanged()', sidebar_qml)
        self.assertIn('navGlassSource.scheduleUpdate()', sidebar_qml)
        self.assertIn('onTextChanged:', sidebar_qml)
        self.assertIn('onPlayingChanged:', sidebar_qml)
        self.assertIn('onReviewCountChanged:', sidebar_qml)
        self.assertIn('onActivityChanged:', sidebar_qml)
        # Navigation-response behavior from the previous round stays in place.
        self.assertIn('property string requestedRoute: ""', main)
        self.assertIn('function noteNavPressed(item)', sidebar_qml)
        self.assertIn('function releaseNavPress(item)', sidebar_qml)
        self.assertIn('function scheduleNavSync(animate)', sidebar_qml)
        # Qt 6.10.3 QQmlIncubator (Loader { asynchronous: true }) crashes at Qt6Qml.dll+0x41413
        # under rapid switching/scrolling (PM-056); PageLoader defers sync load via Qt.callLater.
        self.assertIn('asynchronous: false', main)
        self.assertIn('property bool _loadDeferred: false', main)
        self.assertIn('prefetchRoutes: window.hardwareEffects', main)

        window, bridge = self.open_workspace()
        bridge.navigate('results', skip_song_apply=True)
        self.page_ready(window, 'results')
        segment = self.wait_until(lambda: find_item(window, 'taskStateFilter'))
        self.wait_until(lambda: find_item(segment, 'segmentChoices') is not None)

        track = find_item(segment, 'segmentTrackLayer')
        choices = find_item(segment, 'segmentChoices')
        glass = find_item(segment, 'segmentLiquidGlassLoader')
        pointer = find_item(segment, 'segmentPointerArea')
        self.assertIsNotNone(track)
        self.assertIsNotNone(choices)
        self.assertIsNotNone(glass)
        self.assertIsNotNone(pointer)
        self.assertIs(track.parentItem(), segment)
        self.assertTrue(_descendant(track, choices), 'choices must stay inside trackLayer for lens refraction')
        self.assertTrue({'全部', '运行中', '已完成', '报错'} <= set(_texts(choices)),
                        f'label text missing from choices: {_texts(choices)}')
        self.assertEqual(float(track.property('z')), 0.0)
        self.assertEqual(float(glass.property('z')), 10.0)
        self.assertEqual(float(pointer.property('z')), 20.0)
        # Warmup settles to zero-idle capture at rest.
        self.wait_until(lambda: int(segment.property('glassWarmupFrames')) == 0,
                        message='segmented liquid glass warmup did not settle to zero-idle')

        self.assertIsNone(find_item(window, 'sidebarNavLiquidGlassBackdrop'))
        self.assertIsNone(find_item(window, 'sidebarNavLiquidGlassMotionCapsule'))
        sidebar_loader = find_item(window, 'sidebarNavLiquidGlassLoader')
        self.assertIsNotNone(sidebar_loader)
        self.assertEqual(float(sidebar_loader.property('z')), 5.0)

        # Stage tool selection from a non-preparation page must not flash activeWorkPage to processing.
        from PySide6.QtCore import Q_ARG, QMetaObject
        self.assertEqual(window.property('workPage'), 'results')
        QMetaObject.invokeMethod(window, 'go', Q_ARG('QVariant', 'components'))
        self.assertEqual(window.property('activeWorkPage'), 'results')
        self.page_ready(window, 'components')
        self.assertEqual(window.property('activeWorkPage'), 'results')

    # ------------------------------------------------------------- Issue B (nav)
    def test_optimistic_nav_coalesces_and_press_updates_sidebar_immediately(self):
        window, bridge = self.open_workspace()
        self.page_ready(window, 'processing')
        seen = []
        bridge.navigationChanged.connect(lambda: seen.append(bridge.route))

        def nav(name):
            control = self.wait_until(lambda: (c if (c := find_item(window, name)) is not None
                                                and c.isVisible() and c.width() > 20 else None),
                                      message=f'nav item {name} not visible')
            return control

        results = nav('nav_results')
        settings = nav('nav_settings')
        tuning = nav('nav_tuning')
        processing_loader = find_item(window, 'shellLoader_processing')
        self.assertTrue(processing_loader.property('visible'))

        # Three clicks in one input turn coalesce to the final route; the local
        # requested route and sidebar selection react before the backend does.
        tuning.clicked.emit()
        results.clicked.emit()
        settings.clicked.emit()
        self.assertEqual(window.property('requestedRoute'), 'updates')
        self.assertEqual(bridge.route, 'processing')
        self.assertTrue(processing_loader.property('visible'),
                        'old page must remain visible while the target is still loading')
        # Make sure no intermediate navigation is committed on the next event turn.
        self.page_ready(window, 'updates')
        self.assertEqual(seen, ['updates'])
        self.assertEqual(bridge.route, 'updates')
        self.assertTrue(settings.property('selected'))
        self.assertFalse(processing_loader.property('visible'))

        # Pressing an unselected item gives immediate pill/press feedback without
        # committing the route; releasing inside it then commits normally.
        results = nav('nav_results')
        point = results.mapToScene(QPointF(results.width() / 2.0, results.height() / 2.0)).toPoint()
        sidebar = find_item(window, 'shellSidebar')
        self.assertIsNotNone(sidebar)
        QTest.mousePress(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
        QTest.qWait(30)
        active = sidebar.property('activeNavItem')
        self.assertIsNotNone(active)
        self.assertEqual(active.objectName(), 'nav_results')
        self.assertEqual(window.property('requestedRoute'), 'updates')
        QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
        self.page_ready(window, 'results')
        self.assertEqual(bridge.route, 'results')
        self.assertEqual(window.property('requestedRoute'), 'results')

    def _visible_page_loaders(self, window):
        routes = ('processing', 'tuning', 'chorus', 'audio_mixdown', 'video_mixdown',
                  'results', 'updates', 'components', 'project_convert')
        visible = []
        for route in routes:
            loader = find_item(window, 'shellLoader_' + route)
            if loader is not None and loader.property('visible'):
                visible.append((route, float(loader.property('opacity')), float(loader.property('y'))))
        return visible

    def test_single_page_visible_during_tool_switches_and_rapid_clicks(self):
        window, bridge = self.open_workspace()
        self.page_ready(window, 'processing')
        pages = find_item(window, 'shellPages')
        self.assertIsNotNone(pages)

        def nav(name):
            return self.wait_until(
                lambda: (c if (c := find_item(window, name)) is not None
                         and c.isVisible() and c.width() > 20 else None),
                message=f'nav item {name} not visible',
            )

        def check_single(stage):
            visible = self._visible_page_loaders(window)
            self.assertLessEqual(len(visible), 1, f'{stage}: multiple pages visible: {visible}')
            for _route, opacity, _y in visible:
                self.assertGreaterEqual(opacity, 0.999,
                                        f'{stage}: visible page is translucent ({opacity})')
            return visible

        # Visit all three tool/system entries first, so the rapid switch below is
        # the worst case of transitions between already-instantiated pages.
        for name, route in (('nav_convert', 'project_convert'),
                            ('nav_results', 'results'),
                            ('nav_settings', 'updates')):
            nav(name).clicked.emit()
            self.page_ready(window, route, timeout=8)
            self.wait_until(lambda route=route: pages.property('currentRoute') == route,
                            message=f'{route} reveal did not settle')
            self.assertEqual([row[0] for row in check_single(route)], [route])

        # Rapid tool switches: project_convert -> results -> updates, ~60ms apart.
        # Any time a page is visible it must be the only one and fully opaque.
        for name in ('nav_convert', 'nav_results', 'nav_settings'):
            nav(name).clicked.emit()
            for _ in range(12):
                check_single(f'after click {name}')
                QTest.qWait(5)

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            check_single('settling updates')
            if (pages.property('currentRoute') == 'updates' and bridge.route == 'updates'
                    and pages.property('retainedRoute') == '' and pages.property('revealingRoute') == ''):
                break
            QTest.qWait(5)
        self.assertEqual(pages.property('currentRoute'), 'updates')
        self.assertEqual(bridge.route, 'updates')
        QTest.qWait(30)
        final = check_single('final updates')
        self.assertEqual([row[0] for row in final], ['updates'], final)
        self.assertEqual(final[0][1], 1.0, final)
        self.assertEqual(final[0][2], 0.0, final)

    def test_splash_reveals_loaded_page_before_first_frame(self):
        with patch('vwa.ui.quick_app.report_splash', return_value=True) as report:
            engine, window, bridge, modes = create_workspace(self.app, splash=True)
        self._workspaces.append((engine, window, bridge))
        self.addCleanup(modes.close)
        self.assertEqual([call.args[0] for call in report.call_args_list], [58, 80])
        self.assertFalse(window.isVisible())
        pages = find_item(window, 'shellPages')
        frames = []

        def frame():
            frames.append((window.isVisible(), pages.property('targetReady')))

        window.frameSwapped.connect(frame, Qt.QueuedConnection)
        self.wait_until(lambda: frames)
        window.frameSwapped.disconnect(frame)
        self.assertEqual(frames[0], (True, True))
        self.assertTrue(window.property('showWindow'))
        self.assertFalse(window.property('waitForPage'))

    def test_hardware_prefetch_leaves_studio_pages_inactive(self):
        window, bridge = self.open_workspace()
        self.page_ready(window, 'processing')
        window.setProperty('hardwareEffects', True)
        for route in ('results', 'tuning', 'audio_mixdown', 'updates'):
            loader = find_item(window, 'shellLoader_' + route)
            item = self.wait_until(lambda: loader.property('item'))
            self.assertTrue(loader.property('prefetched'))
            self.assertFalse(loader.property('visible'))
            if route in ('tuning', 'audio_mixdown'):
                self.assertIs(item.property('pageActive'), False)
        self.assertEqual(bridge.route, 'processing')

    def test_idle_prefetch_preinstantiates_only_results_and_updates_hidden(self):
        window, bridge = self.open_workspace()
        window.setProperty('hardwareEffects', False)
        self.page_ready(window, 'processing')
        results = self.wait_until(
            lambda: (loader if (loader := find_item(window, 'shellLoader_results')) is not None
                     and loader.property('prefetched') and loader.property('item') is not None else None),
            timeout=8.0, message='results was not pre-instantiated during idle startup',
        )
        self.assertEqual(bridge.route, 'processing')
        self.assertFalse(results.property('asynchronous'))
        self.assertTrue(results.property('prefetched'))
        self.assertFalse(results.property('selected'))
        self.assertFalse(results.property('pageActive'))
        self.assertFalse(results.property('visible'))
        self.assertFalse(results.property('enabled'))
        self.assertTrue(self.wait_until(lambda: not bridge.loading and not bridge.workBusy))
        tuning = find_item(window, 'shellLoader_tuning')
        self.assertFalse(tuning.property('prefetched'))
        self.assertIsNone(tuning.property('item'))
        updates = self.wait_until(
            lambda: (loader if (loader := find_item(window, 'shellLoader_updates')) is not None
                     and loader.property('prefetched') and loader.property('item') is not None else None),
            timeout=8.0, message='updates was not pre-instantiated after results',
        )
        self.assertEqual(bridge.route, 'processing')
        self.assertFalse(updates.property('selected'))
        self.assertFalse(updates.property('visible'))

        # A prefetched page becomes interactive without a cold QML incubation.
        nav_results = self.wait_until(lambda: find_item(window, 'nav_results'))
        started = time.perf_counter()
        nav_results.clicked.emit()
        self.page_ready(window, 'results', timeout=4.0)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.assertLess(elapsed_ms, 1500.0, f'prefetched click took {elapsed_ms:.1f}ms')
        self.assertTrue(results.property('visible'))

    def test_second_click_before_deferred_reveal_retains_the_actual_visible_page(self):
        window, bridge = self.open_workspace()
        self.page_ready(window, 'processing')
        pages = find_item(window, 'shellPages')
        results = self.wait_until(
            lambda: (loader if (loader := find_item(window, 'shellLoader_results')) is not None
                     and loader.property('prefetched') and loader.property('item') is not None else None),
            timeout=8.0, message='results was not prefetched for the same-turn switch test',
        )
        nav_results = self.wait_until(lambda: find_item(window, 'nav_results'))
        nav_tuning = self.wait_until(lambda: find_item(window, 'nav_tuning'))

        # Both clicks happen in the same input turn: results is already visible
        # (prefetched) while its deferred reveal has not started; tuning is cold.
        # Retaining `currentRoute` here would wrongly flash the older processing
        # page over the visible results page.
        nav_results.clicked.emit()
        nav_tuning.clicked.emit()
        observed = []
        for _ in range(24):
            visible = self._visible_page_loaders(window)
            self.assertLessEqual(len(visible), 1, visible)
            observed.append([row[0] for row in visible])
            QTest.qWait(5)
        seen = [route for row in observed for route in row]
        self.assertNotIn('processing', seen, f'stale older page leaked back in: {observed}')
        self.assertIn('results', seen, f'actual visible prefetched page was not retained: {observed}')

        self.page_ready(window, 'tuning')
        self.wait_until(lambda: pages.property('currentRoute') == 'tuning')
        final = self._visible_page_loaders(window)
        self.assertEqual([row[0] for row in final], ['tuning'], final)
        self.assertTrue(results.property('item') is not None)
        self.assertFalse(results.property('visible'))

    # ---------------------------------------------------- Issue B (ResultsPage)
    def test_results_detail_and_all_dialogs_are_created_on_demand(self):
        window, bridge = self.open_workspace()
        bridge.navigate('results', skip_song_apply=True)
        self.page_ready(window, 'results')
        page = find_item(window, 'resultsPage')
        self.assertIsNotNone(page)
        self.assertIsNotNone(find_item(window, 'taskDetailPanel'))
        detail_loader = find_item(window, 'resultsTaskDetailLoader')
        self.assertIsNotNone(detail_loader)
        self.assertFalse(detail_loader.property('active'))
        self.assertIsNone(detail_loader.property('item'))
        for name in ('resultsPreparedStyleLoader', 'resultsLinkFileLoader', 'resultsRenameLoader',
                     'resultsDetailsLogLoader', 'resultsCleanupLoader', 'resultsRegisterFolderLoader'):
            loader = find_item(window, name)
            self.assertIsNotNone(loader, name)
            self.assertFalse(loader.property('active'), name)
            self.assertIsNone(loader.property('item'), name)

        # A selected task creates just the detail; still none of the six dialogs.
        self.wait_until(lambda: not bridge.taskLoading, message='initial task scan did not settle')
        job = str(Path.cwd() / 'work' / 'ui-experience-probe-job')
        row = {'jobId': job, 'title': 'Probe Song', 'searchText': 'Probe Song',
               'statusText': '完成', 'state': 'done', 'modified': time.time()}
        bridge.state.set_task_rows([row])
        bridge.taskListChanged.emit()
        bridge.state.focus_task(job)
        bridge.taskChanged.emit()
        self.wait_until(lambda: detail_loader.property('active') and detail_loader.property('item') is not None,
                        message='selected task did not instantiate detail panel')
        self.assertIsNotNone(find_item(window, 'resultsTaskDetailLoader'))
        for name in ('resultsRenameLoader', 'resultsDetailsLogLoader', 'resultsCleanupLoader',
                     'resultsPreparedStyleLoader', 'resultsLinkFileLoader'):
            self.assertIsNone(find_item(window, name).property('item'), name)

        # Invoke the QML action helper: the rename dialog is instantiated and prefilled.
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(page, 'openRename')
        rename_loader = find_item(window, 'resultsRenameLoader')
        self.wait_until(lambda: rename_loader.property('item') is not None,
                        message='rename dialog loader did not create its item')
        dialog = rename_loader.property('item')
        self.assertEqual(dialog.property('job'), job)
        self.wait_until(lambda: dialog.property('opened'), message='rename dialog did not open')
        QMetaObject.invokeMethod(dialog, 'close')
        QTest.qWait(30)

        # Opening rename must not eagerly create unrelated dialogs.
        self.assertIsNone(find_item(window, 'resultsCleanupLoader').property('item'))
        # Deselecting unloads the detail again while the empty-state panel stays.
        bridge.state.focus_task('')
        bridge.taskChanged.emit()
        self.wait_until(lambda: not detail_loader.property('active') and detail_loader.property('item') is None,
                        message='detail panel did not unload after deselection')
        self.assertIsNotNone(find_item(window, 'taskDetailPanel'))

    # ---------------------------------------------------- Issue B (history/perf)
    def test_history_groups_use_worker_and_measure_is_deferred(self):
        window, bridge = self.open_workspace()
        bridge.navigate('results', skip_song_apply=True)
        self.page_ready(window, 'results')
        history = bridge.history
        tmp = tempfile.TemporaryDirectory(prefix='vwa-ui-exp-history-', ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        job = Path(tmp.name) / 'ui-experience-history-job'
        job.mkdir(parents=True, exist_ok=True)
        update_project(job, {'title': 'History Probe'})
        row = {'jobId': str(job), 'title': 'History Probe', 'searchText': 'History Probe',
               'statusText': '完成', 'state': 'done', 'modified': time.time()}
        self.wait_until(lambda: not bridge.taskLoading, message='initial task scan did not settle')
        bridge.state.set_task_rows([row])
        bridge.taskListChanged.emit()

        main_thread = threading.get_ident()
        group_threads = []

        def fake_groups(target, check=None):
            group_threads.append(threading.get_ident())
            time.sleep(0.25)
            return [{'title': 'Probe files', 'files': [
                {'path': str(job / 'voice.wav'), 'name': 'voice.wav', 'actions': []}]}]

        with patch('vwa.ui.quick_history._group_rows', side_effect=fake_groups):
            started = time.perf_counter()
            bridge.state.focus_task(str(job))
            bridge.taskChanged.emit()
            call_ms = (time.perf_counter() - started) * 1000.0
            self.assertLess(call_ms, 100.0, f'_open_groups blocked the click frame: {call_ms:.1f}ms')
            self.wait_until(lambda: bool(history.groups), message='background groups never committed')
            self.assertTrue(group_threads and group_threads[0] != main_thread)
            self.assertEqual(history.groups[0]['title'], 'Probe files')

        # Incremental row update with a stable key: no model reset, data refreshed.
        resets = []
        model = history.model
        model.modelReset.connect(lambda: resets.append(1))
        updated = {**row, 'title': 'History Probe Renamed', 'searchText': 'History Probe Renamed'}
        bridge.state.set_task_rows([updated])
        bridge.taskListChanged.emit()
        self.wait_until(lambda: model.rowAt(0) and model.rowAt(0).get('title') == 'History Probe Renamed')
        self.assertEqual(resets, [])

        # Size measurement is deferred off the navigation frame and off the UI thread.
        self.wait_until(lambda: not history._measure_lane.kind and not history._measure_timer.isActive(),
                        timeout=6.0, message='prior size scan did not settle')
        calls = []
        original_sizes = history_module_sizes()
        def spy_sizes(jobs, stop, **kwargs):
            calls.append((threading.get_ident(), time.perf_counter()))
            return original_sizes(jobs, stop, **kwargs)

        with patch('vwa.ui.quick_history._sizes', spy_sizes):
            history._measure(force=True)
            self.assertEqual(calls, [], 'size scan started synchronously in the navigation frame')
            QTest.qWait(min(120, max(20, MEASURE_DELAY_MS // 2)))
            self.assertEqual(calls, [], f'size scan started before the {MEASURE_DELAY_MS}ms delay')
            self.wait_until(lambda: bool(calls), timeout=5.0, message='deferred size scan never started')
            self.assertNotEqual(calls[0][0], main_thread, 'size scan ran on the UI thread')

    # ---------------------------------------------------- Issue C bridge side
    def test_bridge_taskbar_operations_filter_quiet_lanes_and_navigation_is_generation_guarded(self):
        window, bridge = self.open_workspace()
        self.page_ready(window, 'processing')
        release = threading.Event()
        self.addCleanup(release.set)

        def wait_work(stop, _send):
            release.wait(5.0)
            return []

        self.assertTrue(bridge._read.start('scan', wait_work, lambda *_args: None))
        self.wait_until(lambda: 'scan' in {row['kind'] for row in bridge.activeOperations})
        active = bridge.activeOperations
        taskbar = bridge.taskbarOperations
        self.assertTrue(any(row['kind'] == 'scan' for row in active))
        self.assertFalse(any(row['kind'] == 'scan' for row in taskbar))
        self.assertTrue(any(row['kind'] == 'scan' and row.get('userFacing') is False for row in active))

        progress = TaskbarProgress(enabled=False)
        self.addCleanup(progress.close)
        seen = []
        original_sync = progress.sync_operations

        def recording_sync(operations, **kwargs):
            seen.append([dict(row) for row in operations])
            return original_sync(operations, **kwargs)

        with patch.object(progress, 'sync_operations', side_effect=recording_sync):
            progress.bind(bridge)
            release.set()
            self.wait_until(lambda: not bridge._read.kind)
            self.assertTrue(seen, 'taskbar bind never observed controller activity')
            self.assertTrue(all(not any(row.get('kind') == 'scan' for row in rows) for rows in seen),
                            f'quiet scan leaked to taskbar: {seen}')

        # Navigation callback is non-blocking and stale generation hydration is rejected.
        started = time.perf_counter()
        bridge.navigate('results', skip_song_apply=True)
        callback_ms = (time.perf_counter() - started) * 1000.0
        self.assertLess(callback_ms, 100.0, f'navigate callback blocked UI: {callback_ms:.1f}ms')
        self.assertEqual(bridge.route, 'results')
        self.page_ready(window, 'results')
        old_generation = bridge.navigationGeneration
        new_generation = bridge.begin_navigation('updates', skip_song_apply=True)
        self.assertGreater(new_generation, old_generation)
        self.assertEqual(bridge.route, 'updates')
        self.assertFalse(bridge.hydrate_route('results', old_generation))
        self.page_ready(window, 'updates')

    # ------------------------------------------- async component inspection replay
    def test_component_inspection_intent_survives_async_page_mount(self):
        from vwa.app import component_operations

        window, bridge = self.open_workspace()
        self.page_ready(window, 'processing')
        with patch.object(component_operations.expression_component, 'status',
                          return_value={'ready': False}):
            row = component_operations._expression_row()
            bridge.state.set_catalog(bridge.state.runtime, [row])
            bridge._update_rows()
            bridge.selectComponent('expression')
            bridge.navigate('components', skip_song_apply=True)
            self.page_ready(window, 'components')
            page = find_item(window, 'componentsPage')
            self.assertIsNotNone(page)
            self.assertEqual(page.property('viewMode'), 'atomic',
                             'inspection intent was lost before async ComponentsPage mounted')
            install = find_item(window, 'componentInstall')
            self.assertIsNotNone(install)
            self.wait_until(lambda: install.isVisible(), message='componentInstall never became visible')

    def test_sidebar_press_release_and_segmented_warmup_at_150_scale(self):
        window, bridge = self.open_workspace(viewport=(1440, 900), scale=150)
        self.page_ready(window, 'processing')
        sidebar = find_item(window, 'shellSidebar')
        self.assertIsNotNone(sidebar)

        def nav(name):
            return self.wait_until(
                lambda: (c if (c := find_item(window, name)) is not None and c.isVisible() and c.width() > 20 else None),
                message=f'nav item {name} not visible at 150% scale',
            )

        # Press + release on an unselected sidebar item at 150% scale must not hang
        # and must settle cleanly to the target route and zero-idle capture.
        results = nav('nav_results')
        pt = results.mapToScene(QPointF(results.width() / 2.0, results.height() / 2.0)).toPoint()
        QTest.mousePress(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt)
        QTest.qWait(40)
        self.assertEqual(sidebar.property('activeNavItem').objectName(), 'nav_results')
        QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt)
        self.page_ready(window, 'results')
        self.wait_until(
            lambda: (not sidebar.property('navMotionActive')
                     and int(sidebar.property('navGlassWarmupFrames')) == 0),
            timeout=5.0,
            message='sidebar spring/warmup did not settle after 150% press/release',
        )

        # Press + release on the already-selected sidebar item must also settle cleanly.
        results_again = nav('nav_results')
        pt2 = results_again.mapToScene(QPointF(results_again.width() / 2.0, results_again.height() / 2.0)).toPoint()
        QTest.mousePress(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt2)
        QTest.qWait(40)
        QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt2)
        self.wait_until(
            lambda: (not sidebar.property('navMotionActive')
                     and int(sidebar.property('navGlassWarmupFrames')) == 0),
            timeout=5.0,
            message='sidebar spring/warmup did not settle after 150% re-press',
        )

        # Navigate to settings (updates) and verify UiSegmentedControl settles warmup at 150%.
        settings = nav('nav_settings')
        pt3 = settings.mapToScene(QPointF(settings.width() / 2.0, settings.height() / 2.0)).toPoint()
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt3)
        self.page_ready(window, 'updates')
        seg = self.wait_until(lambda: find_item(window, 'settingsTabs'))
        track = find_item(seg, 'segmentTrackLayer')
        choices = find_item(seg, 'segmentChoices')
        self.assertTrue(_descendant(track, choices))
        self.wait_until(lambda: int(seg.property('glassWarmupFrames')) == 0,
                        message='settingsTabs liquid glass warmup did not settle at 150% scale')

    def test_rapid_page_switches_serialize_loading_and_keep_segmented_glass_mounted(self):
        window, bridge = self.open_workspace(viewport=(1360, 860))
        self.page_ready(window, 'processing')

        # Load results first so we have a UiSegmentedControl to track.
        bridge.navigate('results', skip_song_apply=True)
        self.page_ready(window, 'results')
        seg = self.wait_until(lambda: find_item(window, 'taskStateFilter'))
        glass_loader = self.wait_until(lambda: find_item(seg, 'segmentLiquidGlassLoader'))
        mounted_when_visible = bool(seg.property('liquidGlassMounted'))
        initial_overlay = glass_loader.property('item') if mounted_when_visible else None

        # Rapid burst of page switches without waiting between clicks.
        burst = ['tuning', 'chorus', 'audio_mixdown', 'updates', 'components', 'results']
        for route in burst:
            bridge.navigate(route, skip_song_apply=True)
            QTest.qWait(15)

        self.page_ready(window, 'results', timeout=10.0)
        # Switching away and back must NOT toggle liquidGlassMounted or destroy/recreate its overlay.
        self.assertEqual(bool(glass_loader.property('active')), mounted_when_visible)
        if mounted_when_visible:
            self.assertIsNotNone(initial_overlay)
            self.assertIs(glass_loader.property('item'), initial_overlay)

        # When navigated away, glass keeps the same mounted state while staying hidden & non-live.
        bridge.navigate('updates', skip_song_apply=True)
        self.page_ready(window, 'updates', timeout=10.0)
        self.assertEqual(bool(glass_loader.property('active')), mounted_when_visible)
        self.assertFalse(bool(glass_loader.property('visible')))
        self.assertFalse(bool(seg.property('glassLive')))

    def test_preparation_selected_formats_summary_tracks_single_and_multi_select(self):
        window, bridge = self.open_workspace(viewport=(1360, 860))
        self.page_ready(window, 'processing')
        bridge.resetPreparationOptions()
        QTest.qWait(40)
        summary = self.wait_until(lambda: find_item(window, 'preparationSelectedFormatsSummary'))
        self.assertEqual(bridge.state.draft.view['project_formats'], ['svp'])
        self.assertIn('SVP', str(summary.property('text')))
        self.assertIn('1', str(summary.property('text')))

        bridge.setPreparationExportFormat('project_formats', 'tlpx', True)
        QTest.qWait(40)
        text_two = str(summary.property('text'))
        self.assertIn('2', text_two)
        self.assertIn('SVP', text_two)
        self.assertIn('TLPX', text_two)

        bridge.setPreparationExportFormat('project_formats', 'svp', False)
        QTest.qWait(40)
        text_tlpx = str(summary.property('text'))
        self.assertIn('1', text_tlpx)
        self.assertIn('TLPX', text_tlpx)
        self.assertNotIn('SVP', text_tlpx)

        bridge.setPreparationExportFormat('project_formats', 'tlpx', False)
        QTest.qWait(40)
        self.assertEqual(str(summary.property('text')), '未选择工程格式')

    def test_shell_topbar_pipeline_pill_tracks_active_peek_without_rebound(self):
        window, bridge = self.open_workspace(viewport=(1360, 860))
        self.page_ready(window, 'processing')

        capsule = self.wait_until(lambda: find_item(window, 'shellPipelineCapsule'))
        pill = self.wait_until(lambda: find_item(window, 'shellPipelineActivePill'))
        row = self.wait_until(lambda: find_item(window, 'shellPipeline'))
        prep_node = self.wait_until(lambda: find_item(capsule, 'pipeline_preparation'))
        tuning_node = self.wait_until(lambda: find_item(capsule, 'pipeline_tuning'))
        mix_node = self.wait_until(lambda: find_item(capsule, 'pipeline_mixdown'))

        def expected_x(node):
            return float(row.property('x')) + float(node.parentItem().property('x')) + float(node.property('x'))

        self.wait_until(lambda: bool(capsule.property('activePillReady'))
                        and abs(float(capsule.property('activePillX')) - expected_x(prep_node)) < 1.5)

        # Clicking a stage to the right of currentStage must move activePillX there instead of staying stuck on prep_node.
        mix_node.clicked.emit()
        self.wait_until(lambda: abs(float(capsule.property('activePillX')) - expected_x(mix_node)) < 1.5,
                        message='activePillX stayed stuck on currentStage when peeking a right-hand stage')
        self.assertTrue(bool(pill.property('visible')))

        # Switching peek to another stage must track the newly active stage directly.
        tuning_node.clicked.emit()
        self.wait_until(lambda: abs(float(capsule.property('activePillX')) - expected_x(tuning_node)) < 1.5,
                        message='activePillX did not track tuning peek')

        # Entering that workspace from StagePeekPopover must keep activePillX on tuning without rebounding to preparation.
        go_btn = self.wait_until(lambda: find_item(window, 'stagePeekGoWorkspace'))
        go_btn.clicked.emit()
        QTest.qWait(30)
        self.assertAlmostEqual(float(capsule.property('activePillX')), expected_x(tuning_node), delta=1.5)
        self.page_ready(window, 'tuning', timeout=10.0)
        self.wait_until(lambda: abs(float(capsule.property('activePillX')) - expected_x(tuning_node)) < 1.5)


def history_module_sizes():
    from vwa.ui import quick_history
    return quick_history._ORIGINAL_SIZES


if __name__ == '__main__':
    unittest.main()
