"""Scene-graph score rendering and cached tuning pitch paths."""

from ctypes import memmove
from functools import cache, lru_cache
import math
from struct import Struct

from PySide6.QtCore import Property, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPolygonF, QTextLayout, QTransform,
)
from PySide6.QtQml import QJSValue, qmlRegisterType
from PySide6.QtQuick import (
    QQuickItem, QQuickPaintedItem, QSGGeometry, QSGGeometryNode, QSGNode, QSGRendererInterface, QSGVertexColorMaterial,
)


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


def _color(value, opacity=1.0):
    color = QColor(value)
    color.setAlphaF(color.alphaF() * opacity)
    return color


# QSGGeometry.ColoredPoint2D stores two floats and four premultiplied color bytes.
_VERTEX = Struct('=ffBBBB')


@lru_cache(maxsize=1024)
def _text_layout(value, font, width):
    layout = QTextLayout(value, font)
    layout.setCacheEnabled(True)
    layout.beginLayout()
    line = layout.createLine()
    line.setLineWidth(width)
    layout.endLayout()
    return layout


@lru_cache(maxsize=256)
def _vertex_color(rgba):
    alpha = rgba >> 24
    return tuple(((rgba >> shift) & 255) * alpha // 255 for shift in (16, 8, 0)) + (alpha,)


class _ScoreBatch:
    """Record colored rectangles and text for Qt Quick's hardware renderer."""

    def __init__(self):
        self.vertices = bytearray()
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
        if self._clip is not None:
            rect = rect.intersected(self._clip)
        if rect.isEmpty():
            return
        rgba = _vertex_color((color if isinstance(color, QColor) else QColor(color)).rgba())
        x, y, w, h = rect.getRect()
        left_top = _VERTEX.pack(x, y, *rgba)
        right_top = _VERTEX.pack(x + w, y, *rgba)
        left_bottom = _VERTEX.pack(x, y + h, *rgba)
        right_bottom = _VERTEX.pack(x + w, y + h, *rgba)
        self.vertices.extend(left_top + right_top + left_bottom + left_bottom + right_top + right_bottom)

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
_SCENE_KEYS = (
    'geometry', 'marks', 'selections', 'notes', 'lanes', 'laneFooter',
    'regions', 'pitchLabel', 'font',
)
_COLORED_POINT_ATTRS = None


def _colored_point_attrs():
    global _COLORED_POINT_ATTRS
    if _COLORED_POINT_ATTRS is None:
        _COLORED_POINT_ATTRS = QSGGeometry.defaultAttributes_ColoredPoint2D()
    return _COLORED_POINT_ATTRS


class TuningScorePaintItem(QQuickItem):
    """Paint a snapshot submitted by QML, sharing its note hit rectangles."""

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
                attributes = _colored_point_attrs()
                geometry = QSGGeometry(attributes, 0)
                geometry.setDrawingMode(QSGGeometry.DrawingMode.DrawTriangles)
                geometry.setVertexDataPattern(QSGGeometry.DataPattern.StreamPattern)
                material = QSGVertexColorMaterial()
                rects = QSGGeometryNode()
                rects.setFlag(QSGNode.Flag.OwnedByParent, False)
                rects.setFlag(QSGNode.Flag.OwnsGeometry)
                rects.setFlag(QSGNode.Flag.OwnsMaterial)
                rects.setGeometry(geometry)
                rects.setMaterial(material)
                node.appendChildNode(rects)
                self._owned_children = [rects]
            rects = node.firstChild()
            geometry = rects.geometry()
            batch = _ScoreBatch()
            self._draw(batch)
            count = len(batch.vertices) // _VERTEX.size
            geometry.allocate(count)
            if count:
                memmove(int(geometry.vertexData()), bytes(batch.vertices), len(batch.vertices))
            geometry.markVertexDataDirty()
            rects.markDirty(QSGNode.DirtyStateBit.DirtyGeometry)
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
            painter.fillRect(QRectF(0, round(y), right, 1), colors['gridSub' if name else 'gridBar'])
            baseline = y + row_height / 2
            if left >= 24 and top + 7 <= baseline <= bottom - 7 and (not name or row_height >= 16):
                painter.setFont(plain if name else bold)
                self._text(painter, colors['text'], f'{labels[name]}{pitch // 12 - 1}', 7, baseline)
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
                end = x + 5 + QFontMetricsF(plain).horizontalAdvance(label)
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
        metrics = QFontMetricsF(painter.font())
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


class TuningCurvePaintItem(QQuickPaintedItem):
    """Store paths in score coordinates and project them with one painter transform."""

    painted = Signal()
    layersChanged = Signal()
    projectionChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layers = []
        self._projection = []
        self.setAntialiasing(True)

    @Property(QJSValue, notify=layersChanged)
    def layers(self):
        return QJSValue()

    @layers.setter
    def layers(self, value):
        self._layers = []
        for layer in value.toVariant() or []:
            if 'highlight' in layer:
                self._layers.append((layer['highlight'], _color(layer['color'], .09)))
                continue
            ink = _color(layer['color'])
            width = layer['width']
            pen = QPen(ink, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            pen.setCosmetic(True)
            if layer.get('dash'):
                pen.setDashPattern([length / width for length in layer['dash']])
            halo = None
            if layer.get('halo'):
                halo = QPen(pen)
                halo.setColor(_color(layer['halo']))
                halo.setWidthF(layer['haloWidth'])
            nodes = QPen(pen)
            nodes.setWidthF(layer.get('nodeWidth', 0))
            curves = []
            anchors = []
            for row in layer['rows']:
                path = QPainterPath()
                connected = False
                factor, offset = row.get('factor', 1), row.get('offset', 0)
                show_nodes = row.get('nodes', False)
                for point in row['points']:
                    if point is None:
                        connected = False
                        continue
                    x, raw = point
                    y = raw * factor + offset
                    if show_nodes:
                        anchors.append(QPointF(x, y))
                    if connected:
                        path.lineTo(x, y)
                    else:
                        path.moveTo(x, y)
                    connected = True
                if not path.isEmpty():
                    curves.append((path, path.controlPointRect()))
            self._layers.append((curves, pen, halo, QPolygonF(anchors), nodes))
        self.layersChanged.emit()
        self.update()

    @Property(QJSValue, notify=projectionChanged)
    def projection(self):
        return QJSValue()

    @projection.setter
    def projection(self, value):
        self._projection = value.toVariant() or []
        self.projectionChanged.emit()
        self.update()

    def paint(self, painter):
        if not self._projection:
            return
        first, span, left, width, y_origin, y_scale = self._projection
        if width <= 0 or span <= 0 or not y_scale:
            return
        painter.setClipRect(QRectF(left, 0, width, self.height()))
        x_scale = width / span
        painter.setWorldTransform(QTransform(x_scale, 0, 0, y_scale, left - first * x_scale, y_origin), True)
        margin = 5 / x_scale
        low, high = sorted((-y_origin / y_scale, (self.height() - y_origin) / y_scale))
        y_margin = 5 / abs(y_scale)
        for layer in self._layers:
            if len(layer) == 2:
                (start, end), color = layer
                painter.fillRect(QRectF(start, low, end - start, high - low), color)
                continue
            curves, pen, halo, anchors, node_pen = layer
            for path, bounds in curves:
                if (bounds.right() < first - margin or bounds.left() > first + span + margin
                        or bounds.bottom() < low - y_margin or bounds.top() > high + y_margin):
                    continue
                if halo is not None:
                    painter.setPen(halo)
                    painter.drawPath(path)
                painter.setPen(pen)
                painter.drawPath(path)
            if not anchors.isEmpty():
                painter.setPen(node_pen)
                painter.drawPoints(anchors)
        self.painted.emit()
