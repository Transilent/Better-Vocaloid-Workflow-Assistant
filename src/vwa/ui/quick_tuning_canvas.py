"""Scene-graph score rendering and GPU analytical-AA tuning pitch/parameter curves."""
from __future__ import annotations

from functools import cache, lru_cache
from typing import TYPE_CHECKING
import math

from PySide6.QtCore import Property, QObject, QPointF, QRectF, Qt, Signal, Slot
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPolygonF, QTextLayout, QTransform,
)
from PySide6.QtQml import QJSValue, qmlRegisterType
from PySide6.QtQuick import (
    QQuickItem, QSGNode, QSGRendererInterface,
)

from vwa.tuning.timeline_scene import SCENE_KEYS, TRACK_COLORS, TimelineScene

if TYPE_CHECKING:
    import numpy as np


@cache
def register_tuning_painters():
    qmlRegisterType(TuningScorePaintItem, 'Vwa.Tuning', 1, 0, 'TuningScorePaintItem')
    qmlRegisterType(TuningCurvePaintItem, 'Vwa.Tuning', 1, 0, 'TuningCurvePaintItem')


@lru_cache(maxsize=32)
def _font(family, size, bold=False):
    font = QFont(family)
    font.setPixelSize(max(1, size))
    font.setBold(bold)
    return font


@lru_cache(maxsize=64)
def _font_metrics(family, size, bold=False):
    return QFontMetricsF(_font(family, size, bold))


def _metrics_for(font: QFont) -> QFontMetricsF:
    return _font_metrics(font.family(), max(1, font.pixelSize()), font.bold())


def _color(value, opacity=1.0):
    color = QColor(value)
    color.setAlphaF(color.alphaF() * opacity)
    return color


@lru_cache(maxsize=1024)
def _text_layout(value, font, width):
    layout = QTextLayout(value, font)
    layout.setCacheEnabled(True)
    layout.beginLayout()
    line = layout.createLine()
    line.setLineWidth(width)
    layout.endLayout()
    return layout


class _ScoreBatch:
    """Record colored rectangles (vectorized via NumPy) and text for Qt Quick's hardware renderer."""

    def __init__(self):
        from vwa.ui.quick_gpu_geom import RectBatch
        self.rects = RectBatch()
        self.labels = {}
        self._font = QFont()
        self._color = QColor()
        self._clip = None
        self._stack = []

    def font(self):
        return self._font

    def setFont(self, font):
        self._font = font

    def setPen(self, color):
        self._color = color if isinstance(color, QColor) else QColor(color)

    def save(self):
        self._stack.append((self._font, self._color, self._clip))

    def restore(self):
        self._font, self._color, self._clip = self._stack.pop()

    def setClipRect(self, rect):
        self._clip = rect

    def fillRect(self, rect, color):
        from vwa.ui.quick_gpu_geom import premultiplied_rgba_int
        if self._clip is not None:
            rect = rect.intersected(self._clip)
        if rect.isEmpty():
            return
        rgba = premultiplied_rgba_int((color if isinstance(color, QColor) else QColor(color)).rgba())
        x, y, w, h = rect.getRect()
        self.rects.add(x, y, w, h, rgba)

    def drawRect(self, rect):
        x, y, w, h = rect.getRect()
        for edge in (QRectF(x - .5, y - .5, w + 1, 1), QRectF(x - .5, y + h - .5, w + 1, 1),
                     QRectF(x - .5, y + .5, 1, h - 1), QRectF(x + w - .5, y + .5, 1, h - 1)):
            self.fillRect(edge, self._color)

    def drawText(self, rect, _alignment, value):
        layout = _text_layout(value, self._font, rect.width())
        self.labels.setdefault(self._color.rgba(), []).append((rect.topLeft(), layout))


_PALETTE_KEYS = (
    'surface', 'raised', 'base', 'pitchBlack', 'pitchWhite', 'pianoBlack', 'pianoWhite',
    'gridSub', 'gridBeat', 'gridBar', 'accent', 'text', 'muted', 'line', 'lineSubtle',
)
_SCENE_KEYS = SCENE_KEYS


class TuningTimelineController(QObject):
    """Small QML command surface; full score snapshots stay in Python."""

    changed = Signal()

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self._revision = 0
        self._projector = TimelineScene(owner.project)
        owner.notesChanged.connect(self._invalidate)
        owner.regionsChanged.connect(self._invalidate)

    def _invalidate(self):
        self._revision += 1
        self.changed.emit()

    @Property(int, notify=changed)
    def revision(self):
        return self._revision

    def _engine(self):
        if self._projector.project is not self.owner.project:
            self._projector = TimelineScene(self.owner.project)
        return self._projector

    @staticmethod
    def _viewport(viewport):
        result = dict(viewport)
        color = result.get('accent')
        if isinstance(color, QColor):
            result['accent'] = color.name(QColor.NameFormat.HexArgb)
        return result

    def _note(self, note, viewport):
        tracks = list(self.owner.project.tracks.values()) if self.owner.project else []
        index = next((i for i, track in enumerate(tracks) if track['id'] == note['trackId']), 0)
        track = tracks[index] if tracks else {'id': note['trackId'], 'name': ''}
        lanes = viewport.get('laneTrackIds', [])
        order = lanes.index(note['trackId']) if note['trackId'] in lanes else 0
        return {**note, 'lyric': str(note.get('lyric', '')).strip(),
                'lane': {'track': track, 'index': index, 'order': order},
                'trackInk': viewport.get('accent', '#4e9af1') if index == 0 else TRACK_COLORS[index % len(TRACK_COLORS)]}

    @Slot('QVariantList', 'QVariantMap', int, result='QVariantList')
    def visibleNotes(self, tracks, viewport, _revision):
        viewport = self._viewport(viewport)
        return [self._note(note, viewport) for note in self._engine().visible_notes(tracks, viewport)]

    @Slot('QVariantMap', int, result=bool)
    def hasPitchNotes(self, viewport, _revision):
        return bool(self._engine().layout_notes(viewport))

    @Slot(QObject, 'QVariantMap', 'QVariantMap')
    def projectScene(self, item, viewport, interaction):
        if isinstance(item, TuningScorePaintItem):
            snapshot = self._engine().build_score_scene(self._viewport(viewport), interaction,
                                                       regions=[r for r in self.owner.regions if r['enabled']])
            item.set_python_scene(snapshot)

    @Slot(float, float, 'QVariantMap', result='QVariantMap')
    @Slot(float, float, 'QVariantMap', 'QVariantList', result='QVariantMap')
    def hitTest(self, x, y, viewport, preview=()):
        viewport = self._viewport(viewport)
        hit = self._engine().hit_test(x, y, viewport, preview=preview,
                                      regions=[r for r in self.owner.regions if r['enabled']])
        if 'note' in hit:
            hit['note'] = self._note(hit['note'], viewport)
        return hit

    @Slot(float, float, float, float, 'QVariantMap', result='QVariantList')
    def marqueeNoteIds(self, x0, y0, x1, y1, viewport):
        return self._engine().notes_in_marquee(x0, y0, x1, y1, viewport)

    @Slot(float, str, 'QVariantMap', result='QVariantMap')
    def laneNoteAt(self, x, track, viewport):
        note = self._engine().lane_note_at(x, track, viewport)
        return self._note(note, viewport) if note else {}

    @Slot(float, float, 'QVariantMap', float, result='QVariantMap')
    def pitchNoteAt(self, x, y, viewport, max_cents):
        note = self._engine().pitch_note_at(x, y, viewport, max_cents)
        return self._note(note, viewport) if note else {}

    @Slot(float, bool, str, 'QVariantMap', 'QVariantMap', result=float)
    def snapTime(self, seconds, allowed, track, ignore, viewport):
        division = self.owner._view_preferences['beat_division']
        targets = [key for key in self.owner._selected if key in viewport.get('laneTrackIds', ())]
        tracks = [track] if track else (targets if self.owner._mode == 'multi' else [self.owner._active])
        return self._engine().snap_time(seconds, viewport, track_ids=tracks,
                                       enabled=allowed and self.owner._view_preferences['snap'],
                                       ignore=ignore or None, grid=self.owner.snapBeat if division else None)


class TuningScorePaintItem(QQuickItem):
    """Paint a Python scene snapshot; retain the legacy QML scene setter."""

    painted = Signal()
    sceneChanged = Signal()
    paintColorsChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = {}
        self._palette = {}
        self._texture = None
        self._owned_children = []
        self.setFlag(QQuickItem.Flag.ItemHasContents)

    @Property(QJSValue, notify=sceneChanged)
    def scene(self):
        return QJSValue()

    @scene.setter
    def scene(self, value):
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        self.set_python_scene(raw)

    def set_python_scene(self, raw):
        """Submit an owned Python snapshot without a QJSValue conversion."""
        if isinstance(raw, dict) and all(key in raw for key in _SCENE_KEYS):
            self._scene = raw
            self.sceneChanged.emit()
            self.update()
        elif not raw:
            self._scene = {}
            self.sceneChanged.emit()
            self.update()

    @Property(QJSValue, notify=paintColorsChanged)
    def paintColors(self):
        return QJSValue()

    @paintColors.setter
    def paintColors(self, value):
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        if isinstance(raw, dict) and all(raw.get(key) is not None for key in _PALETTE_KEYS):
            self._palette = raw
            self.paintColorsChanged.emit()
            self.update()

    def releaseResources(self):
        self._texture = None
        self._owned_children = []

    def updatePaintNode(self, old_node, _data):
        from vwa.ui.quick_gpu_geom import make_vertex_color_node, upload_vertex_chunks
        if (not self._scene or not self._palette
                or not all(key in self._scene for key in _SCENE_KEYS)
                or not all(self._palette.get(key) is not None for key in _PALETTE_KEYS)
                or not self.width() or not self.height()):
            return old_node
        window = self.window()
        if window is None:
            return old_node
        if window.rendererInterface().graphicsApi() == QSGRendererInterface.GraphicsApi.Software:
            node = old_node or window.createImageNode()
            scale = window.effectiveDevicePixelRatio()
            image = QImage(round(self.width() * scale), round(self.height() * scale),
                           QImage.Format.Format_ARGB32_Premultiplied)
            image.setDevicePixelRatio(scale)
            painter = QPainter(image)
            try:
                self._draw(painter)
            finally:
                painter.end()
            texture = window.createTextureFromImage(image)
            node.setOwnsTexture(False)
            node.setTexture(texture)
            self._texture = texture
            node.setRect(self.boundingRect())
        else:
            node = old_node or QSGNode()
            if old_node is None:
                rects = make_vertex_color_node()
                node.appendChildNode(rects)
                self._owned_children = [rects]
            rects = node.firstChild()
            batch = _ScoreBatch()
            self._draw(batch)
            upload_vertex_chunks(rects, [batch.rects.build()])
            text_node = rects.nextSibling()
            for rgba, labels in batch.labels.items():
                if text_node is None:
                    text_node = window.createTextNode()
                    text_node.setFlag(QSGNode.Flag.OwnedByParent, False)
                    node.appendChildNode(text_node)
                    self._owned_children.append(text_node)
                text_node.clear()
                text_node.setColor(QColor.fromRgba(rgba))
                for pos, layout in labels:
                    text_node.addTextLayout(pos, layout)
                text_node = text_node.nextSibling()
            while text_node is not None:
                text_node.clear()
                text_node = text_node.nextSibling()
        self.painted.emit()
        return node

    def _draw(self, painter):
        scene, colors = self._scene, self._palette
        width, height = self.width(), self.height()
        left, right, top, bottom, row_height, offset, ruler, scale = scene['geometry']
        family = scene['font']
        painter.fillRect(QRectF(0, 0, width, height), colors['surface'])
        self._paint_lanes(painter, scene, colors, width, left, right, ruler, scale, family)

        labels = ('C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B')
        plain, bold = _font(family, 12), _font(family, 12, True)
        plain_metrics = _metrics_for(plain)
        active_pitch = scene.get('activePitch', -1)
        if active_pitch is None:
            active_pitch = -1
        painter.save()
        painter.setClipRect(QRectF(0, top, right, bottom - top))
        for pitch in range(127 - int(offset), -1, -1):
            y = top + (127 - pitch - offset) * row_height
            if y >= bottom:
                break
            name = pitch % 12
            sharp = len(labels[name]) > 1
            painter.fillRect(QRectF(left, y, right - left, row_height),
                             colors['pitchBlack' if sharp else 'pitchWhite'])
            painter.fillRect(QRectF(0, y, left, row_height), colors['pianoWhite'])
            if sharp:
                painter.fillRect(QRectF(0, y + 1, round(left * .81), max(0, row_height - 2)), colors['pianoBlack'])
            if pitch == active_pitch:
                painter.fillRect(QRectF(left, y, right - left, row_height), _color(colors['accent'], .16))
                painter.fillRect(QRectF(0, y, left, row_height), _color(colors['accent'], .36))
            painter.fillRect(QRectF(0, round(y), right, 1), colors['gridSub' if name else 'gridBar'])
            baseline = y + row_height / 2
            if left >= 24 and top + 7 <= baseline <= bottom - 7 and (not name or row_height >= 16 or pitch == active_pitch):
                painter.setFont(plain if name else bold)
                self._text(painter, colors['accent'] if pitch == active_pitch else colors['text'],
                           f'{labels[name]}{pitch // 12 - 1}', 7, baseline)
        painter.fillRect(QRectF(left - 1, top, 1, bottom - top), colors['gridBeat'])
        painter.restore()

        region_count, region_height, region_label, empty_region = scene['regions']
        painter.setFont(_font(family, round(10 * scale)))
        for row in range(region_count):
            y = ruler + row * region_height
            painter.fillRect(QRectF(0, y, width, region_height), colors['raised'])
            painter.fillRect(QRectF(0, y + region_height - 1, width, 1), colors['line'])
            self._text(painter, colors['muted'], region_label, 6, y + region_height / 2, left - 10)
            if empty_region:
                self._text(painter, colors['muted'], empty_region, left + 5, y + region_height / 2)

        painter.setFont(plain)
        grid = (colors['gridSub'], colors['gridBeat'], colors['gridBar'])
        label_end = left
        for x, level, label in scene['marks']:
            color = grid[level]
            tick = (3, 5, 8)[level]
            painter.fillRect(QRectF(x, ruler, 1, max(0, height - ruler)), color)
            painter.fillRect(QRectF(x, ruler - tick, 1, tick), color)
            if label and x >= label_end:
                end = x + 5 + plain_metrics.horizontalAdvance(label)
                if end <= right:
                    self._text(painter, colors['muted'], label, x + 5, ruler / 2)
                    label_end = end + 12
        painter.fillRect(QRectF(0, ruler - 1, right, 1), colors['lineSubtle'])
        painter.setFont(_font(family, max(12, round(12 * scale))))
        self._text(painter, colors['muted'], scene['pitchLabel'], round(7 * scale), ruler / 2)

        for x, end, drag in scene['selections']:
            if end > x:
                painter.fillRect(QRectF(x, ruler, end - x, max(0, height - ruler)),
                                 _color(colors['accent'], .19 if drag else .12))
                edge = _color(colors['accent'], .95 if drag else .7)
                painter.fillRect(QRectF(x, ruler, 1, max(0, height - ruler)), edge)
                painter.fillRect(QRectF(max(x, end - 1), ruler, 1, max(0, height - ruler)), edge)

        font_size, pad = round(12 * scale), round(5 * scale)
        painter.setFont(_font(family, font_size))
        for x, y, w, h, color, stripe, lyric, faded, selected, hovered, resize in scene['notes']:
            painter.fillRect(QRectF(x, y, w, h), _color(color, .55) if faded else color)
            if stripe:
                painter.fillRect(QRectF(x, y, min(w, 3 * scale), h), _color(stripe, .55) if faded else stripe)
            if lyric and h >= font_size + 2 and w >= round(18 * scale):
                rgb = QColor(color)
                luminance = .299 * rgb.redF() + .587 * rgb.greenF() + .114 * rgb.blueF()
                self._text(painter, '#121522' if luminance > .58 else '#ffffff', lyric, x + pad, y + h / 2,
                           w - 2 * pad)
            if selected or hovered:
                painter.setPen(_color(colors['text' if selected else 'muted']))
                painter.drawRect(QRectF(x + .5, y + .5, max(0, w - 1), max(0, h - 1)))
                if resize:
                    painter.fillRect(QRectF(x + w - 4 * scale, y + 3, round(scale), max(1, h - 6)), colors['text'])

        painter.save()
        painter.setClipRect(QRectF(left, top, right - left, bottom - top))
        for x, y, w, h, high, active in scene.get('reviewFlags', ()):
            ink = _color('#ff6961' if high else '#e8a23b', 1. if active else .78)
            painter.fillRect(QRectF(x, y, w, min(h, (2.5 if active else 1.5) * scale)), ink)
            if active:
                painter.setPen(ink)
                painter.drawRect(QRectF(x + .5, y + .5, max(0, w - 1), max(0, h - 1)))
        for x, y, w, h, lyric, active in scene.get('reviewGaps', ()):
            ink = _color('#e8a23b', .95 if active else .68)
            painter.fillRect(QRectF(x, y, w, h), _color('#e8a23b', .20 if active else .10))
            self._dashed_review_box(painter, x, y, w, h, ink, scale)
            if lyric and h >= font_size + 2 and w >= round(18 * scale):
                self._text(painter, colors['text'], lyric, x + pad, y + h / 2, w - 2 * pad)
        painter.restore()

    @staticmethod
    def _dashed_review_box(painter, x, y, width, height, ink, scale):
        dash, step = max(1, round(4 * scale)), max(2, round(7 * scale))
        for offset in range(0, math.ceil(width), step):
            length = min(dash, width - offset)
            painter.fillRect(QRectF(x + offset, y, length, 1), ink)
            painter.fillRect(QRectF(x + offset, y + height - 1, length, 1), ink)
        for offset in range(0, math.ceil(height), step):
            length = min(dash, height - offset)
            painter.fillRect(QRectF(x, y + offset, 1, length), ink)
            painter.fillRect(QRectF(x + width - 1, y + offset, 1, length), ink)

    @staticmethod
    def _text(painter, color, value, x, y, width=None):
        metrics = _metrics_for(painter.font())
        if width is not None and len(value) * metrics.height() > width:
            value = metrics.elidedText(value, Qt.TextElideMode.ElideRight, max(0, width))
            if value == '…':
                return
        painter.setPen(QColor(color))
        painter.drawText(QRectF(x, y - metrics.height() / 2, metrics.horizontalAdvance(value) + 2, metrics.height()),
                         Qt.AlignmentFlag.AlignVCenter, value)

    def _paint_lanes(self, painter, scene, colors, width, left, right, ruler, scale, family):
        footer = scene['laneFooter']
        if not footer:
            return
        empty_label, header, header_y, header_height, lane_height, band_height = footer
        font = _font(family, round(10 * scale))
        bold = _font(family, round(10 * scale), True)
        note_font = _font(family, round(9 * scale))
        for row, (name, active, track_color, notes, spans) in enumerate(scene['lanes']):
            top = ruler + row * lane_height
            painter.fillRect(QRectF(0, top, width, lane_height),
                             colors['raised' if active else 'base' if row % 2 else 'surface'])
            if active:
                painter.fillRect(QRectF(0, top, width, lane_height), _color(colors['accent'], .12))
            painter.fillRect(QRectF(0, top, max(2, round(3 * scale)), lane_height), track_color)
            text_color = colors['text' if active else 'muted']
            painter.setFont(bold if active else font)
            self._text(painter, text_color, name, round(7 * scale), top + lane_height / 2, left - round(13 * scale))
            painter.fillRect(QRectF(0, top + lane_height - 1, right, 1), colors['line'])
            painter.save()
            painter.setClipRect(QRectF(left, top, right - left, lane_height))
            for x, w, color in spans:
                painter.fillRect(QRectF(x, top, w, lane_height), _color(color, .1))
            if notes:
                lo = min(note[2] for note in notes)
                span = max(1, max(note[2] for note in notes) - lo)
                bar_bottom = top + lane_height - 13 * scale
                bar_span = max(2, bar_bottom - top - band_height - 4 * scale)
                painter.setFont(note_font)
                for x, w, pitch, color, lyric, hovered in notes:
                    y = bar_bottom - (pitch - lo) / span * bar_span
                    painter.fillRect(QRectF(x, y, w, 3 * scale), color)
                    if hovered:
                        painter.setPen(colors['text'])
                        painter.drawRect(QRectF(x + .5, y - 1.5, max(0, w - 1), max(1, 4.5 * scale)))
                    if lyric:
                        self._text(painter, text_color, lyric, x + scale, top + lane_height - round(6 * scale),
                                   w - round(2 * scale))
            else:
                painter.setFont(font)
                self._text(painter, colors['muted'], empty_label, left + 5, top + lane_height / 2)
            painter.restore()
        painter.fillRect(QRectF(0, header_y, width, header_height), colors['raised'])
        painter.fillRect(QRectF(0, header_y, round(3 * scale), header_height), colors['accent'])
        painter.setFont(bold)
        self._text(painter, colors['text'], header, left + round(5 * scale), header_y + header_height / 2,
                   right - left - round(10 * scale))
        painter.fillRect(QRectF(0, header_y + header_height - 1, width, 1), colors['line'])


def _compile_layer(layer: dict) -> dict | None:
    """Compile a layer spec (dict from QML or direct Python handle) into GPU-ready NumPy segments."""
    from vwa.ui.quick_gpu_geom import color_rgba, split_curve_points
    import numpy as np
    if not isinstance(layer, dict):
        return None
    if 'highlight' in layer:
        start, end = layer['highlight']
        return {
            'kind': 'highlight',
            'start': float(start),
            'end': float(end),
            'rgba': color_rgba(layer['color'], float(layer.get('opacity', 0.09))),
            'qcolor': _color(layer['color'], float(layer.get('opacity', 0.09))),
        }
    if 'beats' in layer:
        marks = layer.get('beats') or ()
        if not marks:
            return None
        base_color = layer.get('color', '#888888')
        return {
            'kind': 'beats',
            'marks': [(float(m[0]), int(m[1])) for m in marks],
            'rgba_levels': (
                color_rgba(base_color, 0.32),
                color_rgba(base_color, 0.60),
                color_rgba(base_color, 0.85),
            ),
            'qcolors': (
                _color(base_color, 0.32),
                _color(base_color, 0.60),
                _color(base_color, 0.85),
            ),
        }
    if 'baseline' in layer:
        return {
            'kind': 'baseline',
            'value': float(layer['baseline']),
            'rgba': color_rgba(layer['color'], float(layer.get('opacity', 1.0))),
            'qcolor': _color(layer['color'], float(layer.get('opacity', 1.0))),
        }

    color = layer.get('color', '#ffffff')
    width = float(layer.get('width', 1.5))
    dash_raw = layer.get('dash') or ()
    dash = tuple(float(v) for v in dash_raw) if dash_raw else None
    halo_color = layer.get('halo')
    halo_width = float(layer.get('haloWidth', width + 2.4)) if halo_color else 0.0
    node_width = float(layer.get('nodeWidth', 0.0))
    fill_opacity = float(layer.get('fillOpacity', 0.0))
    fill_baseline = float(layer.get('fillBaseline', 0.0))
    segments = []
    anchor_xs: list[np.ndarray] = []
    anchor_ys: list[np.ndarray] = []
    for row in layer.get('rows') or ():
        if isinstance(row, tuple) and len(row) == 6 and isinstance(row[0], np.ndarray):
            segments.append(row)
            continue
        factor = float(row.get('factor', 1.0))
        offset = float(row.get('offset', 0.0))
        show_nodes = bool(row.get('nodes', False))
        pre_segments = row.get('_segments')
        if pre_segments is not None:
            row_segs = pre_segments
        else:
            row_segs = split_curve_points(row.get('points'), factor=factor, offset=offset)
        segments.extend(row_segs)
        if show_nodes:
            for xs, ys, *_ in row_segs:
                anchor_xs.append(xs)
                anchor_ys.append(ys)
    anchors = (
        (np.concatenate(anchor_xs), np.concatenate(anchor_ys))
        if anchor_xs else (np.empty(0, dtype=np.float32), np.empty(0, dtype=np.float32))
    )
    return {
        'kind': 'curves',
        'segments': segments,
        'anchors': anchors,
        'rgba': color_rgba(color),
        'qcolor': _color(color),
        'width': width,
        'dash': dash,
        'halo_rgba': color_rgba(halo_color) if halo_color else None,
        'halo_qcolor': _color(halo_color) if halo_color else None,
        'halo_width': halo_width,
        'node_width': node_width,
        'fill_rgba': color_rgba(color, fill_opacity) if fill_opacity > 0 else None,
        'fill_qcolor': _color(color, fill_opacity) if fill_opacity > 0 else None,
        'fill_baseline': fill_baseline,
    }


class TuningCurvePaintItem(QQuickItem):
    """GPU SceneGraph analytical-AA curve renderer with zero-copy Python source support."""

    painted = Signal()
    layersChanged = Signal()
    projectionChanged = Signal()
    curveSourceChanged = Signal()
    curveChannelChanged = Signal()
    curveRevisionChanged = Signal()
    layerStyleChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layers: list[dict] = []
        self._projection: list[float] = []
        self._curve_source = None
        self._curve_channel = ''
        self._curve_revision = 0
        self._layer_style: dict = {}
        self._source_dirty = False
        self._texture = None
        self._owned_children = []
        self.setFlag(QQuickItem.Flag.ItemHasContents)
        self.setClip(True)

    @Property(QJSValue, notify=layersChanged)
    def layers(self):
        return QJSValue()

    @layers.setter
    def layers(self, value):
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        compiled = []
        for layer in raw or ():
            entry = _compile_layer(layer)
            if entry is not None:
                compiled.append(entry)
        self._layers = compiled
        self._source_dirty = False
        self.layersChanged.emit()
        self.update()

    @Property(QObject, notify=curveSourceChanged)
    def curveSource(self):
        return self._curve_source

    @curveSource.setter
    def curveSource(self, value):
        if value is not self._curve_source:
            self._curve_source = value
            self._source_dirty = True
            self.curveSourceChanged.emit()
            self.update()

    @Property(str, notify=curveChannelChanged)
    def curveChannel(self):
        return self._curve_channel

    @curveChannel.setter
    def curveChannel(self, value):
        text = str(value or '')
        if text != self._curve_channel:
            self._curve_channel = text
            self._source_dirty = True
            self.curveChannelChanged.emit()
            self.update()

    @Property(int, notify=curveRevisionChanged)
    def curveRevision(self):
        return self._curve_revision

    @curveRevision.setter
    def curveRevision(self, value):
        rev = int(value or 0)
        if rev != self._curve_revision:
            self._curve_revision = rev
            self._source_dirty = True
            self.curveRevisionChanged.emit()
            self.update()

    @Property(QJSValue, notify=layerStyleChanged)
    def layerStyle(self):
        return QJSValue()

    @layerStyle.setter
    def layerStyle(self, value):
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        style = raw if isinstance(raw, dict) else {}
        if style != self._layer_style:
            self._layer_style = style
            self._source_dirty = True
            self.layerStyleChanged.emit()
            self.update()

    @Property(QJSValue, notify=projectionChanged)
    def projection(self):
        return QJSValue()

    @projection.setter
    def projection(self, value):
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        proj = [float(x) for x in (raw or ())]
        if proj != self._projection:
            self._projection = proj
            self.projectionChanged.emit()
            self.update()

    def releaseResources(self):
        self._texture = None
        self._owned_children = []

    def _refresh_from_source(self):
        if not self._source_dirty or self._curve_source is None or not self._curve_channel:
            return
        self._source_dirty = False
        fetcher = getattr(self._curve_source, 'gpu_curve_layers', None)
        if fetcher is None:
            return
        raw_layers = fetcher(self._curve_channel, self._layer_style)
        compiled = []
        for layer in raw_layers or ():
            entry = _compile_layer(layer)
            if entry is not None:
                compiled.append(entry)
        self._layers = compiled

    def _build_gpu_chunks(self, dpr: float) -> list[np.ndarray]:
        from vwa.ui.quick_gpu_geom import RectBatch, decimate_screen_curve, extrude_aa_ribbon, extrude_area_fill, extrude_nodes, slice_visible_segment
        import numpy as np
        if len(self._projection) < 6:
            return []
        first, span, left, width, y_origin, y_scale = self._projection[:6]
        height = float(self.height())
        if width <= 0 or height <= 0 or span <= 0 or not y_scale:
            return []
        x_scale = width / span
        margin = 6.0 / x_scale
        x_lo = first - margin
        x_hi = first + span + margin
        y_a, y_b = -y_origin / y_scale, (height - y_origin) / y_scale
        low, high = (y_a, y_b) if y_a <= y_b else (y_b, y_a)
        y_margin = 6.0 / abs(y_scale)
        y_lo = low - y_margin
        y_hi = high + y_margin
        feather = max(0.65, 1.0 / max(1.0, dpr))
        max_bins = max(384, int(width * 1.15))
        x_scale_f = np.float32(x_scale)
        first_f = np.float32(first)
        left_f = np.float32(left)
        y_origin_f = np.float32(y_origin)
        y_scale_f = np.float32(y_scale)

        chunks: list[np.ndarray] = []
        rects = RectBatch()
        for layer in self._layers:
            kind = layer['kind']
            if kind == 'highlight':
                rx0 = left + (layer['start'] - first) * x_scale
                rx1 = left + (layer['end'] - first) * x_scale
                if rx1 > left and rx0 < left + width:
                    rects.add(rx0, 0.0, rx1 - rx0, height, layer['rgba'])
                continue
            if kind == 'beats':
                levels = layer['rgba_levels']
                for t_mark, lvl in layer['marks']:
                    bx = round(left + (t_mark - first) * x_scale)
                    if left <= bx <= left + width:
                        rects.add(float(bx), 0.0, 1.0, height, levels[min(2, max(0, lvl))])
                continue
            if kind == 'baseline':
                by = round(y_origin + layer['value'] * y_scale)
                if 0 <= by <= height:
                    rects.add(left, float(by), width, 1.0, layer['rgba'])
                continue

            # Curves layer
            fill_rgba = layer['fill_rgba']
            halo_rgba = layer['halo_rgba']
            rgba = layer['rgba']
            stroke_w = layer['width']
            halo_w = layer['halo_width']
            dash = layer['dash']
            base_y = y_origin + layer['fill_baseline'] * y_scale
            for xs, ys, xmin, xmax, ymin, ymax in layer['segments']:
                if xmax < x_lo or xmin > x_hi or ymax < y_lo or ymin > y_hi:
                    continue
                vxs, vys = slice_visible_segment(xs, ys, x_lo, x_hi)
                if len(vxs) < 2:
                    continue
                sx = left_f + (vxs - first_f) * x_scale_f
                sy = y_origin_f + vys * y_scale_f
                sx, sy = decimate_screen_curve(sx, sy, max_bins)
                if fill_rgba is not None:
                    chunks.append(extrude_area_fill(sx, sy, base_y, fill_rgba))
                if halo_rgba is not None and halo_w > 0:
                    chunks.append(extrude_aa_ribbon(sx, sy, halo_w, halo_rgba, feather=feather * 1.35, dash=dash))
                chunks.append(extrude_aa_ribbon(sx, sy, stroke_w, rgba, feather=feather, dash=dash))

            node_w = layer['node_width']
            if node_w > 0:
                axs, ays = layer['anchors']
                if len(axs):
                    mask = (axs >= x_lo) & (axs <= x_hi) & (ays >= y_lo) & (ays <= y_hi)
                    if mask.any():
                        nsx = left_f + (axs[mask] - first_f) * x_scale_f
                        nsy = y_origin_f + ays[mask] * y_scale_f
                        chunks.append(extrude_nodes(nsx, nsy, node_w * 0.5, rgba))

        rect_verts = rects.build()
        if len(rect_verts):
            chunks.insert(0, rect_verts)
        return chunks

    def _paint_software(self, painter: QPainter):
        from vwa.ui.quick_gpu_geom import slice_visible_segment
        if len(self._projection) < 6:
            return
        first, span, left, width, y_origin, y_scale = self._projection[:6]
        height = self.height()
        if width <= 0 or height <= 0 or span <= 0 or not y_scale:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setClipRect(QRectF(left, 0, width, height))
        x_scale = width / span
        margin = 6.0 / x_scale
        x_lo, x_hi = first - margin, first + span + margin
        y_a, y_b = -y_origin / y_scale, (height - y_origin) / y_scale
        low, high = (y_a, y_b) if y_a <= y_b else (y_b, y_a)
        y_margin = 6.0 / abs(y_scale)
        for layer in self._layers:
            kind = layer['kind']
            if kind == 'highlight':
                rx0 = left + (layer['start'] - first) * x_scale
                rx1 = left + (layer['end'] - first) * x_scale
                painter.fillRect(QRectF(rx0, 0, rx1 - rx0, height), layer['qcolor'])
                continue
            if kind == 'beats':
                for t_mark, lvl in layer['marks']:
                    bx = round(left + (t_mark - first) * x_scale)
                    if left <= bx <= left + width:
                        painter.fillRect(QRectF(bx, 0, 1, height), layer['qcolors'][min(2, max(0, lvl))])
                continue
            if kind == 'baseline':
                by = round(y_origin + layer['value'] * y_scale)
                painter.fillRect(QRectF(left, by, width, 1), layer['qcolor'])
                continue

            pen = QPen(layer['qcolor'], layer['width'], Qt.PenStyle.SolidLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            if layer['dash']:
                pen.setDashPattern([d / max(0.5, layer['width']) for d in layer['dash']])
            halo_pen = None
            if layer['halo_qcolor'] is not None:
                halo_pen = QPen(pen)
                halo_pen.setColor(layer['halo_qcolor'])
                halo_pen.setWidthF(layer['halo_width'])
            base_y = y_origin + layer['fill_baseline'] * y_scale
            for xs, ys, xmin, xmax, ymin, ymax in layer['segments']:
                if xmax < x_lo or xmin > x_hi or ymax < low - y_margin or ymin > high + y_margin:
                    continue
                vxs, vys = slice_visible_segment(xs, ys, x_lo, x_hi)
                if len(vxs) < 2:
                    continue
                sx = (left + (vxs - first) * x_scale).tolist()
                sy = (y_origin + vys * y_scale).tolist()
                path = QPainterPath()
                path.moveTo(sx[0], sy[0])
                for px, py in zip(sx[1:], sy[1:]):
                    path.lineTo(px, py)
                if layer['fill_qcolor'] is not None:
                    fill_path = QPainterPath(path)
                    fill_path.lineTo(sx[-1], base_y)
                    fill_path.lineTo(sx[0], base_y)
                    fill_path.closeSubpath()
                    painter.fillPath(fill_path, QBrush(layer['fill_qcolor']))
                if halo_pen is not None:
                    painter.setPen(halo_pen)
                    painter.drawPath(path)
                painter.setPen(pen)
                painter.drawPath(path)
            if layer['node_width'] > 0:
                axs, ays = layer['anchors']
                if len(axs):
                    mask = (axs >= x_lo) & (axs <= x_hi)
                    if mask.any():
                        node_pen = QPen(layer['qcolor'], layer['node_width'], Qt.PenStyle.SolidLine,
                                        Qt.PenCapStyle.RoundCap)
                        painter.setPen(node_pen)
                        pts = [QPointF(left + (float(ax) - first) * x_scale, y_origin + float(ay) * y_scale)
                               for ax, ay in zip(axs[mask], ays[mask])]
                        painter.drawPoints(QPolygonF(pts))

    def updatePaintNode(self, old_node, _data):
        from vwa.ui.quick_gpu_geom import make_vertex_color_node, upload_triangle_batches
        window = self.window()
        if window is None or not self.width() or not self.height():
            return old_node
        self._refresh_from_source()
        if window.rendererInterface().graphicsApi() == QSGRendererInterface.GraphicsApi.Software:
            node = old_node or window.createImageNode()
            scale = window.effectiveDevicePixelRatio()
            image = QImage(max(1, round(self.width() * scale)), max(1, round(self.height() * scale)),
                           QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            image.setDevicePixelRatio(scale)
            painter = QPainter(image)
            try:
                self._paint_software(painter)
            finally:
                painter.end()
            texture = window.createTextureFromImage(image)
            node.setOwnsTexture(False)
            node.setTexture(texture)
            self._texture = texture
            node.setRect(self.boundingRect())
        else:
            node = old_node
            if node is None:
                node = make_vertex_color_node()
                self._owned_children = [node]
            chunks = self._build_gpu_chunks(window.effectiveDevicePixelRatio())
            upload_triangle_batches(self._owned_children, chunks)
        self.painted.emit()
        return node


def local_anchor_preview(lane, index, seconds, cents):
    """Sample only the changed pieces plus one tangent neighbor per side."""
    import numpy as np
    from vwa.formats.edit_ir import SplineAnchor
    from vwa.formats.svp_curve_codec import evaluate_anchors
    clock, offset, mode, raw = lane
    if index < 0 or mode not in ('linear', 'cosine', 'cubic'):
        return []
    tick = round(clock.to_position(seconds) - offset)
    if index and tick <= raw[2*index-2] or 2*index+2 < len(raw) and tick >= raw[2*index+2]:
        return []
    knots = [SplineAnchor(str(i), tick if i == index else raw[2*i],
                          max(-1200, min(1200, cents)) if i == index else raw[2*i+1])
             for i in range(max(0, index-3), min(index+4, len(raw)//2))]
    left = knots[1 if index >= 3 else 0].time
    right = knots[-2 if index + 3 < len(raw)//2 else -1].time
    times = np.linspace(left, right, 49)
    return [[clock.to_seconds(offset + x), float(y)] for x, y in
            zip(times, evaluate_anchors(knots, times, mode=mode))]
