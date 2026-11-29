"""Wave 8: real workspace handoffs, multi-language layout, repeated navigation and path safety."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[1]
for candidate in (APP / 'src', APP):
    text = str(candidate)
    if text in sys.path:
        sys.path.remove(text)
    sys.path.insert(0, text)

os.environ.setdefault('VWA_TESTING', '1')
os.environ.setdefault('BVWA_TESTING', '1')

from vwa.app import i18n
from vwa.app import vwa_io
from vwa.app import vwa_paths


WAVE_TEST_FILES = (
    'test_wave0_shell_journeys.py',
    'test_wave1_preparation_journeys.py',
    'test_wave2_tuning_journeys.py',
    'test_wave3_chorus_journeys.py',
    'test_wave4_mixdown_journeys.py',
    'test_wave5_delivery_journeys.py',
    'test_wave6_convert_journeys.py',
    'test_wave7_management_journeys.py',
    'test_wave8_marathon_journeys.py',
)

WORKSPACES = (
    ('processing', None), ('project_convert', None), ('tuning', 0), ('tuning', 1),
    ('chorus', None), ('audio_mixdown', None), ('video_mixdown', None),
    ('results', None), ('components', None), ('updates', None),
)


def _has_soundfile() -> bool:
    try:
        import soundfile  # noqa: F401
        return True
    except ImportError:
        return False


def _has_qt6() -> bool:
    for qt_root in (
        os.environ.get('VWA_TEST_QT6_ROOT', ''),
        str(APP / 'runtime/qt6'),
        'C:/vwa/workspace/preview/vwa/runtime/qt6',
    ):
        if qt_root and Path(qt_root).is_dir() and qt_root not in sys.path:
            sys.path.insert(0, qt_root)
    try:
        import PySide6  # noqa: F401
        return True
    except ImportError:
        return False


def _write_wav(path: Path, *, freq: float = 261.63, dur: float = 1.4, sr: int = 44100,
               amp: float = 0.22) -> Path:
    import numpy as np
    import soundfile as sf

    n = max(1, int(round(dur * sr)))
    t = np.arange(n, dtype=np.float64) / sr
    env = np.minimum(1.0, np.minimum(t / 0.03, (dur - t) / 0.03))
    env = np.clip(env, 0.0, 1.0)
    data = (amp * env * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    sf.write(str(path), data, sr, subtype='PCM_16')
    return path


def _write_minimal_svp(path: Path) -> Path:
    svp = {
        'version': 133,
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': 120.0}],
        },
        'library': [],
        'tracks': [{
            'name': 'Lead',
            'dispColor': 'ff7db235',
            'dispOrder': 0,
            'renderEnabled': True,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {
                'name': 'main',
                'uuid': 'w8-main-group',
                'parameters': {
                    'pitchDelta': {'mode': 'cubic', 'points': []},
                    'vibratoEnv': {'mode': 'cubic', 'points': []},
                    'loudness': {'mode': 'cubic', 'points': []},
                    'tension': {'mode': 'cubic', 'points': []},
                    'breathiness': {'mode': 'cubic', 'points': []},
                    'voicing': {'mode': 'cubic', 'points': []},
                    'gender': {'mode': 'cubic', 'points': []},
                },
                'vocalModes': {},
                'notes': [
                    {'onset': 705600000, 'duration': 705600000, 'lyrics': 'la', 'phonemes': '', 'pitch': 60, 'attributes': {}},
                    {'onset': 1411200000, 'duration': 705600000, 'lyrics': 'mi', 'phonemes': '', 'pitch': 64, 'attributes': {}},
                ],
            },
            'mainRef': {
                'groupID': 'w8-main-group',
                'blickOffset': 0,
                'pitchOffset': 0,
                'isInstrumental': False,
                'systemPitchDelta': {'mode': 'cubic', 'points': []},
                'database': {'name': 'Demo', 'language': 'mandarin', 'phoneset': 'xsampa', 'version': '100'},
                'dictionary': '',
                'voice': {},
            },
            'groups': [],
        }],
    }
    path.write_text(json.dumps(svp, ensure_ascii=False), encoding='utf-8')
    return path


class Wave8HermeticGlobalGuardTests(unittest.TestCase):
    """Pure-Python global hygiene, 4-way manifest parity, and i18n checks (always run in CI)."""

    def test_w8_01a_global_static_open_url_and_tempdir_hygiene(self):
        # 1) Single source of truth for strip_extended_prefix
        self.assertIs(vwa_io.strip_extended_prefix, vwa_paths.strip_extended_prefix)
        self.assertEqual(vwa_paths.strip_extended_prefix(r'\\?\C:\Songs\demo.wav'), r'C:\Songs\demo.wav')
        self.assertEqual(vwa_paths.strip_extended_prefix(r'\\?\UNC\nas\share\a.mp4'), r'\\nas\share\a.mp4')
        self.assertEqual(vwa_paths.strip_extended_prefix(Path(r'C:\Songs\demo.wav')), r'C:\Songs\demo.wav')
        self.assertEqual(vwa_paths.strip_extended_prefix(''), '')

        # 2) Full-repo AST scan over the application package
        src_dir = APP / 'src' if (APP / 'src').is_dir() else APP
        allowed_cleaners = frozenset({'strip_extended_prefix', 'clean_local_path', 'local_file_path'})
        unguarded_open = []
        bare_tempdirs = []
        for py_file in sorted(src_dir.rglob('*.py')):
            tree = ast.parse(py_file.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == 'openUrl' and node.args:
                    arg0 = node.args[0]
                    if (
                        isinstance(arg0, ast.Call)
                        and isinstance(arg0.func, ast.Attribute)
                        and arg0.func.attr == 'fromLocalFile'
                        and arg0.args
                    ):
                        inner = arg0.args[0]
                        cleaner = ''
                        if isinstance(inner, ast.Call):
                            if isinstance(inner.func, ast.Name):
                                cleaner = inner.func.id
                            elif isinstance(inner.func, ast.Attribute):
                                cleaner = inner.func.attr
                        if cleaner not in allowed_cleaners:
                            unguarded_open.append(f'{py_file.name}:{node.lineno}')
                is_td = (
                    (isinstance(func, ast.Name) and func.id == 'TemporaryDirectory')
                    or (isinstance(func, ast.Attribute) and func.attr == 'TemporaryDirectory')
                )
                if is_td:
                    has_ignore = any(
                        kw.arg == 'ignore_cleanup_errors'
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is True
                        for kw in node.keywords
                    )
                    if not has_ignore:
                        bare_tempdirs.append(f'{py_file.name}:{node.lineno}')

        self.assertEqual(unguarded_open, [], f'Unguarded openUrl(QUrl.fromLocalFile): {unguarded_open}')
        self.assertEqual(bare_tempdirs, [], f'Bare TemporaryDirectory() in src: {bare_tempdirs}')

    def test_w8_01b_wave0_to_wave8_four_way_manifest_parity_and_i18n_core(self):
        # 1) All 9 Wave suites registered in tests/, packaging/source-files.json, run_tests.py, ci.yml
        manifest = json.loads((APP / 'packaging/source-files.json').read_text(encoding='utf-8'))
        manifest_entries = set(manifest.get('files', []))
        run_tests_text = (APP / 'tests/run_tests.py').read_text(encoding='utf-8')
        ci_text = (APP / '.github/workflows/ci.yml').read_text(encoding='utf-8')

        for fname in WAVE_TEST_FILES:
            self.assertTrue((APP / 'tests' / fname).is_file(), f'Missing test file: tests/{fname}')
            self.assertIn(f'tests/{fname}', manifest_entries, f'Missing in source-files.json: tests/{fname}')
            self.assertIn(f"'{fname}'", run_tests_text, f'Missing in tests/run_tests.py: {fname}')
            self.assertIn(f'tests/{fname}', ci_text, f'Missing in .github/workflows/ci.yml: tests/{fname}')

        # 2) Key cross-page labels have genuine non-empty EN & JA translations
        en_cat = i18n.catalog('en')
        ja_cat = i18n.catalog('ja')
        self.assertGreater(len(en_cat), 4000)
        self.assertGreater(len(ja_cat), 4000)
        for zh_key in ('调音工坊', '简易混音', '视频合成', '返回调音', '安装混音组件', '导出新 WAV', '本机日志目录暂不可打开。'):
            self.assertTrue(en_cat.get(zh_key), f'Missing EN translation for {zh_key!r}')
            self.assertNotEqual(en_cat.get(zh_key), zh_key, f'EN translation unchanged for {zh_key!r}')
            self.assertTrue(ja_cat.get(zh_key), f'Missing JA translation for {zh_key!r}')


@unittest.skipUnless(_has_qt6() and _has_soundfile(), 'Qt6 (PySide6) and soundfile required for Wave 8 UI/Marathon tests')
class Wave8Qt6MarathonAndVisualTests(unittest.TestCase):
    """Live Qt6 offscreen cross-page marathon, 234-combo global visual gate, stress, and openUrl tests."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication

        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.qt_warnings: list[str] = []

        def _handler(kind, _ctx, text):
            if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                cls.qt_warnings.append(str(text))

        cls._msg_handler = _handler
        qInstallMessageHandler(_handler)

    def _pump(self, steps: int = 8):
        for _ in range(steps):
            self.app.processEvents()

    def _wait_until(self, predicate, *, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.015)
        self.app.processEvents()
        return bool(predicate())

    def _teardown_workspace(self, engine, window, bridge, modes=None):
        if modes is not None:
            modes.close()
        bridge.close()
        window.close()
        self._pump()

    def _walk_overflows(self, root_item, max_w: float):
        from PySide6.QtCore import QPointF
        from PySide6.QtQuick import QQuickItem

        overflows = []

        def walk(item):
            if isinstance(item, QQuickItem) and item.isVisible() and item.width() > 0 and item.height() > 0:
                pos = item.mapToScene(QPointF(0, 0))
                if pos.x() + item.width() > max_w + 2.0 and not item.clip():
                    overflows.append((
                        item.objectName() or item.metaObject().className(),
                        round(pos.x(), 1),
                        round(pos.x() + item.width(), 1),
                        max_w,
                    ))
                if not item.clip():
                    for child in item.childItems():
                        walk(child)
            elif isinstance(item, QQuickItem) and item.isVisible():
                for child in item.childItems():
                    walk(child)

        walk(root_item)
        return overflows

    def test_w8_02_cross_page_marathon_end_to_end(self):
        """Convert an actual score, edit/export it, correct two takes, then deliver and reopen their files."""
        import subprocess
        from PySide6.QtCore import QObject, QUrl
        from vwa.app.common import atomic_json, file_hash, load_config
        from vwa.state.project_state import read_project
        from vwa.ui.quick_app import create_workspace

        engine, window, bridge, modes = create_workspace(self.app, viewport=(1440, 900), scale=100)
        bridge.support.setSetting('reduce_motion', True)

        def wait(label, ready, snapshot):
            self.assertTrue(self._wait_until(ready, timeout=25), (label, bridge.route, snapshot()))

        def local(path):
            return QUrl.fromLocalFile(str(path))

        with vwa_io.resilient_tempdir(APP / 'work', prefix='w8-marathon-') as root:
            try:
                song = APP / 'jobs' / 'wave8-marathon'
                song.mkdir(parents=True)
                atomic_json(song / 'request.json', {'source_title': 'Wave 8 点亮整曲'})
                source = _write_minimal_svp(root / 'marathon.svp')
                old_sha = file_hash(source)
                lead = _write_wav(root / 'lead.wav', freq=293.66)
                harmony = _write_wav(root / 'harmony.wav', freq=369.99)
                bridge.navigate('processing')
                bridge.chooseMusic(local(lead))
                bridge.setPreparationField('target', 'midi')
                self.assertEqual(Path(bridge.preparation['music_path']), lead)
                self.assertTrue(window.findChild(QObject, 'preparationPage').isVisible())

                bridge.navigate('project_convert')
                converter = bridge.converter
                converter.loadSource(local(source))
                wait('inspect original score', lambda: not converter.view['busy'] and converter.view['hasSource'], lambda: converter.view)
                converter.setTargetFormat('ustx')
                converter.setOutputDir(local(root))
                converter.startConvert()
                wait('verified native conversion', lambda: not converter.view['busy'] and converter.view['hasReceipt'], lambda: converter.view)
                row = converter.view['receipt']['outputs'][0]
                self.assertTrue(row['verified'])
                converter.sendToTuning(row['path'])
                tune = bridge.tuning
                wait('converted score reached tuning', lambda: bridge.route == 'tuning'
                     and not tune.view['busy'] and len(tune.notes) >= 2, lambda: tune.view)
                note = tune.notes[0]
                tune.selectNote(note['id'])
                self.assertTrue(tune.editNoteLyric(note['id'], '星'))
                edited = root / 'edited.ustx'
                tune.exportStudioProject(local(edited))
                wait('tuning export', lambda: not tune.worker.kind and edited.is_file(), lambda: tune.studioNotice)
                self.assertEqual(file_hash(source), old_sha)

                bridge.navigate('chorus')
                chorus = bridge.chorus
                chorus.importAudio('vocal', [local(lead), local(harmony)])
                wait('both singers loaded', lambda: not chorus.view['busy'] and chorus.view['count'] == 2, lambda: chorus.view)
                chorus.importScore(local(edited))
                wait('edited score loaded as guide', lambda: not chorus.view['busy'] and bool(chorus.view['score']), lambda: chorus.view)
                chorus.selectRange(.14, .95)
                chorus.editSelection('gain', 2.5)
                self.assertTrue(chorus.view['hasEdits'])
                window.findChild(QObject, 'chorusSendMixdown').clicked.emit()
                mix = bridge.mixdown
                wait('both corrected tracks entered mix', lambda: bridge.route == 'audio_mixdown'
                     and len([row for row in mix.tracks if row['id'].startswith('vocal-') and row['path']]) == 2, lambda: mix.view)

                output = root / 'final_mix.wav'
                mix.exportStudioMix(local(output), 24, False)
                wait('real mix WAV exported', lambda: mix.view.get('result') == str(output), lambda: mix.view)
                mix.openStudioDelivery()
                delivery = bridge.delivery
                wait('verified WAV reaches delivery', lambda: bridge.route == 'video_mixdown'
                     and delivery.view['mix_audio_path'] == str(output), lambda: delivery.view)

                original = root / 'pv.mp4'
                subprocess.run([load_config()['ffmpeg'], '-loglevel', 'error', '-f', 'lavfi', '-i',
                                'color=blue:s=160x96:r=16:d=1.4', '-c:v', 'libx264', str(original)],
                               check=True, timeout=25)
                bridge.songs._set_job(song, persist=False)
                delivery.pick('mix_audio_path', local(output))
                delivery.pick('video_path', local(original))
                wait('source video inspected', lambda: not delivery.view['busy'] and delivery.view['video_info'], lambda: delivery.view)
                window.findChild(QObject, 'deliveryExportMp4').clicked.emit()
                wait('finished MP4', lambda: not delivery.view['busy'] and delivery.view['last_mp4_path'], lambda: delivery.view)
                finished = Path(delivery.view['last_mp4_path'])
                self.assertGreater(finished.stat().st_size, 1000)
                delivery.edit('platform', 'xiaohongshu')
                delivery.edit('title', '点亮整曲')
                delivery.edit('description', '保留制作署名')
                with mock.patch.object(delivery, '_open') as opened:
                    button = window.findChild(QObject, 'deliveryBuildPack')
                    self.assertTrue(button.isEnabled())
                    button.clicked.emit()
                    wait('local package finished', lambda: not delivery.view['busy'] and delivery.view['last_pack_dir'], lambda: delivery.view)
                    package = Path(delivery.view['last_pack_dir'])
                    opened.assert_called_once_with(package)
                self.assertEqual(file_hash(package / finished.name), file_hash(finished))
                self.assertIn('保留制作署名', (package / '发布文案.txt').read_text(encoding='utf-8-sig'))
                manifest = read_project(song)['delivery']
                self.assertEqual(Path(manifest['last_mp4_path']).name, finished.name)
                self.assertTrue(manifest['last_pack_dir'])

                bridge.navigate('results')
                bridge.refreshTasks()
                wait('song in history', lambda: not bridge.taskLoading and any(row['jobId'] == str(song)
                     for row in bridge.state.task_rows), lambda: bridge.taskDetail)
                bridge.selectTask(str(song))
                wait('reopen delivered song', lambda: not bridge.taskLoading and bridge.taskDetail.get('jobId') == str(song),
                     lambda: bridge.taskDetail)
                self.assertEqual(bridge.songs.current['id'], str(song))
                for route in ('components', 'updates', 'processing'):
                    bridge.navigate(route)
                    self._pump(4)
                    self.assertEqual(bridge.route, route)
            finally:
                self._teardown_workspace(engine, window, bridge, modes)

    def test_w8_03_workspaces_three_languages_two_themes_three_viewports(self):
        """180 live views: 10 workspace views x 3 real languages (zh-CN/en/ja) x 2 themes x 3 viewports."""
        from vwa.app import vwa_config as appearance_state
        from vwa.ui.quick_app import create_workspace

        expected_workshop = {
            'zh-CN': '调音工坊',
            'en': 'Tuning Workshop',
            'ja': '調声ワークショップ',
        }
        overflow_failures = []
        qml_warning_failures = []

        prev_lang = i18n.current_language()
        try:
            for lang in ('zh-CN', 'en', 'ja'):
                fake_appearance = dict(appearance_state.APPEARANCE_DEFAULTS, ui_language=lang, reduce_motion=True)
                with mock.patch.object(appearance_state, 'load_appearance', return_value=fake_appearance), \
                     mock.patch.object(appearance_state, 'save_appearance', lambda _v: None):
                    for vw, vh, sc in ((1280, 720, 100), (1050, 620, 130), (960, 640, 130)):
                        before_w = len(self.qt_warnings)
                        engine, window, bridge, modes = create_workspace(self.app, viewport=(vw, vh), scale=sc)
                        try:
                            self.assertEqual(i18n.current_language(), lang)
                            self.assertEqual(i18n.tr('调音工坊'), expected_workshop[lang])
                            from PySide6.QtCore import QObject
                            win_w = float(window.width())
                            for theme in ('dark', 'light'):
                                bridge.support.state.values['theme'] = theme
                                bridge.support.settingsChanged.emit()
                                self._pump(3)
                                for route, pane in WORKSPACES:
                                    bridge.navigate(route)
                                    self.assertEqual(bridge.route, route, f'Failed to navigate to route {route!r}')
                                    if pane is not None:
                                        bridge.setTuningTab(pane)
                                    self._pump(6)
                                    loader = window.findChild(QObject, 'shellLoader_' + route)
                                    self.assertTrue(loader.isVisible() and loader.property('item') is not None, route)
                                    if route == 'tuning':
                                        page = window.findChild(QObject, 'tuningPage')
                                        self.assertEqual(page.property('tab'), pane)
                                    ov = self._walk_overflows(window.contentItem(), win_w)
                                    if ov:
                                        overflow_failures.append(
                                            f'{lang} {theme} {vw}x{vh}@{sc}% {route}/{pane}: {len(ov)} {ov[:3]}'
                                        )
                        finally:
                            self._teardown_workspace(engine, window, bridge, modes)
                        new_w = [
                            w for w in self.qt_warnings[before_w:]
                            if any(k in w for k in ('QML', 'TypeError', 'ReferenceError', 'Binding loop'))
                        ]
                        if new_w:
                            qml_warning_failures.append(f'{lang} {vw}x{vh}@{sc}%: {new_w[:4]}')
        finally:
            i18n.set_language(prev_lang)

        self.assertEqual(overflow_failures, [], 'Horizontal UI overflows detected:\n' + '\n'.join(overflow_failures[:12]))
        self.assertEqual(qml_warning_failures, [], 'QML runtime warnings detected:\n' + '\n'.join(qml_warning_failures[:8]))

    def test_w8_04_long_session_stability_rapid_navigation_and_theme_stress(self):
        """Long-session stress: 70 rapid route flips + 12 theme toggles -> 0 warnings."""
        from vwa.app import vwa_config as appearance_state
        from vwa.ui.quick_app import create_workspace

        fake_appearance = dict(appearance_state.APPEARANCE_DEFAULTS, ui_language='zh-CN')
        before_w = len(self.qt_warnings)
        with mock.patch.object(appearance_state, 'load_appearance', return_value=fake_appearance), \
             mock.patch.object(appearance_state, 'save_appearance', lambda _v: None):
            engine, window, bridge, modes = create_workspace(self.app, viewport=(1280, 720), scale=100)
            try:
                for _ in range(7):
                    for route, pane in WORKSPACES:
                        bridge.navigate(route)
                        if pane is not None:
                            bridge.setTuningTab(pane)
                        self._pump(2)
                for _ in range(6):
                    for theme in ('light', 'dark'):
                        bridge.support.state.values['theme'] = theme
                        bridge.support.settingsChanged.emit()
                        self._pump(2)
            finally:
                self._teardown_workspace(engine, window, bridge, modes)

        self.assertTrue(bridge._closed)
        new_w = [
            w for w in self.qt_warnings[before_w:]
            if any(k in w for k in ('QML', 'TypeError', 'ReferenceError', 'Binding loop'))
        ]
        self.assertEqual(new_w, [], f'Unexpected QML warnings during stress session: {new_w[:6]}')

    def test_w8_05_current_open_url_sites_strip_extended_prefixes(self):
        from PySide6.QtGui import QDesktopServices
        from vwa.ui.quick_bridge import QuickBridge
        from vwa.ui import quick_support

        opened_urls: list = []

        def fake_open(url):
            opened_urls.append(url)
            return True

        bridge = QuickBridge()
        try:
            with vwa_io.resilient_tempdir(prefix='vwa-w8-openurl-') as tmp:
                root = Path(tmp)
                sample_mp4 = root / 'demo.mp4'
                sample_mp4.write_bytes(b'fake-mp4')
                log_dir = root / 'logs'
                log_dir.mkdir(parents=True)

                ext_mp4 = '\\\\?\\' + str(sample_mp4.resolve())
                ext_unc = r'\\?\UNC\fileserver\vwa\demo.wav'

                with mock.patch.object(QDesktopServices, 'openUrl', side_effect=fake_open):
                    # 1) QuickBridge._open_local (Win32 + UNC)
                    bridge._open_local(ext_mp4)
                    bridge._open_local(ext_unc)

                    # Delivery shared opener, checked result, and History file actions.
                    bridge.delivery._open(Path(ext_mp4))
                    bridge.delivery.draft['last_mp4_path'] = ext_mp4
                    bridge.delivery.openResult(False)
                    from vwa.ui.quick_song_workspace import file_action
                    file_action('open', ext_mp4)

                    with mock.patch.object(quick_support, 'ROOT', Path(ext_mp4).parent), \
                         mock.patch.object(quick_support, 'LOG_DIR', 'logs'):
                        bridge.support.openDiagnosticLogs()
                    bridge.support.state.values['output_directory'] = str(Path(ext_mp4).parent)
                    bridge.support.openOutputDirectory()

                self.assertEqual(len(opened_urls), 7, f'Expected seven openUrl calls, got {len(opened_urls)}')
                for idx, url in enumerate(opened_urls):
                    self.assertTrue(url.isLocalFile(), f'Call #{idx} not local file URL: {url.toString()}')
                    self.assertNotIn('%3F', url.toString(), f'Call #{idx} leaked \\\\?\\ into URL: {url.toString()}')
                    self.assertFalse(url.toLocalFile().startswith('\\\\?\\'), f'Call #{idx} leaked prefix: {url.toLocalFile()}')
        finally:
            bridge.close()
            self._pump(4)


def main():
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    print('PASS test_wave8_marathon_journeys')


if __name__ == '__main__':
    main()
