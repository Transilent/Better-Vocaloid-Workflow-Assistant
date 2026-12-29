"""Offscreen Qt helpers with lazy imports for optional Qt tests."""
from contextlib import contextmanager
import json
import re
from time import monotonic
import os
from pathlib import Path
import sys

APP = Path(__file__).resolve().parents[1]


def visual_items(item, name=None):
    if item is None:
        return
    if name is None or item.objectName() == name:
        yield item
    for child in item.childItems():
        yield from visual_items(child, name)


def _visual_walk(root, name=None):
    stack = [root]
    seen = set()
    # Keep temporary PySide6 wrappers alive during traversal so pymalloc cannot
    # recycle a popped item's id() for a later childItems() wrapper.
    refs = []
    while stack:
        node = stack.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        refs.append(node)
        try:
            if name is None or node.objectName() == name:
                yield node
        except (AttributeError, TypeError):
            pass
        try:
            stack.extend(node.childItems())
        except (AttributeError, TypeError):
            pass


def find_item(window, name):
    """Find a QML item including Repeater delegates (not QObject children)."""
    from PySide6.QtCore import QObject
    from PySide6.QtQuick import QQuickItem

    if not hasattr(window, 'contentItem'):
        for node in _visual_walk(window, name):
            return node
        return window.findChild(QObject, name) if hasattr(window, 'findChild') else None
    found = window.findChild(QObject, name)
    if found is not None:
        return found
    # Touching the QQuickItem child set makes lazy Repeater delegates queryable in
    # PySide; without this pass the sidebar's nav buttons are not yet materialized.
    window.findChildren(QQuickItem)
    # Repeater delegates (sidebar nav items) live in the visual item tree, not the
    # QObject child tree. The sidebar is a direct QObject child; walk its subtree.
    sidebar = window.findChild(QObject, 'shellSidebar')
    if sidebar is not None:
        for node in _visual_walk(sidebar, name):
            return node
    return None


def has_qt6() -> bool:
    for candidate in (
        os.environ.get('VWA_TEST_QT6_ROOT', ''),
        r'C:\vwa\workspace\preview\vwa\runtime\qt6',
        str(APP / 'runtime/qt6'),
    ):
        if candidate and Path(candidate).is_dir() and candidate not in sys.path:
            sys.path.insert(0, candidate)
    try:
        import PySide6  # noqa: F401
        return True
    except ImportError:
        return False


def make_tuning(root: Path):
    from tests.factories import sample_svp_dict

    from PySide6.QtCore import QObject
    from vwa.ui.quick_piano_tone import PianoTonePreview
    from vwa.ui.quick_tuning import QuickTuning
    from vwa.ui.quick_work import WorkerLane
    from vwa.tuning.tuning_timeline import ProjectNotes

    svp_path = root / 'song.svp'
    svp_path.write_text(json.dumps(sample_svp_dict(), ensure_ascii=False), encoding='utf-8')
    parent = QObject()
    parent.piano_tone = PianoTonePreview(hardware_playback=False)
    lane = WorkerLane(parent, 'test-tuning-ux')
    tuning = QuickTuning(parent, lane, root=root)
    project = ProjectNotes.load(svp_path)
    tuning.project = project
    tuning._mode = 'single'
    tuning._active = next(iter(project.tracks))
    tuning._selected = [tuning._active]
    tuning._left, tuning._span = project.minimum, max(4.0, project.maximum - project.minimum)
    tuning._update_notes(schedule_curves=False, notify_pitch=False)
    return parent, lane, tuning


FATAL = re.compile(r'ReferenceError|TypeError|Binding loop|Unable to assign \[undefined\]|Cannot load|'
                   r'is not a type|is unavailable|Loader:|Cannot assign to non-existent property', re.I)


@contextmanager
def capture_fatal_qml_warnings(window=None):
    """Capture process-wide warnings, including those emitted during window creation."""
    from PySide6.QtCore import qInstallMessageHandler

    fatal = []

    def capture(level, context, message):
        if '.qml' in message and FATAL.search(message):
            fatal.append(message)

    previous = qInstallMessageHandler(capture)
    try:
        yield fatal
    finally:
        qInstallMessageHandler(previous)


def pump(app, ms):
    from PySide6.QtTest import QTest

    app.processEvents()
    QTest.qWait(ms)


def wait_until(predicate, timeout, label, *, fatal=()):
    from PySide6.QtTest import QTest

    deadline = monotonic() + timeout
    while not predicate():
        if fatal:
            raise AssertionError(fatal)
        if monotonic() >= deadline:
            raise AssertionError(f'Timed out waiting for {label}')
        QTest.qWait(15)


def item_scene_bounds(item, window):
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtQuick import QQuickItem

    name = item.objectName() or item.metaObject().className()
    assert item.property('visible'), name
    origin = (item.mapToScene(QPointF()) if isinstance(item, QQuickItem)
              else QPointF(item.property('x'), item.property('y')))
    rect = QRectF(origin.x(), origin.y(), item.property('width'), item.property('height'))
    assert rect.isValid(), (name, rect)
    assert QRectF(-1, -1, window.width() + 2, window.height() + 2).contains(rect), (name, rect)
    return rect


def assert_no_overlap(window, *names, fatal=()):
    checked = {}
    for name in names:
        def visible():
            item = find_item(window, name)
            return item is not None and item.property('visible')

        wait_until(visible, 10, name, fatal=fatal)
        rect = item_scene_bounds(find_item(window, name), window)
        for other, previous in checked.items():
            assert not rect.intersects(previous), (name, rect, other, previous)
        checked[name] = rect


class QmlHarness:
    def __init__(self, window, fatal):
        self.window = window
        self.fatal = fatal

    def find(self, name):
        return find_item(self.window, name)

    def wait(self, predicate, label):
        wait_until(predicate, 10, label, fatal=self.fatal)

    def bounds(self, item):
        return item_scene_bounds(item, self.window)

    def separate(self, *names):
        assert_no_overlap(self.window, *names, fatal=self.fatal)
