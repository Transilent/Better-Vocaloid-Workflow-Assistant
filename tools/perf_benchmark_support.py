"""Fixtures, Qt probes and report helpers for perf_benchmark.py."""

from __future__ import annotations

from collections import Counter
import ctypes
from dataclasses import replace
from fnmatch import fnmatchcase
import gc
import json
import math
import os
from pathlib import Path
import platform
import shutil
from statistics import mean, quantiles
import sys
from time import perf_counter_ns
import traceback


REPO = Path(__file__).resolve().parents[1]
PREVIEW = Path(r'C:\vwa\workspace\preview\vwa')
FRAME_NS = 16_666_667


def configure_process(root, mode):
    paths = {
        'VWA_CONFIG_PATH': root / 'config.json', 'VWA_DATA_DIR': root,
        'APPDATA': root / 'roaming', 'LOCALAPPDATA': root / 'local',
        'XDG_CONFIG_HOME': root / 'xdg-config', 'XDG_CACHE_HOME': root / 'xdg-cache',
        'VWA_CAS_CACHE_DIR': root / 'cache' / 'cas',
        'TEMP': root / 'temp', 'TMP': root / 'temp',
    }
    for key, path in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if key != 'VWA_CONFIG_PATH':
            path.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(path)
    os.environ.update(VWA_TESTING='1', BVWA_TESTING='1', VWA_REALTIME_SILENT_PROBE='1',
                      QSG_INFO='1' if mode == 'hardware' else '0')
    os.environ['QT_QPA_PLATFORM'] = 'offscreen' if mode == 'offscreen' else 'windows'
    os.environ['QSG_RHI_BACKEND'] = 'software' if mode == 'offscreen' else 'd3d11'
    os.environ['QSG_RENDER_LOOP'] = 'basic'
    for key in ('VWA_MIXDOWN_FFMPEG', 'VWA_MIXDOWN_NATIVE_DLL', 'VWA_MIXDOWN_COMPONENT_PACKAGES',
                'VWA_MIXDOWN_EXTRA_PATHS', 'VWA_MIX_TEST_PEDALBOARD_PATH'):
        os.environ.pop(key, None)

    # VWA currently derives config, jobs and cache paths from APP_ROOT.
    # Set it before importing any subpackage that captures the default root.
    sys.path.insert(0, str(REPO / 'src'))
    import vwa
    vwa.APP_ROOT = root
    shutil.copytree(REPO / 'assets', root / 'assets')
    metadata = root / 'packaging'
    metadata.mkdir()
    for name in ('version.json', 'config.example.json'):
        source = REPO / 'packaging' / name
        if source.is_file():
            shutil.copyfile(source, metadata / name)

    runtime_root = REPO if (REPO / 'runtime/qt6').is_dir() else PREVIEW
    components = root / 'components'
    components.mkdir()
    for name in ('runtime-features.json', 'pedalboard.json', 'roformer.json', 'roformer-onnx.json'):
        manifest = runtime_root / 'components' / name
        if manifest.is_file() and manifest.resolve().is_relative_to(runtime_root.resolve()):
            shutil.copyfile(manifest, components / name)
    ffmpeg = runtime_root / 'dependencies/ffmpeg/ffmpeg.exe'
    # Only consume installed runtime components whose targets stay in the selected runtime.
    if ffmpeg.is_file() and ffmpeg.resolve().is_relative_to(runtime_root.resolve()):
        os.environ['VWA_MIXDOWN_FFMPEG'] = str(ffmpeg)
    packages = runtime_root / 'dependencies/optional/pedalboard/current/packages'
    if packages.is_dir() and packages.resolve().is_relative_to(runtime_root.resolve()):
        os.environ['VWA_MIXDOWN_COMPONENT_PACKAGES'] = str(packages)
    native_output = runtime_root / 'components/native-audio/vwa_native_output.dll'
    if native_output.is_file() and native_output.resolve().is_relative_to(runtime_root.resolve()):
        os.environ['VWA_MIXDOWN_NATIVE_DLL'] = str(native_output)
    from vwa.app.vwa_config import save_config_changes
    save_config_changes({
        'output_directory': str(root / 'jobs'), 'theme': 'dark', 'check_for_updates': False,
        'auto_download_updates': False, 'python': sys.executable,
        **({'ffmpeg': str(ffmpeg)} if os.environ.get('VWA_MIXDOWN_FFMPEG') else {}),
    }, root)
    return runtime_root


class Fixtures:
    """Create each fixture on demand so filtered runs can skip unrelated assets."""

    def __init__(self, root):
        self.root = root
        self.summary = {}

    def tuning(self):
        from vwa.tuning.tuning_timeline import ProjectNotes, TuningState
        path = self.root / 'bench-240s.svp'
        if path.exists():
            return path
        blicks_per_second = 1_411_200_000
        names = ('Lead', 'Upper harmony', 'Lower harmony')
        tracks, library = [], []
        for track, name in enumerate(names):
            notes = []
            for index in range(240):
                onset = (index + (.05 * track if index < 239 else 0)) * blicks_per_second
                duration = (1.0 if index == 239 else .84) * blicks_per_second
                melody = (0, 2, 4, 5, 7, 4, 2, -2)[index % 8]
                notes.append({'onset': round(onset), 'duration': round(duration),
                              'pitch': (60, 67, 55)[track] + melody,
                              'lyrics': ('la', 'na', 'mi', 'ah')[index % 4]})
            curve = []
            for tick in range(24001):
                curve.extend((tick * (blicks_per_second // 100),
                              round(18 * math.sin(tick * .33 + track)
                                    + 8 * math.sin(tick * .018), 3)))
            tracks.append({'name': name, 'mainRef': {'isInstrumental': False, 'blickOffset': 0},
                           'mainGroup': {'notes': notes,
                                         'parameters': {'pitchDelta': {'mode': 'linear', 'points': curve}}}})
            if track == 0:
                # Native SVP editing deliberately locks notes whose group has pitch automation.
                # Keep one four-note group free of automation for geometry gestures.
                group_id = 'ab5bc928-abdb-4323-a8b9-9232afd80d5f'
                library.append({'uuid': group_id, 'name': 'Editable phrase', 'notes': notes[8:12]})
                del notes[8:12]
                tracks[-1]['groups'] = [{'groupID': group_id, 'blickOffset': 0, 'pitchOffset': 0}]
        path.write_text(json.dumps({'version': 196, 'tracks': tracks, 'library': library,
                                    'time': {'tempo': [{'position': 0, 'bpm': 120}],
                                             'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}]}},
                                   separators=(',', ':')), encoding='utf-8')
        project = ProjectNotes.load(path)
        # Use the public one-stroke operation to generate canonical note-local anchors.
        ordered = sorted(project.notes.values(), key=lambda row: row['start'])
        lead = [row for row in ordered if row['trackId'] == project.editable[0]]
        strokes = ()
        for note in lead[::3]:
            first = note['start']
            strokes = project.pitch_layer.gesture(strokes, {}, note['id'], 'draw',
                                                  [[first + .11, 12], [first + .32, 30], [first + .68, -16]])
        regions = [project.region(track, 4.0 + index * 28, 6.5 + index * 28,
                                  {'preset': 'gentle', 'strength': .65, 'pitch': True})
                   for track in project.editable for index in range(8)]
        TuningState(self.root).write(project, {
            'schema_version': 2, 'input_sha256': project.sha256, 'regions': regions,
            'options': {'track_indices': [0, 1, 2], 'pitch_strokes': list(strokes)},
            'preset': None, 'confirmed': False,
        })
        self.summary['tuning'] = {'seconds': 240, 'tracks': len(project.editable),
                                  'notes': len(project.notes), 'pitch_points_per_track': 24001,
                                  'manual_strokes': len(strokes), 'style_regions': len(regions)}
        return path

    def audio(self, name, seconds, rate, channels, voice):
        import numpy as np
        import soundfile as sf
        path = self.root / (name + '.wav')
        if path.exists():
            return path
        rng = np.random.default_rng(817 + voice)
        with sf.SoundFile(path, 'w', samplerate=rate, channels=channels, subtype='PCM_16') as stream:
            for second in range(seconds):
                t = np.arange(rate, dtype=np.float64) / rate
                pitch = (57, 60, 62, 64, 62, 60, 55, 57)[second % 8] + (0, 4, 7, -12)[voice % 4]
                frequency = 440 * 2 ** ((pitch - 69) / 12)
                offset = .025 * voice
                envelope = np.clip(np.minimum((t - offset) * 39, (.81 + offset - t) * 20), 0, 1)
                phase = 2 * np.pi * frequency * t + .22 * np.sin(2 * np.pi * 5.4 * t)
                signal = envelope * (.13 * np.sin(phase) + .031 * np.sin(2 * phase)
                                     + .013 * np.sin(3 * phase) + .004 * rng.standard_normal(rate))
                if channels == 2:
                    signal = np.column_stack((signal, .94 * signal + .012 * envelope * np.cos(phase)))
                stream.write(signal)
        return path

    def chorus(self):
        from vwa.chorus.chorus_project import ChorusProject, Edit, Lyric, Phrase, Recording
        path = self.root / 'bench-takes.vwachorus'
        if path.exists():
            return path
        names = ('lead-guide', 'lead-take', 'upper-harmony', 'lower-harmony')
        tracks = [replace(Recording.read(self.audio(name, 72, 24000, 1, index),
                                         'guide' if index == 0 else 'vocal', identity=name),
                          part='Lead' if index < 2 else 'Harmony')
                  for index, name in enumerate(names)]
        phrases = tuple(Phrase(float(index), index + .84, f'Phrase {index + 1}',
                               f'phrase-{index}', (Lyric('', 'la na mi ah', 'en', True),), tracks[0].id)
                        for index in range(72))
        edits = tuple(Edit(track.id, 'timing', index + .04, index + .72, .022, manual=True)
                      for track in tracks[1:] for index in range(0, 72, 6))
        project = replace(ChorusProject.fresh('Benchmark ensemble').add(tracks),
                          id='benchmark-ensemble', guide=tracks[0].id, phrases=phrases, edits=edits)
        project.save(path)
        self.summary['chorus'] = {'seconds': 72, 'takes': len(tracks), 'phrases': len(phrases),
                                  'timing_edits': len(edits)}
        return path

    def mixdown(self):
        self.summary['mixdown'] = {'seconds': 60, 'tracks': 4, 'sample_rate': 44100, 'channels': 2}
        return [self.audio(f'mix-stem-{index}', 60, 44100, 2, index) for index in range(4)]

    def history(self):
        if 'results' in self.summary:
            return
        from vwa.state.project_state import update_project
        for index in range(200):
            name = f'Benchmark {"Night" if index % 2 else "Day"} {index:03d}'
            job = self.root / 'jobs' / f'benchmark-song-{index:03d}'
            update_project(job, {'title': name})
            os.utime(job / 'project.vwa.json', (1_760_000_000 + index,) * 2)
        self.summary['results'] = {'jobs': 200}

def matches_filter(name, patterns):
    names = (name, *name.split('__'))
    return not patterns or any(fnmatchcase(candidate, item.strip())
                               for item in patterns.split(',') for candidate in names)


def stats(samples, prefix=''):
    if not samples:
        return {f'{prefix}{key}_ms': None for key in ('p50', 'p95', 'max', 'mean')}
    if len(samples) >= 2:
        percentiles = quantiles(samples, n=100, method='inclusive')
        p50, p95 = percentiles[49], percentiles[94]
    else:
        p50 = p95 = samples[0]
    return {f'{prefix}{key}_ms': round(value, 3)
            for key, value in zip(('p50', 'p95', 'max', 'mean'), (p50, p95, max(samples), mean(samples)))}


def interval_ms(first, last):
    return (last - first) / 1_000_000


def memory():
    rss = None
    if os.name == 'nt':
        from ctypes import wintypes
        class Counters(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ('peak', 'working', 'paged_peak', 'paged',
                                                    'nonpaged_peak', 'nonpaged', 'pagefile', 'pagefile_peak')]
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        psapi = ctypes.WinDLL('psapi', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD)
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        counters = Counters()
        counters.size = ctypes.sizeof(counters)
        if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.size):
            raise ctypes.WinError(ctypes.get_last_error())
        rss = counters.working / 1024**2
    gc.collect()
    return rss, len(gc.get_objects())


def create_window(runtime_root, mode, quick):
    from vwa.ui.quick_runtime import configure_quick_runtime
    configure_quick_runtime(runtime_root, software=mode == 'offscreen')
    from PySide6.QtCore import qVersion
    from PySide6.QtGui import QGuiApplication
    from vwa.ui.quick_app import create_workspace

    app = QGuiApplication(['vwa-perf'])
    app.setQuitOnLastWindowClosed(False)
    engine, window, bridge, modes = create_workspace(app, root=REPO, show=True, viewport=(1440, 900))
    bench = Benchmark(app, engine, window, bridge, modes, mode, quick)
    try:
        # Prevent timed speculative loads from pre-warming the cold route case.
        pages = window.findChild(bench.QObject, 'shellPages')
        for timer in pages.children():
            if timer.metaObject().className() == 'QQmlTimer' and timer.property('interval') == 35:
                timer.setProperty('running', False)
        bench.wait_for(lambda: bench.frames, 'initial frameSwapped', timeout=8)
        graphics = window.rendererInterface().graphicsApi().name
        expected = 'Direct3D11' if mode == 'hardware' else 'Software'
        if graphics != expected or not window.isExposed():
            raise RuntimeError(f'platform={app.platformName()}, graphics={graphics}, exposed={window.isExposed()}; '
                               f'expected an exposed {expected} window')
        bench.environment = {
            'mode': mode, 'quick': quick, 'qt': qVersion(), 'platform': app.platformName(),
            'graphics_api': graphics, 'render_loop': 'basic', 'viewport': [window.width(), window.height()],
            'refresh_rate_hz': window.screen().refreshRate(), 'system': platform.platform(),
            'processor': os.environ.get('PROCESSOR_IDENTIFIER', platform.processor()),
        }
        return bench
    except Exception:
        bench.close()
        raise


class Benchmark:
    def __init__(self, app, engine, window, bridge, modes, mode, quick):
        from PySide6.QtCore import QEvent, QEventLoop, QObject, QPoint, QPointF, Qt, QTimer, QUrl
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtTest import QTest
        self.app, self.engine, self.window, self.bridge, self.modes = app, engine, window, bridge, modes
        self.QObject, self.QPoint, self.QPointF = QObject, QPoint, QPointF
        self.QEvent, self.Qt, self.QWheelEvent, self.QTest, self.QUrl = QEvent, Qt, QWheelEvent, QTest, QUrl
        self.mode, self.quick = mode, quick
        self.frames, self.heartbeats = [], []
        window.frameSwapped.connect(self._frame, Qt.ConnectionType.DirectConnection)
        self.timer = QTimer()
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(5)
        self.timer.timeout.connect(self._heartbeat)
        self.timer.start()
        self.wait_loop = QEventLoop()
        self.wait_timer = QTimer()
        self.wait_timer.setSingleShot(True)
        self.wait_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.wait_timer.timeout.connect(self.wait_loop.quit)
        self.fixtures = None

    def _frame(self):
        self.frames.append(perf_counter_ns())

    def _heartbeat(self):
        self.heartbeats.append(perf_counter_ns())

    def close(self):
        self.timer.stop()
        self.bridge.close()
        self.window.hide()
        self.engine.deleteLater()
        self.app.sendPostedEvents(None, self.QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def url(self, path):
        return self.QUrl.fromLocalFile(str(path))

    def wait(self, millis):
        self.wait_timer.start(millis)
        self.wait_loop.exec()

    def wait_for(self, predicate, description, *, timeout=15):
        limit = perf_counter_ns() + int(timeout * 1_000_000_000)
        while not predicate():
            if perf_counter_ns() > limit:
                raise TimeoutError(f'Timed out waiting for {description}')
            self.wait(5)

    def obj(self, name, parent=None):
        if parent is None:
            parent = self.window
        item = parent.findChild(self.QObject, name)
        if item is None and parent is self.window:
            item = self.window.contentItem().findChild(self.QObject, name)
        if item is None:
            raise LookupError(f'QML object not found: {name}')
        return item

    def navigate(self, route):
        self.bridge.navigate(route)
        loader = self.obj('shellLoader_' + ('video_mixdown' if route == 'publishing' else route))
        self.wait_for(lambda: loader.property('visible'), f'visible {route} page')
        return loader

    def point(self, item, x=None, y=None):
        x = item.width() / 2 if x is None else x
        y = item.height() / 2 if y is None else y
        return item.mapToScene(self.QPointF(x, y)).toPoint()

    def wheel(self, point, delta, modifier=None):
        modifier = self.Qt.KeyboardModifier.NoModifier if modifier is None else modifier
        event = self.QWheelEvent(self.QPointF(point), self.QPointF(self.window.mapToGlobal(point)),
                                 self.QPoint(), self.QPoint(0, delta), self.Qt.MouseButton.NoButton,
                                 modifier, self.Qt.ScrollPhase.NoScrollPhase, False)
        self.app.sendEvent(self.window, event)

    def step_count(self, count):
        return min(count, 8) if self.quick else count

    def reset(self):
        self.operations, self.slot_samples, self.suboperations, self.connections = [], {}, {}, []
        self.cleanups = []
        self.signal_events, self.paint_events = Counter(), Counter()
        self.frame_ranges = []
        self.details = {}
        self.recording = False

    def observe(self, obj, names):
        for name in names:
            signal = getattr(obj, name)
            label = f'{obj.metaObject().className()}.{name}'
            self.connect(signal, self.signal_events, label)

    def connect(self, signal, counts, label):
        def increment(*_args):
            if self.recording:
                counts[label] += 1
        signal.connect(increment)
        self.connections.append((signal, increment))

    def observe_paints(self):
        for index, canvas in enumerate(self.window.findChildren(self.QObject)):
            if hasattr(canvas, 'painted') and canvas.metaObject().indexOfSignal('painted()') >= 0 and canvas.isVisible():
                parent = canvas.parentItem()
                parent_name = parent.objectName() if hasattr(parent, 'objectName') else ''
                name = canvas.objectName() or (f'{parent_name}.canvas' if parent_name else f'canvas_{index}')
                self.connect(canvas.painted, self.paint_events, name)

    def operation(self, function, *args, label=None, profile=False):
        # Observe the outer application slot even when it is entered from QML.
        points = self.slot_samples
        calls = {}
        boundaries = {'setViewport', 'editPitchStroke', 'brushPitch', 'editNoteGeometry',
                      'previewNoteGeometry', 'selectNote', 'setStyleStrength', 'undoRegions', 'redoRegions',
                      '_update_notes', '_render_studio_curves', '_replace_edits', 'pitchCurves'}
        def trace(frame, event, _arg):
            code = frame.f_code
            if code.co_name not in boundaries or not code.co_filename.endswith('quick_tuning.py'):
                return
            if event == 'call':
                calls[frame] = perf_counter_ns()
            elif event == 'return' and frame in calls:
                points.setdefault(code.co_name, []).append(interval_ms(calls.pop(frame), perf_counter_ns()))

        start = perf_counter_ns()
        if profile:
            sys.setprofile(trace)
        try:
            return function(*args)
        finally:
            if profile:
                sys.setprofile(None)
            elapsed = interval_ms(start, perf_counter_ns())
            self.operations.append(elapsed)
            if label:
                self.suboperations.setdefault(label, []).append(elapsed)

    def paced(self, count, action, *, profile=False, label=None):
        count = self.step_count(count)
        start = perf_counter_ns()
        try:
            for step in range(count):
                self.operation(action, step, count, label=label, profile=profile)
                remaining_ns = start + (step + 1) * FRAME_NS - perf_counter_ns()
                self.wait(max(1, math.ceil(remaining_ns / 1_000_000)))
        finally:
            self.frame_ranges.append((start, perf_counter_ns()))

    def run(self, scenario):
        self.reset()
        row = {'scenario': scenario.name, 'tier': scenario.tier, 'status': 'ok'}
        started = None
        try:
            action = scenario.prepare(self)
            self.observe_paints()
            self.wait(25)
            before = memory() if scenario.tier == 'T3' else None
            started = perf_counter_ns()
            self.recording = True
            action()
            self.wait(130)
            if before:
                # Keep collection out of the event-loop stall estimate.
                self.recording = False
                end = perf_counter_ns()
                after = memory()
                row.update(rss_delta_mb=(round(after[0] - before[0], 3) if after[0] is not None else None),
                           py_objects_delta=after[1] - before[1])
            else:
                end = perf_counter_ns()
        except Exception:
            row.update(status='error', traceback=traceback.format_exc())
            end = perf_counter_ns()
        finally:
            self.recording = False
            for signal, increment in self.connections:
                try:
                    signal.disconnect(increment)
                except RuntimeError:
                    # Loader eviction destroys the C++ canvas and its signal connections.
                    continue
            for cleanup in reversed(self.cleanups):
                try:
                    cleanup()
                except Exception:
                    row.update(status='error', traceback=row.get('traceback', '') + traceback.format_exc())

        intervals = [interval_ms(a, b) for first, last in self.frame_ranges
                     for a, b in zip(self.frames, self.frames[1:]) if first <= a <= b <= last]
        ticks = [tick for tick in self.heartbeats if started is not None and started <= tick <= end]
        if started is not None:
            ticks = [started, *ticks, end]
        stall = max((interval_ms(a, b) for a, b in zip(ticks, ticks[1:])), default=0)
        worst = sorted(intervals, reverse=True)[:math.ceil(len(intervals) / 100)]
        row.update(stats(self.operations), **stats(intervals, 'frame_'), operation_count=len(self.operations),
                   event_loop_max_stall_ms=round(stall, 3), frame_interval_count=len(intervals),
                   low_1pct_fps=round(1000 / mean(worst), 2) if worst else None,
                   signal_count=sum(self.signal_events.values()), paint_count=sum(self.paint_events.values()),
                   signals=dict(self.signal_events), paints=dict(self.paint_events),
                   python_slots={key: {**stats(value), 'count': len(value), 'total_ms': round(sum(value), 3)}
                                 for key, value in self.slot_samples.items()},
                   suboperations={key: {**stats(value), 'count': len(value)}
                                  for key, value in self.suboperations.items()}, details=self.details)
        row['color'], row['rank_score'] = grade(row)
        self.frames.clear()
        self.heartbeats.clear()
        return row


def grade(row):
    if row['status'] != 'ok':
        return 'ERROR', None
    if row['tier'] == 'T3':
        p95, maximum, green, red, hard = row['event_loop_max_stall_ms'], 0, 25, 50, math.inf
    elif row['tier'] == 'T1':
        p95 = max(row['p95_ms'] or 0, row['frame_p95_ms'] or 0)
        maximum = max(row['max_ms'] or 0, row['frame_max_ms'] or 0)
        green, red, hard = 12, 16.6, 33
    else:
        p95, maximum = row['p95_ms'] or 0, row['max_ms'] or 0
        green, red, hard = 30, 50, 100
    color = 'RED' if p95 > red or maximum > hard else 'GREEN' if p95 < green else 'YELLOW'
    return color, round(max(p95 / red, maximum / hard), 3)

HOTSPOTS = (
    ('Tuning piano-roll panning and scrolling',
     ('tuning_t1_piano_pan', 'tuning_t1_piano_zoom', 'tuning_t1_pitch_scroll', 'tuning_t1_multitrack_pan'),
     'QuickTuning.setViewport in src/vwa/ui/quick_tuning.py:1696 replaces the padded Python note projection '
     'only when the viewport crosses its cached bounds. Every viewport change still invalidates QML bindings. '
     'src/quick_ui/TuningTimeline.qml:173 projects visible notes, line 415 lays out note rectangles, and lines 760–777 '
     'invalidate the score Canvas. Line 1542 redraws the pitch overlay. Vertical scroll changes only the QML row '
     'offset, so it provides a control for the repaint path without a Python viewport update.'),
    ('Tuning brush and eraser',
     ('tuning_t1_timeline_brush_drag', 'tuning_t1_param_lane_brush_drag', 'tuning_t1_eraser_drag',
      'tuning_t2_brush_commit', 'tuning_t2_eraser_commit'),
     'In src/quick_ui/TuningTimeline.qml:502 and :1410, move events collect a sample and repaint the gesture. '
     'src/quick_ui/TuningParameterLane.qml:192 requests a graph repaint for each move. The heavy edit is separate '
     'on release. QuickTuning.editPitchStroke/brushPitch at src/vwa/ui/quick_tuning.py:1933–1950 normalizes the '
     'stroke and applies the pitch layer. Range brush release also clips and smooths intersected notes in '
     'src/vwa/tuning/tuning_pitch_layer.py:327. ProjectNotes.with_edits validates the remaining strokes, and '
     'QuickTuning._replace_edits at line 2278 emits notesChanged, regionsChanged and changed on the GUI thread. '
     'Inclusive Python slot times include nested calls and synchronous QML signal handlers.'),
    ('Shell routes and Results history',
     ('shell_route_cold_switch', 'shell_route_warm_switch',
      'results_200_jobs_filter_scroll__components_filter_and_select__settings_tab_switch_and_toggles'),
     'src/quick_ui/Main.qml:1630–1677 mounts Loader content on demand. src/vwa/ui/quick_bridge.py:1847 starts the '
     'Results index in a worker. Each setTaskQuery call at line 1876 filters and sorts in _task_rows, runs '
     'RowsModel.replace_rows, and emits the UI updates on the GUI thread.'),
    ('Chorus and Mixdown',
     ('chorus_load_heavy_project', 'chorus_t1_timeline_pan_zoom', 'chorus_t1_pitch_edit_drag',
      'mixdown_load_heavy_session', 'mixdown_t1_eq_band_drag', 'mixdown_t1_waveform_and_meters'),
     'QuickChorus._open_project at src/vwa/ui/quick_chorus.py:642 loads per-take features on a worker; '
     'ChorusTimeline.qml:283 paints individual waveforms. QuickMixdown.chooseSource at '
     'src/vwa/ui/quick_mixdown.py:995 schedules waveform extraction for the current set of stems. On each EQ move, '
     '_adjust_studio_band applies the parameters and _after_render_change recomputes and emits a new view. The '
     'MixdownEq response Canvas redraws from that view while playback meter updates arrive separately.'),
)


def write_report(output, tag, benchmark, rows):
    output.mkdir(parents=True, exist_ok=True)
    ranked = sorted(rows, key=lambda row: row['rank_score'] if row['rank_score'] is not None else -1, reverse=True)
    payload = {'environment': benchmark.environment, 'fixtures': benchmark.fixtures.summary,
               'scenario_count': len(rows), 'scenarios': rows,
               'ranked_scenarios': [row['scenario'] for row in ranked]}
    (output / (tag + '.json')).write_text(json.dumps(payload, indent=2, allow_nan=False) + '\n',
                                        encoding='utf-8')

    def format_value(value):
        return '—' if value is None else (f'{value:.3f}' if isinstance(value, float) else str(value))

    env = benchmark.environment
    lines = [
        '# VWA 4.0 runtime performance baseline', '',
        f"Qt {env['qt']} · {env['platform']} · {env['graphics_api']} · {env['render_loop']} render loop · "
        f"{env['viewport'][0]}×{env['viewport'][1]} · {env['refresh_rate_hz']:g} Hz", '',
        f"{len(rows)} scenarios, {sum(row['status'] == 'ok' for row in rows)} completed successfully. "
        + ('Short sampling run.' if env['quick'] else 'Full sampling run.'), '',
        'Operations are timed on the GUI thread and include explicit completion waits where labeled. '
        'T1 input targets 60 Hz. Frame intervals are between observed frameSwapped signals inside each paced phase. '
        'Idle gaps between phases are excluded. The slowest 1% of frame intervals are averaged and converted to FPS. '
        'The 5 ms heartbeat reports measured callback gaps. Canvas counts cover visible canvases connected at scenario start. '
        'Tuning slot sampling uses a main-thread Python profiler inside probes and can add overhead.', '',
        'Cold navigation starts with the shell preloader stopped. Continuous gestures use either the QML input path '
        'or the controller slots invoked by that path. Fixtures are synthetic. Chorus uses precomputed pitch contours '
        'and Mixdown uses real DSP and meters with silent output.', '',
        'T1 grades use the worse of operation and frame P95. Green is below 12 ms. Red is above 16.6 ms or a max above 33 ms. '
        'T2 uses operation P95, with green below 30 ms and red above 50 ms or a max above 100 ms. '
        'T3 uses heartbeat gap, with green below 25 ms and red above 50 ms. Values between those bounds are yellow. '
        'Ranking uses the largest ratio against the applicable red boundary.', '',
        '| Rank | Scenario | Tier | Grade | Op P50 / P95 / max (ms) | Frame P50 / P95 / max (ms) | 1% low FPS | Paints | Signals | Stall (ms) |',
        '|---:|---|---|---|---|---|---:|---:|---:|---:|',
    ]
    for index, row in enumerate(ranked, 1):
        values = [index, row['scenario'], row['tier'], row['color']]
        for prefix in ('', 'frame_'):
            values.append(' / '.join(format_value(row[prefix + key + '_ms']) for key in ('p50', 'p95', 'max')))
        values.extend(row[key] for key in ('low_1pct_fps', 'paint_count', 'signal_count', 'event_loop_max_stall_ms'))
        lines.append('| ' + ' | '.join(format_value(value) for value in values) + ' |')

    lines += ['', '## Code paths and measurements', '']
    by_name = {row['scenario']: row for row in rows if row['status'] == 'ok'}
    for title, names, explanation in HOTSPOTS:
        available = [by_name[name] for name in names if name in by_name]
        if not available:
            continue
        lines += [f'### {title}', '', explanation, '']
        for row in available:
            timings = ', '.join(f"{key} P95 {result['p95_ms']:.3f} ms ({result['count']} calls)"
                                for key, result in row['python_slots'].items())
            suboperations = ', '.join(f"{key} P95 {result['p95_ms']:.3f} ms"
                                      for key, result in row['suboperations'].items())
            lines.append(f"- `{row['scenario']}` measured {row['event_loop_max_stall_ms']:.3f} ms heartbeat gap "
                         f"with {row['paint_count']} paints and {row['signal_count']} signals."
                         + (f' Python slot timings were {timings}.' if timings else '')
                         + (f' Operation breakdown was {suboperations}.' if suboperations else ''))
        lines.append('')

    for row in rows:
        if row['tier'] == 'T3' and row['status'] == 'ok':
            lines.append(f"- `{row['scenario']}` changed RSS by {format_value(row['rss_delta_mb'])} MiB "
                         f"and tracked Python objects by {row['py_objects_delta']:+d} after collection.")
    errors = [row for row in rows if row['status'] == 'error']
    if errors:
        lines += ['', '## Scenario errors']
        for row in errors:
            lines += ['', f"### {row['scenario']}", '', '```text', row['traceback'].rstrip(), '```']
    (output / (tag + '.md')).write_text('\n'.join(lines) + '\n', encoding='utf-8')



