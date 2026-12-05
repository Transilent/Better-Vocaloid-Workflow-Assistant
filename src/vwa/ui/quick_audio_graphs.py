"""Native waveform, ruler and EQ response painting for Qt Quick."""
from bisect import bisect_right
from functools import cache
from math import ceil, floor, log10

from PySide6.QtCore import Property, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainterPath, QPen
from PySide6.QtQml import QJSValue, qmlRegisterType
from PySide6.QtQuick import QQuickPaintedItem


@cache
def register_audio_graphs():
    qmlRegisterType(ChorusWaveformItem, 'Vwa.AudioGraphs', 1, 0, 'ChorusWaveformItem')
    qmlRegisterType(MixdownWaveformItem, 'Vwa.AudioGraphs', 1, 0, 'MixdownWaveformItem')
    qmlRegisterType(PitchTimeGridItem, 'Vwa.AudioGraphs', 1, 0, 'PitchTimeGridItem')
    qmlRegisterType(EqResponseItem, 'Vwa.AudioGraphs', 1, 0, 'EqResponseItem')


class _AudioPaintItem(QQuickPaintedItem):
    viewportChanged = Signal()
    inkChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._viewport = (0., 1.)
        self._ink = QColor()

    @Property(QJSValue, notify=viewportChanged)
    def viewport(self):
        return QJSValue()

    @viewport.setter
    def viewport(self, value):
        viewport = tuple(value.toVariant())
        if viewport != self._viewport:
            self._viewport = viewport
            self.viewportChanged.emit()
            self.update()

    @Property(QColor, notify=inkChanged)
    def ink(self):
        return self._ink

    @ink.setter
    def ink(self, value):
        if value != self._ink:
            self._ink = value
            self.inkChanged.emit()
            self.update()


class ChorusWaveformItem(_AudioPaintItem):
    sourceChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._source = {}

    @Property(QJSValue, notify=sourceChanged)
    def source(self):
        return QJSValue()

    @source.setter
    def source(self, value):
        source = value.toVariant() or {}
        if source != self._source:
            self._source = source
            self.sourceChanged.emit()
            self.update()

    def paint(self, painter):
        source = self._source
        peaks = source.get('peaks')
        width, height = self.width(), self.height()
        first, span, *preview = self._viewport
        if not peaks or not source['duration'] or width <= 0 or span <= 0:
            return
        timing, takes, alternates = source['timing'], source['takes'], source['alternates']
        offset, duration = source['offset'], source['duration']
        rate = len(peaks) / duration
        step = 1.7 * span / width
        mid, scale = height / 2, height * .44
        path = QPainterPath()
        shift = preview[2] if preview else 0
        if not timing and not takes and not shift:
            start = max(0, ceil((offset - first) / step))
            end = min(ceil(width / 1.7), ceil((offset + duration - first) / step))
            for i in range(start, end):
                index = floor((first + i * step - offset) * rate)
                if 0 <= index < len(peaks):
                    amplitude = max(.35, min(1., peaks[index]) * scale)
                    path.moveTo(i * 1.7, mid - amplitude)
                    path.lineTo(i * 1.7, mid + amplitude)
        else:
            timing_index = 0
            for i in range(ceil(width / 1.7)):
                time = first + i * step
                slide = shift if shift and preview[0] <= time < preview[1] else 0
                while timing_index < len(timing) and timing[timing_index]['end'] <= time:
                    timing_index += 1
                if timing_index < len(timing) and timing[timing_index]['start'] <= time:
                    edit = timing[timing_index]
                    points = edit['points']
                    if points:
                        right = max(1, min(len(points) - 1, bisect_right(points, time, key=lambda point: point[0])))
                        a, b = points[right - 1], points[right]
                        time = a[1] + (b[1] - a[1]) * (time - a[0]) / (b[0] - a[0])
                    else:
                        time -= edit['shift']
                time -= slide
                take = next((row for row in takes if row['start'] <= time < row['end']), None)
                alternate = alternates.get(take['id']) if take else None
                samples, origin, sample_rate = peaks, offset, rate
                if alternate:
                    row, samples = alternate['row'], alternate['peaks']
                    origin = row['offset']
                    sample_rate = len(samples) / row['duration'] if row['duration'] else 0
                index = floor((time - origin) * sample_rate)
                if 0 <= index < len(samples):
                    amplitude = max(.35, min(1., samples[index]) * scale)
                    path.moveTo(i * 1.7, mid - amplitude)
                    path.lineTo(i * 1.7, mid + amplitude)
        painter.setPen(QPen(self._ink, 1))
        painter.drawPath(path)


class MixdownWaveformItem(_AudioPaintItem):
    segmentChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._segment = {}
        self._envelope = QPainterPath()

    @Property(QJSValue, notify=segmentChanged)
    def segment(self):
        return QJSValue()

    @segment.setter
    def segment(self, value):
        self._segment = value.toVariant() or {}
        self._make_envelope()
        self.segmentChanged.emit()
        self.update()

    def _make_envelope(self):
        samples = self._segment.get('peaks')
        path = QPainterPath()
        if samples:
            step = self._segment['step']
            count = len(samples) // 2
            path.moveTo(0, -samples[1])
            for i in range(count):
                path.lineTo((i + .5) * step, -samples[2 * i + 1])
            path.lineTo(count * step, -samples[-1])
            path.lineTo(count * step, -samples[-2])
            for i in range(count - 1, -1, -1):
                path.lineTo((i + .5) * step, -samples[2 * i])
            path.lineTo(0, -samples[0])
            path.closeSubpath()
        self._envelope = path

    def paint(self, painter):
        if self._envelope.isEmpty() or len(self._viewport) != 4:
            return
        start, span, shift, end = self._viewport
        width, height = self.width(), self.height()
        scale = width / span
        extent = min(width, (end + shift - start) * scale)
        if extent <= 0:
            return
        painter.setClipRect(QRectF(0, 0, extent, height))
        painter.translate((self._segment['start'] + shift - start) * scale, height / 2)
        painter.scale(scale, height * .42 / 32767)
        painter.fillPath(self._envelope, QBrush(self._ink))


class PitchTimeGridItem(_AudioPaintItem):
    styleChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._style = ()

    @Property(QJSValue, notify=styleChanged)
    def style(self):
        return QJSValue()

    @style.setter
    def style(self, value):
        sub, beat, bar, background, line, muted, family, ruler = value.toVariant()
        font = QFont(family)
        font.setPixelSize(12)
        self._style = tuple(QColor(color) for color in (sub, beat, bar, background, line, muted)) + (font, ruler)
        self.styleChanged.emit()
        self.update()

    def paint(self, painter):
        if not self._style or len(self._viewport) != 7:
            return
        first, span, inset, right, origin, bpm, division = self._viewport
        plot_width = max(1, right - inset)
        span = max(.001, span)
        desired = span * 82 / plot_width
        unit = 10 ** floor(log10(desired))
        ratio = desired / unit
        if bpm > 0:
            major = 240 / bpm
            divisions = max(8, division)
        else:
            major = next((step for step in (1, 2, 5) if ratio <= step), 10) * unit
            divisions, origin = 4, 0
        minor = major / divisions
        left = ceil((first - origin) / minor)
        if bpm > 0:
            left = max(0, left)
        last = floor((first + span - origin) / minor)
        stride = divisions if minor * plot_width / span < 2 else 1
        height = self.height()
        colors = self._style[:3]
        background, line, muted, font, ruler = self._style[3:]
        if ruler:
            painter.fillRect(QRectF(0, 0, right, height), background)
            painter.fillRect(QRectF(0, height - 1, right, 1), line)
            painter.setFont(font)
        label_end = inset
        decimals = max(0, min(3, -floor(log10(major))))
        for i in range(ceil(left / stride) * stride, last + 1, stride):
            time = origin + i * minor
            x = round(inset + (time - first) * plot_width / span)
            if not inset <= x < right:
                continue
            level = 2 if i % divisions == 0 else int(i % (divisions / 4 if bpm > 0 else 2) == 0)
            tick = (3, 5, 8)[level] if ruler else height
            painter.fillRect(QRectF(x, height - tick, 1, tick), colors[level])
            if ruler and level == 2 and x >= label_end:
                label = str(i // divisions + 1) if bpm > 0 else f'{time:.{decimals}f}s'
                label_width = painter.fontMetrics().horizontalAdvance(label)
                if x + 5 + label_width <= right:
                    painter.setPen(muted)
                    painter.drawText(QRectF(x + 5, 0, label_width + 1, height),
                                     Qt.AlignmentFlag.AlignVCenter, label)
                    label_end = x + 17 + label_width


class EqResponseItem(_AudioPaintItem):
    pointsChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._points = []
        self.setAntialiasing(True)

    @Property(QJSValue, notify=pointsChanged)
    def points(self):
        return QJSValue()

    @points.setter
    def points(self, value):
        self._points = [(point['x'], point['y']) for point in value.toVariant() or []]
        self.pointsChanged.emit()
        self.update()

    def paint(self, painter):
        if len(self._points) < 2 or len(self._viewport) != 5:
            return
        left, top, width, height, stroke = self._viewport
        path = QPainterPath()
        for index, (unit, gain) in enumerate(self._points):
            x = left + unit * width
            y = top + (18 - max(-18, min(18, gain))) * height / 36
            if index == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        pen = QPen(self._ink, stroke)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawPath(path)
        zero = top + height / 2
        path.lineTo(left + self._points[-1][0] * width, zero)
        path.lineTo(left + self._points[0][0] * width, zero)
        path.closeSubpath()
        fill = QColor(self._ink)
        fill.setAlphaF(.10)
        painter.fillPath(path, QBrush(fill))
