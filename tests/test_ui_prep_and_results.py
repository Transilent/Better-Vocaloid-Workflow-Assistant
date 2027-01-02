"""End-to-end UX & real-material regression suite for 4.0.0-beta.1 user-reported bugs.

Covers all 7 user-reported issues with real Qt mouse gestures and real audio/project fixtures:
1. Continuous mouse drag on UiSlider across Mixdown tracks (volume & pan), Style Workshop
   source weights, and binding preservation after drag (switching tracks / external updates).
2. Mixdown EQ real-time before/after spectrum wiring in MixdownPage -> MixdownEq and live
   DSP FFT pre/post EQ telemetry on real audio (including solo backing track).
3. Delivery page cleanup (no tags / AI-declaration clutter) and quick folder/pack shortcuts
   working both with and without a preparation job.
4. Style Workshop non-looping batch reference dialog + full-song (>128 notes) automatic
   phrase window selection + batch import (`addBoardReferences`).
5. Style Workshop live baseline vs adjusted demonstration curves (`baseline` + `features` + `hasSources`).
6. Preparation workflow format expansion (including mid/vpr/acep/ufdata/svp/ustx)
   and safe Core-mode default separator fallback + real-material end-to-end dry-vocal job creation.
7. Relaxed source-file line ceiling in architecture guards (keeps structural guards intact).
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
for candidate in (APP / 'src', APP):
    text = str(candidate)
    if text not in sys.path:
        sys.path.insert(0, text)

os.environ.setdefault('VWA_TESTING', '1')
os.environ.setdefault('BVWA_TESTING', '1')
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from vwa.app import vwa_io
from vwa.formats.project_io import PROJECT_FORMATS
from vwa.preparation import preparation_commands as prep_cmd


from tests.qt_harness import has_qt6 as _has_qt6


def _find_golden_wav() -> Path | None:
    for path in (
        Path(r'C:\vwa\work\fixtures\golden\hhz-golden.wav'),
        APP / 'work/fixtures/golden/hhz-golden.wav',
    ):
        if path.is_file():
            return path
    return None


def _find_ffmpeg() -> Path | None:
    for path in (
        APP / 'dependencies/ffmpeg/ffmpeg.exe',
        Path(r'C:\vwa\workspace\preview\vwa\dependencies\ffmpeg\ffmpeg.exe'),
    ):
        if path.is_file():
            return path
    return None


class Beta1PureBackendTests(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix='vwa-beta1-')).resolve()

    def tearDown(self):
        vwa_io.safe_rmtree(self._tmp)

    def test_preparation_accepts_all_project_formats(self):
        draft = prep_cmd.PreparationDraft()
        for fmt in PROJECT_FORMATS:
            draft = draft.with_export_format('project_formats', fmt, True)
            self.assertIn(fmt, draft.view['project_formats'])
        self.assertEqual(set(draft.view['project_formats']), set(PROJECT_FORMATS))
        self.assertIn('mid', draft.view['project_formats'])
        self.assertIn('vpr', draft.view['project_formats'])
        self.assertIn('ufdata', draft.view['project_formats'])
        prefs = draft.preferences()
        self.assertEqual(set(prefs['project_formats']), set(PROJECT_FORMATS))

    def test_preparation_core_mode_falls_back_from_uninstalled_roformer(self):
        with patch('vwa.app.optional_components.status', return_value={'ready': False}):
            self.assertEqual(prep_cmd.default_separator_model(), 'dual')
            fake_state = {
                'quick_preparation': {
                    'version': 1,
                    'options': {'project_formats': ['svp', 'mid'], 'target': 'midi'},
                    'input_mode': 'local',
                    'separator_model': 'roformer',
                    'output_directory': str(self._tmp / 'nonexistent_parent' / 'tasks'),
                    'advanced_expanded': False,
                }
            }
            with patch.object(prep_cmd, 'workspace_state', return_value=fake_state):
                restored = prep_cmd.restore_draft_settings(prep_cmd.PreparationDraft())
            self.assertEqual(restored.separator_model, 'dual')
            self.assertEqual(restored.view['project_formats'], ['svp', 'mid'])

    def test_delivery_build_pack_works_without_preparation_job(self):
        from threading import Event
        from vwa.delivery import publication

        cover = self._tmp / 'cover.png'
        # Minimal valid 2x2 PNG
        import struct, zlib
        def chunk(tag, data):
            return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)
        raw = (b'\x00' + bytes((40, 80, 160)) * 2) * 2
        ihdr = struct.pack('>IIBBBBB', 2, 2, 8, 2, 0, 0, 0)
        cover.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))

        draft = {
            'platform': 'general',
            'title': '测试翻唱成品',
            'description': '原唱：测试\n翻唱：测试',
            'tags': [],
            'ai_declaration': False,
            'last_mp4_path': '',
            'cover_path': str(cover),
        }
        bundle = publication.build_pack('', draft, Event())
        self.assertTrue(bundle.is_dir())
        self.assertTrue((bundle / '发布文案.txt').is_file())
        self.assertTrue((bundle / 'cover.png').is_file())
        self.assertIn('测试翻唱成品', (bundle / '发布文案.txt').read_text(encoding='utf-8-sig'))

    @unittest.skipUnless(
        _find_golden_wav() is not None and _find_ffmpeg() is not None,
        'Requires golden WAV fixture and ffmpeg binary',
    )
    def test_mixdown_bus_emits_live_before_after_eq_spectrum_on_real_audio(self):
        golden = _find_golden_wav()
        ffmpeg = _find_ffmpeg()
        assert golden is not None and ffmpeg is not None
        from vwa.mixdown.mixdown_bus import VocalBus
        from vwa.mixdown.mixdown_workspace_state import MixdownWorkspaceState, spectrum_from_telemetry

        import shutil
        vocal_copy = self._tmp / 'vocal.wav'
        backing_copy = self._tmp / 'backing.wav'
        shutil.copy2(golden, vocal_copy)
        shutil.copy2(golden, backing_copy)

        state = MixdownWorkspaceState()
        state.set_source('vocal-1', vocal_copy)
        state.set_source('instrumental', backing_copy)
        state.set_track_band('vocal-1', 2, {'freq_hz': 2500.0, 'gain_db': 8.0, 'q': 1.2, 'enabled': True})
        req = state.request(self._tmp / 'unused.wav')
        cache_dir = self._tmp / 'bus-cache'
        cache_dir.mkdir(parents=True, exist_ok=True)
        bus = VocalBus(req, cache_dir, ffmpeg=ffmpeg, measure_reverb=False)
        try:
            for _ in range(16):
                bus.render(1024)
            telemetry = bus._telemetry_records[-1]
            spec = spectrum_from_telemetry(telemetry)
            self.assertTrue(len(spec['freqs']) > 16, spec)
            self.assertEqual(len(spec['before']), len(spec['freqs']))
            self.assertEqual(len(spec['after']), len(spec['freqs']))
            diffs = [abs(a - b) for a, b in zip(spec['after'], spec['before'])]
            self.assertGreater(max(diffs), 0.5, 'Expected audible EQ boost difference between before and after spectra')
        finally:
            bus.close()

    def test_style_board_auto_span_handles_full_song_over_128_notes(self):
        from vwa.formats.ustx_tuning import encode
        from vwa.tuning import tuning_workflow
        from vwa.ui.quick_style_board import QuickStyleBoard

        notes = [
            {'position': i * 240, 'duration': 200, 'tone': 60 + (i % 7), 'lyric': '啦'}
            for i in range(220)
        ]
        doc = {
            'name': 'LongSong', 'ustx_version': '0.10', 'resolution': 480,
            'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
            'tempos': [{'position': 0, 'bpm': 120}],
            'tracks': [{'track_name': 'Lead'}],
            'voice_parts': [{'track_no': 0, 'position': 0, 'duration': 220 * 240, 'notes': notes}],
            'wave_parts': [],
        }
        path = self._tmp / 'long_song.ustx'
        path.write_bytes(encode(doc, b''))
        snap = tuning_workflow.read_source(path)
        span = QuickStyleBoard._auto_reference_span(snap)
        self.assertIsNotNone(span)
        start, end = span
        self.assertLess(end - start, 120.0)
        self.assertGreater(end - start, 10.0)


HAS_PYSIDE6 = _has_qt6()


@unittest.skipUnless(HAS_PYSIDE6, 'PySide6 unavailable')
class Beta1QuickUiInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtGui import QGuiApplication
        cls._app = QGuiApplication.instance() or QGuiApplication([])

    @classmethod
    def tearDownClass(cls):
        cls._app.processEvents()

    def _close_workspace(self, engine, window, owner, modes):
        import gc
        from PySide6.QtTest import QTest
        if window is not None:
            window.close()
        if modes is not None:
            modes.close()
        if owner is not None:
            owner.close()
        QTest.qWait(60)
        self._app.processEvents()
        del window, engine, owner, modes
        gc.collect()

    def _wait_page(self, window, route, timeout=8):
        """Wait for the asynchronous PageLoader target to be mounted and settled."""
        from PySide6.QtCore import QObject
        loader = window.findChild(QObject, 'shellLoader_' + route)
        pages = window.findChild(QObject, 'shellPages')
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            self._app.processEvents()
            if (loader is not None and loader.property('item') is not None
                    and loader.property('visible')
                    and (pages is None or pages.property('currentRoute') == route)):
                return loader
            sleep(.01)
        self.fail(f'Page {route} did not become ready')

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix='vwa-beta1-ui-')).resolve()

    def tearDown(self):
        vwa_io.safe_rmtree(self._tmp)

    def test_repeated_lead_lrc_import_after_manual_edit(self):
        from unittest.mock import patch
        from PySide6.QtCore import QObject, QUrl
        from PySide6.QtTest import QTest
        from vwa.ui.quick_app import create_workspace

        engine, window, owner, modes = create_workspace(self._app, viewport=(1440, 900), scale=100)
        try:
            with patch.object(owner._preparation_writes, 'schedule'):
                owner.navigate('processing', skip_song_apply=True)
                self._wait_page(window, 'processing')
                page = window.findChild(QObject, 'preparationPage')
                owner.setPreparationField('target', 'midi')
                owner.setPreparationField('lyrics', '')
                owner.setPreparationField('backing_lyrics', 'Harmony')
                lead = page.findChild(QObject, 'preparationLeadLyrics')
                backing = page.findChild(QObject, 'preparationBackingLyrics')
                preview = page.findChild(QObject, 'preparationLrcPreview')
                replace = page.findChild(QObject, 'replacePreparationLrc')

                def offer(line):
                    path = self._tmp / (line + '.lrc')
                    path.write_text('[00:01.00]' + line, encoding='utf-8')
                    self.assertTrue(page.offerLrc(QUrl.fromLocalFile(str(path))))
                    QTest.qWait(60)

                offer('First')
                self.assertEqual(lead.property('text'), 'First')
                lead.setProperty('text', '')
                lead.setProperty('text', 'Manual edit')
                offer('Second')
                self.assertEqual(owner.preparation['lyrics'], 'Manual edit')
                self.assertEqual(preview.property('text'), 'Second')
                owner.setPreparationField('language', 'ja')
                self.assertTrue(replace.property('visible'))
                replace.clicked.emit()
                QTest.qWait(60)
                self.assertEqual(owner.preparation['language'], 'ja')
                self.assertEqual(owner.preparation['lyrics'], 'Second')
                self.assertEqual(lead.property('text'), 'Second')
                self.assertFalse(preview.property('visible'))
                self.assertEqual(owner.preparation['backing_lyrics'], 'Harmony')
                self.assertEqual(backing.property('text'), 'Harmony')
                backing.setProperty('text', '')
                owner.setPreparationField('backing_lyrics', 'New harmony')
                self.assertEqual(backing.property('text'), 'New harmony')
                lead.setProperty('text', '')
                offer('Third')
                self.assertEqual(lead.property('text'), 'Third')
        finally:
            self._close_workspace(engine, window, owner, modes)

    def test_tuning_actions_share_dispatch_and_preserve_shortcut_focus_guards(self):
        import json
        from PySide6.QtCore import QObject, QPointF, QUrl, Qt
        from PySide6.QtTest import QTest
        from tests.factories import sample_svp_dict as _sample_svp_dict
        from vwa.ui.quick_app import create_workspace

        engine, window, owner, modes = create_workspace(self._app, viewport=(1440, 900), scale=100)
        try:
            owner.navigate('tuning', skip_song_apply=True)
            self._wait_page(window, 'tuning')
            owner.setTuningTab(0)
            source = self._tmp / 'actions.svp'
            source.write_text(json.dumps(_sample_svp_dict()), encoding='utf-8')
            tuning = owner.tuning
            tuning.chooseProject(QUrl.fromLocalFile(str(source)))
            deadline = monotonic() + 15
            while monotonic() < deadline and (tuning.project is None or tuning.worker.kind):
                QTest.qWait(30)
            self.assertIsNotNone(tuning.project, tuning.message)
            note = min(tuning.project.notes.values(), key=lambda row: row['start'])
            tuning.selectNote(note['id'])
            QTest.qWait(80)
            self._find(window, 'tuningDetails').clicked.emit()
            QTest.qWait(80)
            split = self._find(window, 'tuningSplitSingleNote')
            self.assertIsNotNone(split)
            self.assertTrue(split.isEnabled())
            point = split.mapToScene(QPointF(split.width() / 2, split.height() / 2)).toPoint()
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, point)
            QTest.qWait(40)
            self.assertEqual(len(tuning.project.notes), 5)
            roll = self._find(window, 'tuningTimelineCanvas')
            roll.forceActiveFocus()
            for key, modifiers, count in (
                (Qt.Key_Z, Qt.ControlModifier, 4),
                (Qt.Key_Y, Qt.ControlModifier, 5),
                (Qt.Key_Z, Qt.ControlModifier, 4),
                (Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier, 5),
            ):
                QTest.keyClick(window, key, modifiers)
                QTest.qWait(40)
                self.assertEqual(len(tuning.project.notes), count)
            # Rebinding updates Shortcut.sequences without activating Action's own shortcut.
            ux = owner.ux
            self.assertEqual(ux.recordShortcut('tuning_undo', int(Qt.Key_Z),
                                             int((Qt.ControlModifier | Qt.AltModifier).value)), '')
            QTest.qWait(40)
            QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
            self.assertEqual(len(tuning.project.notes), 5)
            QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier | Qt.AltModifier)
            QTest.qWait(40)
            self.assertEqual(len(tuning.project.notes), 4)
            QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
            QTest.qWait(40)
            self.assertEqual(len(tuning.project.notes), 5)
            QTest.keyClick(window, Qt.Key_F, Qt.ControlModifier)
            QTest.qWait(40)
            search = self._find(window, 'tuningLyricSearch')
            self.assertTrue(search.hasActiveFocus())
            QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier | Qt.AltModifier)
            QTest.keyClick(window, Qt.Key_Delete)
            QTest.keyClick(window, Qt.Key_Space)
            QTest.qWait(40)
            self.assertEqual(len(tuning.project.notes), 5)
            self.assertFalse(tuning.referencePlaying)
            # Context splitting keeps its clicked position even in a multi-selection.
            QTest.keyClick(window, Qt.Key_Escape)
            notes = sorted(tuning.project.notes.values(), key=lambda row: row['start'])
            target = notes[-2]
            tuning.selectNotes([row['id'] for row in notes[-2:]])
            roll.setProperty('contextNote', target)
            split_time = target['start'] + (target['end'] - target['start']) * .25
            roll.setProperty('contextTime', split_time)
            QTest.qWait(40)
            menu_item = window.findChild(QObject, 'tuningContextSplit')
            self.assertIsNotNone(menu_item)
            menu_script = engine.newQObject(menu_item)
            action = menu_script.property('action')
            self.assertTrue(action.strictlyEquals(engine.newQObject(split).property('action')))
            self.assertTrue(action.property('enabled').toBool())
            result = action.property('trigger').callWithInstance(action, [menu_script])
            self.assertFalse(result.isError(), result.toString())
            QTest.qWait(40)
            self.assertEqual(len(tuning.project.notes), 6)
            self.assertTrue(any(abs(row['end'] - split_time) < .001 for row in tuning.project.notes.values()))
        finally:
            owner.ux.resetShortcuts()
            self._close_workspace(engine, window, owner, modes)

    def _iter_items(self, root):
        stack = [root]
        while stack:
            node = stack.pop()
            yield node
            if hasattr(node, 'childItems'):
                stack.extend(node.childItems())

    def _find(self, window, name: str):
        from PySide6.QtQuick import QQuickItem
        direct = window.findChild(QQuickItem, name)
        if direct is not None:
            return direct
        stack = [window.contentItem()]
        while stack:
            node = stack.pop()
            if node is None or not hasattr(node, 'objectName'):
                continue
            if node.objectName() == name:
                return node
            if hasattr(node, 'childItems'):
                stack.extend(node.childItems())
        return None

    def _drag_slider(self, window, slider, steps: int = 8):
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtTest import QTest

        left_pad = float(slider.property('leftPadding') or 0)
        avail_w = float(slider.property('availableWidth') or slider.width())
        h = float(slider.height())
        start_local = QPointF(left_pad + avail_w * 0.15, h / 2.0)
        end_local = QPointF(left_pad + avail_w * 0.85, h / 2.0)
        start_pt = slider.mapToScene(start_local).toPoint()
        end_pt = slider.mapToScene(end_local).toPoint()

        QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start_pt)
        self._app.processEvents()
        seen = [round(float(slider.property('value')), 3)]
        for i in range(1, steps + 1):
            frac = i / steps
            pt = QPointF(
                start_pt.x() + (end_pt.x() - start_pt.x()) * frac,
                start_pt.y(),
            ).toPoint()
            QTest.mouseMove(window, pt)
            self._app.processEvents()
            seen.append(round(float(slider.property('value')), 3))
        QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, end_pt)
        self._app.processEvents()
        return seen

    def test_reference_segment_click_and_format_capabilities(self):
        from PySide6.QtCore import QPointF, QUrl, Qt
        from PySide6.QtTest import QTest
        from tests.factories import uf_score
        from tests.factories import ustx_project as project
        from tests.factories import write_ustx_source as write_source
        from vwa.ui.quick_app import create_workspace

        engine, window, owner, modes = create_workspace(self._app, viewport=(1440, 900), scale=100)
        try:
            owner.navigate('tuning')
            self._wait_page(window, 'tuning')
            owner.setTuningTab(0)

            def tick_until(predicate):
                deadline = monotonic() + 12
                while monotonic() < deadline:
                    self._app.processEvents()
                    if predicate():
                        return
                    sleep(.015)
                self.fail(f'Tuning did not settle: {owner.tuning.message}')

            def open_score(source):
                owner.tuning.chooseProject(QUrl.fromLocalFile(str(source)))
                tick_until(lambda: owner.tuning.project is not None and not owner.tuning.worker.kind
                           and Path(owner.tuning.view['source']) == source)

            def click_mode(index):
                tick_until(lambda: (item := self._find(window, 'tuningStudioModeSegment')) is not None
                           and item.isVisible() and item.width() > 100)
                segment = self._find(window, 'tuningStudioModeSegment')
                point = segment.mapToScene(QPointF(segment.width() * (index + .5) / 2, segment.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, point)
                QTest.qWait(80)

            ustx = write_source(self._tmp, project())
            before = ustx.read_bytes()
            open_score(ustx)
            self._find(window, 'tuningDetails').clicked.emit()
            initial_mode = owner.tuning.studioModeKey
            self.assertEqual(owner.tuning.studioPanelMode, 'style')
            self.assertIsNone(self._find(window, 'tuningReference'))
            self.assertTrue(self._find(window, 'tuningStyleCombo').isVisible())
            click_mode(0)
            self.assertEqual(owner.tuning.studioPanelMode, 'reference')
            self.assertEqual(owner.tuning.studioModeKey, initial_mode)
            self.assertFalse(self._find(window, 'tuningStyleCombo').isVisible())
            self.assertTrue(self._find(window, 'tuningChooseReference').isVisible())
            reference = self._tmp / 'voice.wav'
            import wave
            with wave.open(str(reference), 'wb') as out:
                out.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
                out.writeframes(b'\\x00\\x00' * 8000)
            url = QUrl.fromLocalFile(str(reference))
            self.assertTrue(owner.tuning.canDropStudioReference([url]))
            self.assertFalse(owner.tuning.canDropStudioReference([QUrl.fromLocalFile(str(ustx))]))
            with patch.object(owner.tuning, '_measure_reference'):
                owner.tuning.setStudioReference(url)
            self.assertEqual(self._find(window, 'tuningReferenceFilename').property('text'), 'voice.wav')
            for name in ('tuningReplaceReference', 'tuningClearReference', 'tuningPreparedStyle'):
                control = self._find(window, name)
                self.assertTrue(control.isVisible(), name)
                inspector = self._find(window, 'tuningInspectorPanel')
                self.assertGreaterEqual(control.mapToScene(QPointF()).x(), inspector.mapToScene(QPointF()).x())
            options = owner.tuning._studio_options()
            owner.tuning.project.validate_source(options, options['track_indices'])
            self.assertTrue(options['reference_dynamics'])
            self.assertTrue(options['reference_tension'])
            self.assertTrue(options['reference_breathiness'])
            self.assertTrue(options['reference_voicing'])
            details = self._find(window, 'tuningReferenceDetails')
            self.assertFalse(details.property('expanded'))
            details.setProperty('expanded', True)
            self.assertTrue(self._find(window, 'tuningPhonemeTiming').isVisible())
            self.assertFalse(self._find(window, 'tuningMouthOpening').isVisible())
            self.assertFalse(self._find(window, 'tuningAutoBreath').isVisible())
            self.assertFalse(self._find(window, 'tuningFalsetto').isVisible())
            self.assertEqual(ustx.read_bytes(), before)
            self._find(window, 'tuningToggleReferenceEffect').clicked.emit()
            self.assertEqual(owner.tuning.studioModeKey, initial_mode)
            self.assertEqual(owner.tuning.studioReference, str(reference))
            click_mode(1)
            self.assertTrue(self._find(window, 'tuningTechniqueCombo').isVisible())
            self.assertTrue(self._find(window, 'tuningOpenStyleLibrary').isVisible())
            click_mode(0)
            self._find(window, 'tuningClearReference').clicked.emit()
            self.assertFalse(owner.tuning.studioReference)

            import json
            ufdata = self._tmp / 'reference-unsupported.ufdata'
            ufdata.write_text(json.dumps(uf_score()), encoding='utf8')
            open_score(ufdata)
            click_mode(0)
            self.assertNotEqual(owner.tuning.studioModeKey, 'reference')
            self.assertNotEqual(owner.tuning.state, 'failed', 'Unsupported reference is a capability limit')
            reason = self._find(window, 'tuningReferenceUnavailable')
            self.assertIsNotNone(reason)
            self.assertTrue(reason.isVisible())
            self.assertIn('UFData', reason.property('text'))
            owner.tuning.setStudioReference(QUrl.fromLocalFile(str(reference)))
            self.assertFalse(owner.tuning.studioReference)
            self.assertNotEqual(owner.tuning.studioModeKey, 'reference')
        finally:
            self._close_workspace(engine, window, owner, modes)

    def test_stage_a2_prepared_reference_pages_offscreen(self):
        from copy import deepcopy
        import json
        from PySide6.QtCore import QPointF, Qt, QUrl, qInstallMessageHandler
        from PySide6.QtTest import QTest
        from tests.factories import ace_score
        from tests.factories import wrap_ace
        from tests.factories import make_svp_project as project
        from tests.factories import write_job
        from tests.factories import write_svp
        from vwa.app import component_operations
        from vwa.app.common import file_hash
        from vwa.tuning import tuning_workflow
        from vwa.ui.quick_app import create_workspace

        warnings = []
        handler = qInstallMessageHandler(lambda _level, _context, message:
                                         warnings.append(message) if '.qml:' in message else None)
        window = None
        try:
            engine, window, owner, modes = create_workspace(self._app, root=APP, viewport=(1440, 900), scale=100)
            def wait_for(predicate):
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    self._app.processEvents()
                    if result := predicate():
                        return result
                    sleep(.01)
                self.fail('The requested Quick state did not settle.')

            def item(name):
                return wait_for(lambda: (control if (control := self._find(window, name)) is not None
                                         and control.isVisible() else None))

            def click_segment(name, index):
                control = item(name)
                point = control.mapToScene(QPointF(control.width() * (index + .5) / 3, control.height() / 2))
                QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, point.toPoint())
                QTest.qWait(50)

            owner.resetPreparationOptions()
            owner.navigate('processing', skip_song_apply=True)
            self._wait_page(window, 'processing')
            tier = item('preparationExpressionTier')
            self.assertEqual(tier.property('currentIndex'), 1)
            advanced = item('preparationAdvancedOptions')
            self.assertFalse(advanced.property('expanded'))
            self.assertFalse(self._find(window, 'preparationStabilizePitch').isVisible())
            advanced.setProperty('expanded', True)
            intonation = item('preparationStabilizePitch')
            self.assertTrue(intonation.property('checked'))
            click_segment('preparationExpressionTier', 0)
            self.assertFalse(owner.state.draft.view['export_pitch'])
            self.assertFalse(intonation.isEnabled())
            click_segment('preparationExpressionTier', 2)
            slider = item('preparationReferenceStrength')
            self.assertAlmostEqual(slider.property('value'), .6)
            self.assertEqual(owner.state.draft.view['expression_tier'], 'full_reference')
            owner.setPreparationField('dynamics_strength', .8)
            self.assertAlmostEqual(slider.property('value'), .8)
            self.assertTrue(intonation.isEnabled())
            for name in ('preparationPhonemeTiming', 'preparationMouthOpening', 'preparationAutoBreath'):
                self.assertFalse(item(name).property('checked'))
            owner.setPreparationField('reference_phoneme_timing', True)
            self.assertTrue(item('preparationPhonemeTiming').property('checked'))
            advanced.setProperty('expanded', False)
            self.assertFalse(intonation.isVisible())
            # Sprint A dynamic multi-format parameter filtering & SV2 gating
            falsetto = self._find(window, 'preparationRefFalsetto')
            self.assertIsNotNone(falsetto)
            self.assertFalse(falsetto.isVisible())
            self.assertFalse(item('preparationMouthOpening').isEnabled())
            owner.setPreparationField('svp_version', 'sv2_native')
            QTest.qWait(30)
            self.assertTrue(item('preparationMouthOpening').isEnabled())
            owner.setPreparationField('project_formats', ['svp', 'acep'])
            QTest.qWait(30)
            self.assertTrue(falsetto.isVisible())
            self.assertIn('ACEP', str(falsetto.property('text')))
            owner.setPreparationField('project_formats', ['vpr'])
            QTest.qWait(30)
            self.assertFalse(self._find(window, 'preparationRefTension').isVisible())
            self.assertFalse(self._find(window, 'preparationMouthOpening').isVisible())
            self.assertTrue(self._find(window, 'preparationRefDynamics').isVisible())
            owner.setPreparationField('project_formats', ['mid'])
            QTest.qWait(30)
            self.assertFalse(self._find(window, 'preparationReferenceStrength').isVisible())
            owner.setPreparationField('project_formats', ['ustx', 'svp'])
            owner.setPreparationField('svp_version', 'sv1_compat')
            QTest.qWait(30)

            with patch.object(owner, 'refresh'), patch.object(component_operations.expression_component, 'status',
                                                             return_value={'ready': False}):
                row = component_operations._expression_row()
                owner.state.set_catalog(owner.state.runtime, [row])
                owner._update_rows()
                self.assertIn('expression', owner.componentTaskPlan['missingIds'])
                owner.navigate('components')
                owner.selectComponent('expression')
                self._wait_page(window, 'components')
                self.assertTrue(item('componentInstall').isEnabled())
                uninstall = self._find(window, 'componentUninstall')
                self.assertTrue(uninstall is None or not uninstall.isVisible())

            job = self._tmp / 'prepared'
            data = project()
            data['tracks'].pop()
            source = write_job(job, data)
            clean = project()
            clean['tracks'].pop()
            clean['tracks'][0]['mainGroup']['parameters'] = {}
            base = write_svp(job / 'exports/base/voices.svp', clean)
            voice = job / 'audio/lead.wav'
            import wave
            with wave.open(str(voice), 'wb') as stream:
                stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                stream.writeframes(bytes(32000))
            (job / 'exports/report.json').write_text(json.dumps({'reference_handoff': {
                'expression_tier': 'full_reference', 'dynamics_strength': .6,
                'feature_cache_dir': 'temp/reference-features', 'base_outputs': {'svp': 'exports/base/voices.svp'},
                'tracks': [{'track_index': 0, 'voice': 'lead', 'audio_path': 'audio/lead.wav',
                            'applied_controls': ['loudness', 'tension']}],
            }}), encoding='utf-8')
            (job / 'exports/receipts.json').write_text(json.dumps({
                'exports/voices.svp': {'sha256': file_hash(source), 'base_output': 'exports/base/voices.svp'},
                'exports/base/voices.svp': {'sha256': file_hash(base), 'kind': 'clean_base'},
            }), encoding='utf-8')
            owner.navigate('tuning', skip_song_apply=True)
            self._wait_page(window, 'tuning')
            owner.setTuningTab(0)
            with patch.object(owner.tuning, '_measure_reference'), patch.object(owner.tuning, '_schedule_studio_curves'):
                owner.tuning.load_song_project(str(source), job)
                wait_for(lambda: owner.tuning.studioReference == str(voice) and not owner.tuning.worker.kind)
                self.assertEqual(owner.tuning.studioModeKey, 'preserve')
                self.assertEqual(owner.tuning.studioPanelMode, 'reference')
                self.assertTrue(owner.tuning.studioPreparedReferenceRetained)
                self.assertTrue(owner.tuning.studioReferenceFromPreparation)
                self._find(window, 'tuningDetails').clicked.emit()
                self.assertEqual(item('tuningReferenceFilename').property('text'), 'lead.wav')
                details = item('tuningReferenceDetails')
                self.assertFalse(details.property('expanded'))
                self.assertFalse(self._find(window, 'tuningStabilizePitch').isVisible())
                details.setProperty('expanded', True)
                self.assertTrue(item('tuningStabilizePitch').property('checked'))
                for name in ('tuningPhonemeTiming', 'tuningMouthOpening', 'tuningAutoBreath'):
                    self.assertFalse(item(name).property('checked'))
                self.assertFalse(self._find(window, 'tuningFalsetto').isVisible())
                details.setProperty('expanded', False)
                original = tuning_workflow.read_source(source)
                self.assertIs(tuning_workflow.reference_snapshot(original, owner.tuning._studio_options(),
                                                                 owner.tuning._prepared_reference), original)
                item('tuningReferenceAmount_loudness').setProperty('value', .8)
                item('tuningReferenceAmount_loudness').moved.emit()
                options = owner.tuning._studio_options()
                self.assertEqual(options['expression_mode'], 'reference')
                self.assertEqual(options['dynamics_strength'], .8)
                self.assertEqual(options['reference_sources'], [{'track_index': 0, 'voice': 'lead', 'path': str(voice)}])
                self.assertTrue(all(options['reference_' + name] for name in
                                    ('dynamics', 'tension', 'breathiness', 'voicing')))
                owner.tuning.setStudioReferenceDetail('reference_mouth_opening', True)
                self.assertTrue(owner.tuning._studio_options()['reference_mouth_opening'])
                remap = tuning_workflow.reference_snapshot(original, options, owner.tuning._prepared_reference)
                for channel in ('loudness', 'tension'):
                    self.assertNotIn(channel, remap.data['tracks'][0]['mainGroup']['parameters'])
                self.assertEqual(tuning_workflow.read_source(source).sha256, original.sha256)
                owner.tuning.setStudioReferenceAmount('voicing', .35)
                self.assertEqual(owner.tuning.studioAmounts['voicing'], .35)
                output = deepcopy(remap.data)
                output['tracks'][0]['mainGroup']['parameters']['voicing'] = {'points': [0, -.1, 100, -.2]}
                blended = tuning_workflow.blend_studio_expression(remap.data, output, 'svp', {'voicing': .5})
                self.assertEqual(blended['tracks'][0]['mainGroup']['parameters']['voicing']['points'],
                                 [0, -.05, 100, -.1])
                item('tuningResetReferenceAmounts').clicked.emit()
                self.assertEqual(owner.tuning.studioAmounts['voicing'], 1.)
                owner.tuning.setStudioReference(QUrl())
                self.assertEqual(owner.tuning.studioReference, '')
                self.assertEqual(owner.tuning.studioModeKey, 'preserve')
                item('tuningUsePreparedVocal').clicked.emit()
                self.assertEqual(owner.tuning.studioReference, str(voice))
                try:
                    acep_bytes = wrap_ace(ace_score())
                except ModuleNotFoundError:
                    acep_bytes = None
                if acep_bytes is not None:
                    acep = self._tmp / 'advanced.acep'
                    acep.write_bytes(acep_bytes)
                    owner.tuning.chooseProject(QUrl.fromLocalFile(str(acep)))
                    wait_for(lambda: owner.tuning.view['source'] == str(acep) and not owner.tuning.worker.kind)
                    owner.tuning.setStudioPanelMode('reference')
                    details = item('tuningReferenceDetails')
                    details.setProperty('expanded', True)
                    self.assertTrue(item('tuningFalsetto').isVisible())
                    self.assertFalse(self._find(window, 'tuningPhonemeTiming').isVisible())
                    owner.tuning.setStudioReference(QUrl.fromLocalFile(str(voice)))
                    self.assertTrue(item('tuningFalsetto').property('checked'))
                    owner.tuning.setStudioReferenceDetail('reference_falsetto', False)
                    self.assertFalse(item('tuningFalsetto').property('checked'))
            self.assertEqual(warnings, [])
        finally:
            qInstallMessageHandler(handler)
            if window is not None:
                self._close_workspace(engine, window, owner, modes)

    # Keep the QTest drag + QQuickPopup multi-route test last so Qt 6 offscreen popup delivery
    # teardown never races a subsequent QQuickWindow in the same QGuiApplication process.
    def test_workspace_slider_drag_eq_spectrum_delivery_and_style_workshop(self):
        from PySide6.QtCore import QUrl
        from vwa.formats.ustx_tuning import encode
        from vwa.ui.quick_app import create_workspace

        engine, window, owner, modes = create_workspace(self._app, viewport=(1440, 900), scale=100)
        try:
            # 1. Mixdown: real continuous drag on track volume & pan sliders + binding preserved on track reset
            owner.navigate('audio_mixdown')
            self._wait_page(window, 'audio_mixdown')
            for _ in range(8):
                self._app.processEvents()
                sleep(0.02)
            gain_slider = self._find(window, 'mixdownGain_instrumental')
            pan_slider = self._find(window, 'mixdownPan_instrumental')
            self.assertIsNotNone(gain_slider)
            self.assertIsNotNone(pan_slider)

            gain_trace = self._drag_slider(window, gain_slider, steps=8)
            self.assertGreaterEqual(len(set(gain_trace)), 5, f'Gain slider did not drag continuously: {gain_trace}')
            self.assertGreater(gain_trace[-1], gain_trace[0], f'Gain did not increase across drag: {gain_trace}')

            pan_trace = self._drag_slider(window, pan_slider, steps=8)
            self.assertGreaterEqual(len(set(pan_trace)), 5, f'Pan slider did not drag continuously: {pan_trace}')
            self.assertGreater(pan_trace[-1], pan_trace[0], f'Pan did not increase across drag: {pan_trace}')

            # Verify external controller reset still updates the slider (binding not broken!)
            owner.mixdown.setTrack('instrumental', 'gain', -6.0)
            self._app.processEvents()
            self.assertAlmostEqual(float(gain_slider.property('value')), -6.0, places=1)

            # 2. Mixdown EQ: verify spectrum canvas is wired to controller.spectrum (not hardcoded empty {})
            eq_item = self._find(window, 'mixdownEq')
            self.assertIsNotNone(eq_item)
            owner.mixdown._preview_timer.stop()
            owner.mixdown._spectrum = {
                'freqs': [60.0, 250.0, 1000.0, 4000.0, 12000.0],
                'before': [-40.0, -32.0, -28.0, -34.0, -48.0],
                'after': [-46.0, -32.0, -25.0, -30.0, -45.0],
                'source': 'dsp_fft_pre_post_eq',
            }
            owner.mixdown.spectrumChanged.emit()
            self._app.processEvents()
            self.assertTrue(bool(eq_item.property('hasSpectrum')), 'MixdownEq did not receive live controller.spectrum')
            self.assertTrue(bool(eq_item.property('showPlotHeader')), 'MixdownEq header/legend should be visible')

            # 3. Delivery (PV Studio) & Publishing split (Wave P3.0): quick folder shortcuts present on each page
            owner.navigate('video_mixdown')
            self._wait_page(window, 'video_mixdown')
            for _ in range(6):
                self._app.processEvents()
                sleep(0.02)
            self.assertIsNotNone(self._find(window, 'deliveryTaskSwitch'))
            self.assertIsNotNone(self._find(window, 'deliveryOpenVideoFolder'))

            owner.navigate('publishing')
            self._wait_page(window, 'publishing')
            for _ in range(6):
                self._app.processEvents()
                sleep(0.02)
            self.assertIsNotNone(self._find(window, 'deliveryOpenAssetsFolder'))
            self.assertIsNotNone(self._find(window, 'deliveryOpenVideoFolder'))
            self.assertIsNotNone(self._find(window, 'deliveryBuildPack'))

            # 4 & 5. Style Workshop: batch import multiple full-song projects + baseline/features + continuous weight drag
            owner.navigate('tuning')
            self._wait_page(window, 'tuning')
            owner.setTuningTab(1)
            for _ in range(6):
                self._app.processEvents()
                sleep(0.02)
            self.assertIsNotNone(self._find(window, 'styleBatchImportButton'))

            def _make_ustx(name, pit_val, *, tuned=True):
                curves = []
                if tuned:
                    curves = [
                        {
                            'abbr': 'pitd',
                            'xs': [0, 30, 120, 400, 480, 510, 600, 880],
                            'ys': [pit_val, pit_val, 0, -15, pit_val, pit_val, 0, -10],
                        },
                        {'abbr': 'dyn', 'xs': [0, 200, 420, 480, 700, 900], 'ys': [-20, 15, 30, -15, 10, 25]},
                    ]
                doc = {
                    'name': name, 'ustx_version': '0.10', 'resolution': 480,
                    'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
                    'tempos': [{'position': 0, 'bpm': 120}],
                    'tracks': [{'track_name': 'Lead'}],
                    'voice_parts': [{
                        'track_no': 0, 'position': 0, 'duration': 2400,
                        'notes': [
                            {'position': i * 480, 'duration': 420, 'tone': 60 + i, 'lyric': ly}
                            for i, ly in enumerate(('春', '风', '微', '光'))
                        ],
                        'curves': curves,
                    }],
                    'wave_parts': [],
                }
                p = self._tmp / f'{name}.ustx'
                p.write_bytes(encode(doc, b''))
                return p

            p1 = _make_ustx('ref_a', -45, tuned=True)
            p2 = _make_ustx('ref_b', -25, tuned=True)
            p_empty = _make_ustx('ref_empty', 0, tuned=False)
            board = owner.tuning.styleBoard
            board.addBoardReferences([
                {'project': QUrl.fromLocalFile(str(p1)), 'audio': ''},
                {'project': QUrl.fromLocalFile(str(p2)), 'audio': ''},
            ])
            deadline = monotonic() + 15
            while monotonic() < deadline:
                self._app.processEvents()
                if len(board.board['sources']) == 2 and not board.worker.kind:
                    break
                sleep(0.02)
            self.assertEqual(len(board.board['sources']), 2, board.board)
            self.assertTrue(board.board['hasSources'])
            self.assertIn('baseline', board.board)
            self.assertIn('features', board.board)
            # Real learned 21-point pitch curve & 9-point loudness curve must reflect imported references!
            learned = board.board.get('learnedCurves') or {}
            self.assertEqual(len(learned.get('pitch') or []), 21, f'Expected 21-pt learned pitch curve: {learned}')
            self.assertEqual(len(learned.get('loudness') or []), 9, f'Expected 9-pt learned loudness curve: {learned}')
            self.assertGreater(max(abs(pt[1]) for pt in learned['pitch']), 5.0, f'Learned pitch curve stayed flat: {learned["pitch"]}')
            self.assertGreater(max(abs(pt[1]) for pt in learned['loudness']), 0.2, f'Learned loudness curve stayed flat: {learned["loudness"]}')
            self.assertTrue(all(src.get('hasSignal') for src in board.board['sources']), board.board['sources'])
            self.assertTrue(all(src.get('summary') for src in board.board['sources']), board.board['sources'])

            # Verify composite 2-note final-effect preview canvas exists and is visible
            comp_canvas = self._find(window, 'styleCompositePreview')
            self.assertIsNotNone(comp_canvas, 'Missing 2-note composite preview canvas in Style Workshop')
            self.assertGreaterEqual(float(comp_canvas.height()), 120.0)

            # Let Qt Quick layout polish the newly created Repeater delegates
            from PySide6.QtCore import QPointF, Qt
            from PySide6.QtTest import QTest
            QTest.qWait(50)
            self._app.processEvents()

            # Drag source weight slider continuously (delegate must NOT be destroyed mid-drag!)
            weight_slider = self._find(window, 'styleSourceWeight_0')
            self.assertIsNotNone(weight_slider)
            weight_trace = self._drag_slider(window, weight_slider, steps=6)
            self.assertGreaterEqual(len(set(weight_trace)), 4, f'Weight slider did not drag continuously: {weight_trace}')
            self.assertGreater(weight_trace[-1], weight_trace[0], f'Weight did not increase across drag: {weight_trace}')

            # Drag Style Workshop onset feature slider continuously and verify baseline stays distinct from features
            onset_slider = self._find(window, 'styleFeature_onset')
            self.assertIsNotNone(onset_slider)
            onset_trace = self._drag_slider(window, onset_slider, steps=6)
            self.assertGreaterEqual(len(set(onset_trace)), 4, f'Onset feature slider did not drag continuously: {onset_trace}')
            self.assertNotAlmostEqual(
                float(board.board['features']['onset']),
                float(board.board['baseline']['onset']),
                places=0,
            )

            # Importing a new reference must reset stale manual overrides and honestly flag an untuned project
            board.addBoardReferences([{'project': QUrl.fromLocalFile(str(p_empty)), 'audio': ''}])
            deadline = monotonic() + 10
            while monotonic() < deadline:
                self._app.processEvents()
                if len(board.board['sources']) == 3 and not board.worker.kind:
                    break
                sleep(0.02)
            self.assertEqual(len(board.board['sources']), 3)
            self.assertFalse(bool(board.board['sources'][2].get('hasSignal')), 'Untuned project should report hasSignal=False')
            self.assertAlmostEqual(
                float(board.board['features']['onset']),
                float(board.board['baseline']['onset']),
                places=1,
                msg='Importing a new reference should reset stale manual slider overrides to the new baseline',
            )

            # Standalone dry vocal audio (NO score project!) must work end-to-end in inline style UI & backend!
            import numpy as np
            import soundfile as sf
            sr = 24000
            seg_t = np.arange(int(0.8 * sr)) / sr
            # Synthesize 3 singing notes (C4 -> E4 -> G4) with onset scoop + 5.5Hz vibrato + amplitude envelope
            chunks = []
            for base_midi in (60.0, 64.0, 67.0):
                scoop = -0.6 * np.exp(-seg_t / 0.06)
                vib = 0.25 * np.clip((seg_t - 0.25) / 0.1, 0.0, 1.0) * np.sin(2 * np.pi * 5.5 * seg_t)
                freq = 440.0 * (2.0 ** ((base_midi + scoop + vib - 69.0) / 12.0))
                phase = 2 * np.pi * np.cumsum(freq) / sr
                env = np.clip(seg_t / 0.03, 0.0, 1.0) * np.clip((0.8 - seg_t) / 0.05, 0.0, 1.0)
                tone = (0.55 * np.sin(phase) + 0.22 * np.sin(2 * phase) + 0.1 * np.sin(3 * phase)) * env
                chunks.append(tone)
                chunks.append(np.zeros(int(0.12 * sr)))
            dry_wav = self._tmp / 'standalone_dry_vocal.wav'
            sf.write(str(dry_wav), np.concatenate(chunks).astype(np.float32), sr)

            # Verify TuningStyleReferences.qml pendingPairs keeps standalone audio (never silently drops to [])
            workshop = self._find(window, 'tuningStyleReferences')
            self.assertIsNotNone(workshop)
            workshop.clearPendingRefs()
            workshop.addPendingFiles([QUrl.fromLocalFile(str(dry_wav))])
            self._app.processEvents()
            pairs = workshop.property('pendingPairs')
            pairs = pairs.toVariant() if hasattr(pairs, 'toVariant') else list(pairs)
            self.assertEqual(len(pairs), 1, f'Standalone dry vocal was silently dropped by pendingPairs: {pairs}')
            self.assertEqual(pairs[0].get('mode'), 'audio', pairs)
            workshop.clearPendingRefs()

            # The preview must hand off only the selected clip to the system player.
            with patch('vwa.ui.quick_style_board.QDesktopServices') as desktop:
                desktop.openUrl.return_value = True
                board.auditionReferenceSpan(QUrl.fromLocalFile(str(dry_wav)), .25, 1.50)
                deadline = monotonic() + 10
                while board.worker.kind and monotonic() < deadline:
                    self._app.processEvents()
                    sleep(0.02)
                desktop.openUrl.assert_called_once()
                clip = desktop.openUrl.call_args.args[0].toLocalFile()
                self.assertAlmostEqual(sf.info(clip).duration, 1.25, places=4)

            board.addBoardReferences([{'project': '', 'audio': QUrl.fromLocalFile(str(dry_wav)),
                                       'audioRange': [.18, 2.64]}])
            deadline = monotonic() + 20
            while monotonic() < deadline:
                self._app.processEvents()
                if len(board.board['sources']) == 4 and not board.worker.kind:
                    break
                sleep(0.02)
            self.assertEqual(len(board.board['sources']), 4, f'Standalone dry vocal failed to import: {board.board}')
            self.assertTrue(bool(board.board['sources'][3].get('hasSignal')), board.board['sources'][3])
            self.assertTrue(board.board['sources'][3]['warning'])
            self.assertIn('素材取样', board.board['sources'][3]['summary'])
            before_reopen = board.board['learnedCurves']
            board.editBoardText('name', 'Round trip')
            board.saveBoardStyle(False)
            deadline = monotonic() + 10
            while board.worker.kind and monotonic() < deadline:
                self._app.processEvents()
                sleep(0.02)
            self.assertIsNotNone(board._board_document, board.board['notice'])
            document = board._board_document
            board.newBoardStyle()
            board.editBoardStyle(document['id'], document['version'])
            self.assertEqual(board.board['learnedCurves'], before_reopen)
            self.assertTrue(board.board['sources'][0]['warning'])

            # 6. Bug #1 regression: top-left song capsule opens on-screen & Ctrl+K opens Spotlight
            song_btn = self._find(window, 'shellSongButton')
            self.assertIsNotNone(song_btn)
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier,
                             song_btn.mapToScene(QPointF(song_btn.width() / 2, song_btn.height() / 2)).toPoint())
            QTest.qWait(80)
            self._app.processEvents()
            pop = window.findChild(object, 'shellSongPopover')
            self.assertIsNotNone(pop)
            self.assertTrue(bool(pop.property('visible')), 'Clicking top-left song capsule did not open songPopover')
            px, py = float(pop.property('x')), float(pop.property('y'))
            pw, ph = float(pop.property('width')), float(pop.property('height'))
            self.assertGreaterEqual(px, 8.0, f'songPopover opened off-screen left: x={px}')
            self.assertGreaterEqual(py, 8.0, f'songPopover opened off-screen top: y={py}')
            self.assertLessEqual(px + pw, float(window.width()), f'songPopover overflowed right: x={px}, w={pw}')
            self.assertLessEqual(py + ph, float(window.height()), f'songPopover overflowed bottom: y={py}, h={ph}')

            # Ctrl+K must close songPopover and open Spotlight centered on-screen
            QTest.keyClick(window, Qt.Key_K, Qt.ControlModifier)
            QTest.qWait(80)
            self._app.processEvents()
            spot = window.findChild(object, 'shellSpotlight')
            self.assertIsNotNone(spot)
            self.assertFalse(bool(pop.property('visible')), 'Ctrl+K did not close songPopover')
            self.assertTrue(bool(spot.property('visible')), 'Ctrl+K did not open Spotlight')
            self.assertGreaterEqual(float(spot.property('x')), 16.0)
            self.assertGreaterEqual(float(spot.property('y')), 24.0)
            spot.close()
            self._app.processEvents()

            # 7. Tuning always-editable + continuous parameter curves:
            # Reference imitation keeps pitch drawing and score editing available.
            owner.setTuningTab(0)
            owner.tuning.chooseProject(QUrl.fromLocalFile(str(p1)))
            deadline = monotonic() + 10
            while monotonic() < deadline:
                self._app.processEvents()
                if owner.tuning.project is not None and not owner.tuning.worker.kind:
                    break
                sleep(0.02)
            self.assertIsNotNone(owner.tuning.project)
            self._find(window, 'tuningDetails').clicked.emit()
            seg = self._find(window, 'tuningStudioModeSegment')
            self.assertIsNotNone(seg)
            labels = seg.property('labels')
            labels = labels.toVariant() if hasattr(labels, 'toVariant') else list(labels)
            self.assertEqual(labels, ['照原唱模仿', '套用风格'])
            owner.tuning.setStudioModeKey('reference')
            self._app.processEvents()
            self.assertEqual(owner.tuning.studioModeKey, 'reference')
            # Activating draw tool or editing a note must work directly WHILE staying in reference mode!
            owner.tuning.setPitchTool('draw')
            self._app.processEvents()
            self.assertEqual(owner.tuning.studioModeKey, 'reference')
            self.assertEqual(owner.tuning.view.get('pitchTool'), 'draw')
            first_note_id = owner.tuning.notes[0]['id']
            self.assertTrue(owner.tuning.editNoteLyric(first_note_id, '夏'), 'Editing lyric in reference mode must succeed')
            self.assertEqual(owner.tuning.studioModeKey, 'reference', 'Editing lyric must NOT forcibly exit reference mode')
            # Undo in reference mode must NOT trigger legacy PRESERVE_FOR_EDIT error!
            owner.tuning.undoRegions()
            self._app.processEvents()
            self.assertNotEqual(owner.tuning.state, 'failed', f'Undo in reference mode failed: {owner.tuning.message}')

            # Verify Tuning style box-select tool, full-song apply, same-track conflict overwrite, region editor & autosave!
            self.assertIsNotNone(self._find(window, 'tuningPhraseDirectory'))
            self.assertIsNotNone(self._find(window, 'applyPhraseStyle'))
            self.assertIsNotNone(self._find(window, 'tuningAutoSaveStatus'))
            self.assertFalse(bool(owner.tuning.view.get('supportsTension')), 'USTX should report supportsTension=False')
            owner.tuning.setStudioModeKey('style')
            owner.tuning.applyStudioStyle('sad')
            owner.tuning.setBrushValue('', 'technique', 'chinese_opera')
            self.assertEqual(owner.tuning.view['styleBrush']['technique'], 'chinese_opera')
            self.assertIsNotNone(self._find(window, 'tuningTechniqueCombo'))
            self.assertTrue(owner.tuning.applyStyleToSong(), f'applyStyleToSong failed: {owner.tuning.message}')
            self.assertEqual(len(owner.tuning.regions), 1)
            layered = owner.tuning._studio_options()['style_regions'][0]
            self.assertEqual((layered['preset'], layered['technique']), ('sad', 'chinese_opera'))
            self.assertFalse(owner.tuning.view['selectedRegion'])
            owner.tuning.setBrushValue('', 'technique', 'none')
            self.assertTrue(owner.tuning.applyStyleToSong())
            self.assertEqual(owner.tuning._studio_options()['style_regions'][0].get('technique', 'none'), 'none')
            # Switch to style box-select tool & drag a sub-range with a different style -> must overwrite & split cleanly!
            owner.tuning.setPitchTool('style')
            self._app.processEvents()
            self.assertTrue(bool(owner.tuning.view.get('styleTool')))
            self.assertFalse(bool(owner.tuning.view.get('noteTool')))
            owner.tuning.applyStudioStyle('bold')
            owner.tuning.setAutoApplySelection(True)
            owner.tuning.finishTimelineSelection(0.45, 1.35)
            self._app.processEvents()
            self.assertGreaterEqual(len(owner.tuning.regions), 2, f'Expected box-select to split/overwrite region: {owner.tuning.regions}')
            # Selected region inspector must reflect the active region and support live style/strength updates!
            reg_info = owner.tuning.view.get('selectedRegionInfo') or {}
            self.assertTrue(bool(reg_info.get('id')), f'Expected selectedRegionInfo after box-select: {owner.tuning.view}')
            self.assertTrue(owner.tuning.applyStyleToRegion(reg_info['id'], 'gentle'))
            owner.tuning.saveDraftRevision()
            self._app.processEvents()
            self.assertTrue(bool(owner.tuning.view.get('draftSavedAt')), 'saveDraftRevision should populate draftSavedAt')

            # Verify parameter lane draws continuous curves (never regresses to scatter dots anchorsOnly=true)
            lane_qml = (APP / 'src/quick_ui/TuningParameterLane.qml').read_text(encoding='utf-8')
            self.assertNotIn('!!row.anchors && lane.tool !== "nodes"', lane_qml)

            # 8. Bug #5 regression: shellActivityIsland must never render as an empty 24x36 ghost pill
            island = self._find(window, 'shellActivityIsland')
            self.assertIsNotNone(island)
            if bool(island.property('visible')):
                self.assertGreaterEqual(float(island.width()), 80.0, f'Ghost empty activity island detected: w={island.width()}, h={island.height()}')

            # 9. Safe save & flush entrypoint present and callable
            self.assertIsNotNone(self._find(window, 'shellSafeExitButton'))
            self.assertTrue(owner.saveAllAndFlush())

            # 10. Next-launch pending update banner renders cleanly when a verified pending plan is recovered
            owner.support.state.update_plan = self._tmp / 'fake-plan.json'
            # Must be strictly newer than the installed 4.1.0 release; the updater now
            # rejects stale same/older pending targets as superseded.
            owner.support.state.pending_version = '99.0.0'
            owner.support.state.restart_pending = True
            owner.support.state.recovered_pending = True
            owner.support.state.pending_banner_dismissed = False
            owner.support.startupChanged.emit()
            self._app.processEvents()
            banner = self._find(window, 'shellPendingUpdateBanner')
            self.assertIsNotNone(banner)
            self.assertTrue(bool(banner.property('visible')), 'Next-launch pending update banner should be visible')
            owner.support.dismissPendingBanner()
            self._app.processEvents()
            self.assertFalse(bool(banner.property('visible')), 'Dismissing pending update banner should hide it')
        finally:
            self._close_workspace(engine, window, owner, modes)


if __name__ == '__main__':
    unittest.main()
