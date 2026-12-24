"""GPU SceneGraph waveform, ruler and EQ response rendering for Qt Quick."""
from __future__ import annotations

from bisect import bisect_right
from functools import cache, lru_cache
from typing import TYPE_CHECKING
from math import ceil, floor, log10

from PySide6.QtCore import Property, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QTextLayout
from PySide6.QtQml import QJSValue, qmlRegisterType
from PySide6.QtQuick import QQuickItem, QSGNode, QSGRendererInterface

if TYPE_CHECKING:
    import numpy as np


@cache
def register_audio_graphs():
    qmlRegisterType(ChorusWaveformItem, 'Vwa.AudioGraphs', 1, 0, 'ChorusWaveformItem')
    qmlRegisterType(MixdownWaveformItem, 'Vwa.AudioGraphs', 1, 0, 'MixdownWaveformItem')
    qmlRegisterType(PitchTimeGridItem, 'Vwa.AudioGraphs', 1, 0, 'PitchTimeGridItem')
    qmlRegisterType(EqResponseItem, 'Vwa.AudioGraphs', 1, 0, 'EqResponseItem')
    for uri in ('Vwa.AudioGraphs', 'Vwa.Audio'):
        qmlRegisterType(MixdownSpectrumItem, uri, 1, 0, 'MixdownSpectrumItem')
        qmlRegisterType(ChorusGainWaveformItem, uri, 1, 0, 'ChorusGainWaveformItem')
        qmlRegisterType(ChorusGainCurveItem, uri, 1, 0, 'ChorusGainCurveItem')


@lru_cache(maxsize=256)
def _ruler_text_layout(text: str, family: str, size: int) -> tuple[QTextLayout, float, float]:
    font = QFont(family)
    font.setPixelSize(size)
    metrics = QFontMetricsF(font)
    width = metrics.horizontalAdvance(text) + 2.0
    height = metrics.height()
    layout = QTextLayout(text, font)
    layout.setCacheEnabled(True)
    layout.beginLayout()
    line = layout.createLine()
    line.setLineWidth(width)
    layout.endLayout()
    return layout, width, height


class _AudioGraphItem(QQuickItem):
    viewportChanged = Signal()
    inkChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._viewport = (0., 1.)
        self._ink = QColor()
        self._texture = None
        self._owned_children = []
        self.setFlag(QQuickItem.Flag.ItemHasContents)
        self.setClip(True)

    @Property(QJSValue, notify=viewportChanged)
    def viewport(self):
        return QJSValue()

    @viewport.setter
    def viewport(self, value):
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        viewport = tuple(raw or ())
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

    def releaseResources(self):
        self._texture = None
        self._owned_children = []

    def _build_chunks(self, dpr: float) -> list[np.ndarray]:
        import numpy as np
        return []

    def _paint_software(self, painter: QPainter):
        pass

    def updatePaintNode(self, old_node, _data):
        from vwa.ui.quick_gpu_geom import make_vertex_color_node, upload_triangle_batches
        window = self.window()
        if window is None or not self.width() or not self.height():
            return old_node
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
            return node
        node = old_node
        if node is None:
            node = make_vertex_color_node()
            self._owned_children = [node]
        upload_triangle_batches(self._owned_children, self._build_chunks(window.effectiveDevicePixelRatio()))
        return node


def _graph_property(kind, name, signal):
    """Expose a rendering parameter and invalidate the scene graph on assignment."""
    def get(item):
        return getattr(item, '_' + name)

    def set_value(item, value):
        setattr(item, '_' + name, value)
        signal.__get__(item, type(item)).emit()
        item.update()

    return Property(kind, get, set_value, notify=signal)


def _curve_path(xs, ys):
    path = QPainterPath()
    for index, (x, y) in enumerate(zip(xs.tolist(), ys.tolist())):
        if index == 0:
            path.moveTo(x, y)
        else:
            path.lineTo(x, y)
    return path


class MixdownSpectrumItem(_AudioGraphItem):
    """Realtime dBFS spectrum, with identical projections on RHI and software."""

    spectrumChanged = Signal()
    styleChanged = Signal()
    minFreq = _graph_property(float, 'minFreq', styleChanged)
    maxFreq = _graph_property(float, 'maxFreq', styleChanged)
    floorDb = _graph_property(float, 'floorDb', styleChanged)
    beforeInk = _graph_property(QColor, 'beforeInk', styleChanged)
    afterInk = _graph_property(QColor, 'afterInk', styleChanged)
    fillAlpha = _graph_property(float, 'fillAlpha', styleChanged)
    lineWidth = _graph_property(float, 'lineWidth', styleChanged)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._spectrum = {}
        self._minFreq, self._maxFreq, self._floorDb = 20., 20000., -96.
        self._beforeInk, self._afterInk = QColor('#e7b671'), QColor('#63d5d9')
        self._fillAlpha, self._lineWidth = .12, 1.85

    @Property(QJSValue, notify=spectrumChanged)
    def spectrum(self):
        return QJSValue()

    @spectrum.setter
    def spectrum(self, value):
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        self._spectrum = raw or {}
        self.spectrumChanged.emit()
        self.update()

    def _screen_curve(self, name):
        from vwa.ui.quick_gpu_geom import decimate_screen_curve
        import numpy as np
        width, height = float(self.width()), float(self.height())
        limits = (self._minFreq, self._maxFreq, self._floorDb, width, height)
        if (not np.isfinite(limits).all() or self._minFreq <= 0
                or self._maxFreq <= self._minFreq or self._floorDb >= 0 or min(width, height) <= 0):
            return None
        freqs = np.asarray(self._spectrum.get('freqs', []), dtype=np.float64).reshape(-1)
        levels = np.asarray(self._spectrum.get(name, []), dtype=np.float64).reshape(-1)
        count = min(len(freqs), len(levels))
        freqs, levels = freqs[:count], levels[:count]
        valid = (np.isfinite(freqs) & np.isfinite(levels)
                 & (freqs >= self._minFreq) & (freqs <= self._maxFreq))
        freqs, levels = freqs[valid], levels[valid]
        if len(freqs) < 2 or freqs[-1] <= freqs[0] or not (levels > self._floorDb).any():
            return None
        xs = (np.log(freqs / self._minFreq) * (width / np.log(self._maxFreq / self._minFreq))).astype(np.float32)
        ys = (np.clip(levels / self._floorDb, 0., 1.) * height).astype(np.float32)
        return decimate_screen_curve(xs, ys, max(256, int(width)))

    def _curves(self):
        scale = self._lineWidth / 1.85
        # Match Canvas compositing: after stroke, after fill, then dashed before.
        for name, ink, opacity, stroke, dash in (
            ('after', self._afterInk, .93, max(1., self._lineWidth), ()),
            ('before', self._beforeInk, .86, max(1., 1.2 * scale), (3.5 * scale, 3. * scale)),
        ):
            curve = self._screen_curve(name)
            if curve is not None:
                yield name, curve, ink, opacity, stroke, dash

    def _build_chunks(self, dpr):
        from vwa.ui.quick_gpu_geom import color_rgba, extrude_aa_ribbon, extrude_area_fill
        chunks = []
        for name, (xs, ys), ink, opacity, stroke, dash in self._curves():
            chunks.append(extrude_aa_ribbon(xs, ys, stroke, color_rgba(ink, opacity),
                                           feather=max(.65, 1. / max(1., dpr)), dash=dash))
            if name == 'after':
                chunks.append(extrude_area_fill(xs, ys, self.height(), color_rgba(ink, self._fillAlpha)))
        return chunks

    def _paint_software(self, painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for name, (xs, ys), ink, opacity, stroke, dash in self._curves():
            path = _curve_path(xs, ys)
            pen = QPen(ink, stroke)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            if dash:
                # QPen dash lengths are measured in pen widths; Canvas uses pixels.
                pen.setDashPattern([value / stroke for value in dash])
            painter.setOpacity(opacity)
            painter.setPen(pen)
            painter.drawPath(path)
            if name == 'after':
                path.lineTo(float(xs[-1]), self.height())
                path.lineTo(float(xs[0]), self.height())
                path.closeSubpath()
                painter.setOpacity(self._fillAlpha)
                painter.fillPath(path, ink)
        painter.setOpacity(1.)


class ChorusWaveformItem(_AudioGraphItem):
    sourceChanged = Signal()

    def __init__(self, parent=None):
        import numpy as np
        super().__init__(parent)
        self._source = {}
        self._peaks_arr = np.empty(0, dtype=np.float32)

    @Property(QJSValue, notify=sourceChanged)
    def source(self):
        return QJSValue()

    @source.setter
    def source(self, value):
        import numpy as np
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        source = raw or {}
        if source != self._source:
            self._source = source
            peaks = source.get('peaks')
            self._peaks_arr = np.asarray(peaks, dtype=np.float32) if peaks else np.empty(0, dtype=np.float32)
            self.sourceChanged.emit()
            self.update()

    def _sample_bars(self):
        import numpy as np
        source = self._source
        peaks = self._peaks_arr
        width, height = float(self.width()), float(self.height())
        if len(self._viewport) < 2 or not len(peaks) or not source.get('duration') or width <= 0:
            return None
        first, span, *preview = self._viewport
        if span <= 0:
            return None
        timing, takes, alternates = source['timing'], source['takes'], source['alternates']
        offset, duration = float(source['offset']), float(source['duration'])
        rate = len(peaks) / duration
        step = 1.7 * span / width
        mid, scale = height * 0.5, height * 0.44
        shift = preview[2] if len(preview) >= 3 else 0
        if not timing and not takes and not shift:
            start = max(0, ceil((offset - first) / step))
            end = min(ceil(width / 1.7), ceil((offset + duration - first) / step))
            if end <= start:
                return None
            idx_cols = np.arange(start, end, dtype=np.float32)
            sample_idx = np.floor((first + idx_cols * step - offset) * rate).astype(np.int64)
            valid = (sample_idx >= 0) & (sample_idx < len(peaks))
            if not valid.any():
                return None
            xs = idx_cols[valid] * np.float32(1.7)
            amps = np.maximum(np.float32(0.35), np.minimum(np.float32(1.0), peaks[sample_idx[valid]]) * np.float32(scale))
            return xs, mid - amps, mid + amps

        xs_list, top_list, bot_list = [], [], []
        timing_index = 0
        count = ceil(width / 1.7)
        for i in range(count):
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
                amplitude = max(.35, min(1., float(samples[index])) * scale)
                xs_list.append(i * 1.7)
                top_list.append(mid - amplitude)
                bot_list.append(mid + amplitude)
        if not xs_list:
            return None
        return (np.asarray(xs_list, dtype=np.float32),
                np.asarray(top_list, dtype=np.float32),
                np.asarray(bot_list, dtype=np.float32))

    def _build_chunks(self, dpr: float) -> list[np.ndarray]:
        from vwa.ui.quick_gpu_geom import color_rgba, extrude_vertical_bars
        import numpy as np
        bars = self._sample_bars()
        if bars is None:
            return []
        xs, y_top, y_bot = bars
        return [extrude_vertical_bars(xs, y_top, y_bot, 0.55, color_rgba(self._ink))]

    def _paint_software(self, painter: QPainter):
        bars = self._sample_bars()
        if bars is None:
            return
        xs, y_top, y_bot = bars
        path = QPainterPath()
        for x, yt, yb in zip(xs.tolist(), y_top.tolist(), y_bot.tolist()):
            path.moveTo(x, yt)
            path.lineTo(x, yb)
        painter.setPen(QPen(self._ink, 1))
        painter.drawPath(path)


class ChorusGainWaveformItem(ChorusWaveformItem):
    """Screen-bounded gain waveform with destination-to-source timing projection."""

    def _sample_bars(self):
        import numpy as np
        if len(self._viewport) != 2 or self.width() <= 0 or self.height() <= 0:
            return None
        first, span = self._viewport
        duration = float(self._source.get('duration') or 1.)
        offset = float(self._source.get('offset') or 0.)
        if not np.isfinite([first, span, duration, offset]).all() or span <= 0 or duration <= 0:
            return None
        xs = np.arange(0., self.width(), 2., dtype=np.float32)
        times = first + xs.astype(np.float64) * span / self.width()
        mapped = times.copy()
        for edit in self._source.get('timing', []):
            mask = (times >= edit['start']) & (times < edit['end'])
            points = edit.get('points', [])
            if len(points) >= 2:
                points = np.asarray(points, dtype=np.float64)
                if not np.isfinite(points).all() or np.any(np.diff(points[:, 0]) <= 0):
                    continue
                # Extrapolate at the end segments exactly as Wave.sourceTime does.
                right = np.clip(np.searchsorted(points[:, 0], times[mask], side='right'), 1, len(points) - 1)
                a, b = points[right - 1], points[right]
                mapped[mask] = a[:, 1] + (b[:, 1] - a[:, 1]) * (times[mask] - a[:, 0]) / (b[:, 0] - a[:, 0])
            else:
                mapped[mask] -= float(edit.get('shift', 0.))
        amplitudes = np.full(len(xs), .001, dtype=np.float32)
        finite = np.isfinite(mapped)
        indices = np.floor((np.where(finite, mapped, offset) - offset) / duration * len(self._peaks_arr)).astype(np.int64)
        valid = finite & (indices >= 0) & (indices < len(self._peaks_arr))
        amplitudes[valid] = np.abs(np.nan_to_num(self._peaks_arr[indices[valid]], nan=0., posinf=0., neginf=0.))
        center, scale = self.height() * .53, self.height() * .32
        return xs, center - amplitudes * scale, center + amplitudes * scale

    def _build_chunks(self, dpr):
        from vwa.ui.quick_gpu_geom import color_rgba, extrude_vertical_bars
        bars = self._sample_bars()
        if bars is None:
            return []
        return [extrude_vertical_bars(*bars, .5, color_rgba(self._ink))]


class ChorusGainCurveItem(_AudioGraphItem):
    """Committed and live gain strokes, projected only within the visible time span."""

    sourceChanged = Signal()
    strokeInkChanged = Signal()
    strokeInk = _graph_property(QColor, 'strokeInk', strokeInkChanged)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._segments = []
        self._strokeInk = QColor('#5cebdd')

    @Property(QJSValue, notify=sourceChanged)
    def source(self):
        return QJSValue()

    @source.setter
    def source(self, value):
        from vwa.ui.quick_gpu_geom import split_curve_points
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        source = raw or {}
        segments = []
        for row in source.get('rows', []):
            points = row.get('points') or [[row['start'], row['gain']], [row['end'], row['gain']]]
            segments.extend((False, segment) for segment in split_curve_points(points))
        stroke = [[point['time'], point['db']] for point in source.get('stroke', [])]
        segments.extend((True, segment) for segment in split_curve_points(stroke))
        self._segments = segments
        self.sourceChanged.emit()
        self.update()

    def _screen_curves(self):
        from vwa.ui.quick_gpu_geom import decimate_screen_curve, slice_visible_segment
        import numpy as np
        if len(self._viewport) != 2:
            return
        first, span = self._viewport
        width, height = float(self.width()), float(self.height())
        if not np.isfinite([first, span, width, height]).all() or min(span, width, height) <= 0:
            return
        for live, (xs, ys, *_bounds) in self._segments:
            # Live pen strokes can reverse direction, so binary slicing is unsafe.
            if not live:
                xs, ys = slice_visible_segment(xs, ys, first, first + span)
            if len(xs) < 2:
                continue
            sx = ((xs - first) * (width / span)).astype(np.float32)
            sy = (height * (.53 - ys / 44.)).astype(np.float32)
            sx, sy = decimate_screen_curve(sx, sy, max(256, int(width)))
            yield sx, sy, self._strokeInk if live else self._ink

    def _build_chunks(self, dpr):
        from vwa.ui.quick_gpu_geom import color_rgba, extrude_aa_ribbon
        return [extrude_aa_ribbon(xs, ys, 2., color_rgba(ink), feather=max(.65, 1. / max(1., dpr)))
                for xs, ys, ink in self._screen_curves()]

    def _paint_software(self, painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for xs, ys, ink in self._screen_curves():
            pen = QPen(ink, 2.)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawPath(_curve_path(xs, ys))


class MixdownWaveformItem(_AudioGraphItem):
    segmentChanged = Signal()

    def __init__(self, parent=None):
        import numpy as np
        super().__init__(parent)
        self._segment = {}
        self._lo = np.empty(0, dtype=np.float32)
        self._hi = np.empty(0, dtype=np.float32)

    @Property(QJSValue, notify=segmentChanged)
    def segment(self):
        return QJSValue()

    @segment.setter
    def segment(self, value):
        import numpy as np
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        self._segment = raw or {}
        samples = self._segment.get('peaks')
        if samples and len(samples) >= 2:
            arr = np.asarray(samples, dtype=np.float32)
            count = len(arr) // 2
            self._lo = arr[0:count * 2:2]
            self._hi = arr[1:count * 2:2]
        else:
            self._lo = self._hi = np.empty(0, dtype=np.float32)
        self.segmentChanged.emit()
        self.update()

    def _visible_envelope(self):
        import numpy as np
        count = len(self._lo)
        if not count or len(self._viewport) != 4:
            return None
        start, span, shift, end = self._viewport
        width, height = float(self.width()), float(self.height())
        if width <= 0 or height <= 0 or span <= 0:
            return None
        scale = width / span
        extent = min(width, (end + shift - start) * scale)
        if extent <= 0:
            return None
        step = float(self._segment['step'])
        seg_start = float(self._segment['start']) + shift
        # Visible sample index range in [0, count]
        t_left = max(0.0, start - seg_start)
        t_right = min(count * step, start + extent / scale - seg_start)
        i0 = max(0, int(floor(t_left / step)))
        i1 = min(count, int(ceil(t_right / step)) + 1)
        if i1 <= i0:
            return None
        lo = self._lo[i0:i1]
        hi = self._hi[i0:i1]
        n = len(lo)
        max_cols = max(128, int(ceil(extent)))
        if n > max_cols * 2:
            stride = max(2, n // max_cols)
            groups = n // stride
            usable = groups * stride
            lo = lo[:usable].reshape(groups, stride).min(axis=1)
            hi = hi[:usable].reshape(groups, stride).max(axis=1)
            xs = ((seg_start + (i0 + (np.arange(groups, dtype=np.float32) + 0.5) * stride) * step) - start) * scale
            bar_hw = max(0.55, stride * step * scale * 0.52)
        else:
            xs = ((seg_start + (np.arange(i0, i1, dtype=np.float32) + 0.5) * step) - start) * scale
            bar_hw = max(0.55, step * scale * 0.52)
        mid = height * 0.5
        y_scale = height * 0.42 / 32767.0
        y_top = mid - hi * np.float32(y_scale)
        y_bot = mid - lo * np.float32(y_scale)
        # Ensure minimum 1px visibility on quiet regions
        thin = (y_bot - y_top) < 1.0
        if thin.any():
            center = (y_top + y_bot) * 0.5
            y_top = np.where(thin, center - 0.5, y_top)
            y_bot = np.where(thin, center + 0.5, y_bot)
        return xs, y_top, y_bot, bar_hw, extent

    def _build_chunks(self, dpr: float) -> list[np.ndarray]:
        from vwa.ui.quick_gpu_geom import color_rgba, extrude_vertical_bars
        import numpy as np
        env = self._visible_envelope()
        if env is None:
            return []
        xs, y_top, y_bot, bar_hw, _extent = env
        return [extrude_vertical_bars(xs, y_top, y_bot, bar_hw, color_rgba(self._ink))]

    def _paint_software(self, painter: QPainter):
        env = self._visible_envelope()
        if env is None:
            return
        xs, y_top, y_bot, bar_hw, extent = env
        painter.setClipRect(QRectF(0, 0, extent, self.height()))
        brush = QBrush(self._ink)
        for x, yt, yb in zip(xs.tolist(), y_top.tolist(), y_bot.tolist()):
            painter.fillRect(QRectF(x - bar_hw, yt, bar_hw * 2.0, max(1.0, yb - yt)), brush)


class PitchTimeGridItem(_AudioGraphItem):
    styleChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._style = ()
        self._family = ''

    @Property(QJSValue, notify=styleChanged)
    def style(self):
        return QJSValue()

    @style.setter
    def style(self, value):
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        sub, beat, bar, background, line, muted, family, ruler = raw
        font = QFont(family)
        font.setPixelSize(12)
        self._family = str(family or '')
        self._style = tuple(QColor(color) for color in (sub, beat, bar, background, line, muted)) + (font, bool(ruler))
        self.styleChanged.emit()
        self.update()

    def _compute_grid(self):
        from vwa.ui.quick_gpu_geom import RectBatch, color_rgba
        if not self._style or len(self._viewport) != 7:
            return None
        first, span, inset, right, origin, bpm, division = self._viewport
        plot_width = max(1., float(right) - float(inset))
        span = max(.001, float(span))
        desired = span * 82 / plot_width
        unit = 10 ** floor(log10(desired))
        ratio = desired / unit
        if bpm > 0:
            major = 240 / bpm
            divisions = max(8, int(division))
        else:
            major = next((step for step in (1, 2, 5) if ratio <= step), 10) * unit
            divisions, origin = 4, 0
        minor = major / divisions
        left = ceil((first - origin) / minor)
        if bpm > 0:
            left = max(0, left)
        last = floor((first + span - origin) / minor)
        stride = divisions if minor * plot_width / span < 2 else 1
        height = float(self.height())
        colors = self._style[:3]
        background, line, muted, font, ruler = self._style[3:]
        rects = RectBatch()
        labels: list[tuple[float, float, QTextLayout]] = []
        if ruler:
            rects.add(0.0, 0.0, float(right), height, color_rgba(background))
            rects.add(0.0, height - 1.0, float(right), 1.0, color_rgba(line))
        color_rgbas = tuple(color_rgba(c) for c in colors)
        label_end = float(inset)
        decimals = max(0, min(3, -floor(log10(major))))
        for i in range(ceil(left / stride) * stride, last + 1, stride):
            t = origin + i * minor
            x = round(inset + (t - first) * plot_width / span)
            if not inset <= x < right:
                continue
            level = 2 if i % divisions == 0 else int(i % (divisions / 4 if bpm > 0 else 2) == 0)
            tick = (3, 5, 8)[level] if ruler else height
            rects.add(float(x), height - tick, 1.0, float(tick), color_rgbas[level])
            if ruler and level == 2 and x >= label_end:
                text = str(i // divisions + 1) if bpm > 0 else f'{t:.{decimals}f}s'
                layout, label_w, label_h = _ruler_text_layout(text, self._family, 12)
                if x + 5 + label_w <= right:
                    labels.append((float(x + 5), (height - label_h) * 0.5, layout))
                    label_end = x + 17 + label_w
        return rects, labels, muted, font, ruler

    def updatePaintNode(self, old_node, _data):
        from vwa.ui.quick_gpu_geom import make_vertex_color_node, upload_vertex_chunks
        window = self.window()
        if window is None or not self.width() or not self.height():
            return old_node
        if window.rendererInterface().graphicsApi() == QSGRendererInterface.GraphicsApi.Software:
            return super().updatePaintNode(old_node, _data)
        node = old_node or QSGNode()
        if old_node is None:
            rects_node = make_vertex_color_node()
            text_node = window.createTextNode()
            text_node.setFlag(QSGNode.Flag.OwnedByParent, False)
            node.appendChildNode(rects_node)
            node.appendChildNode(text_node)
            self._owned_children = [rects_node, text_node]
        rects_node = node.firstChild()
        text_node = rects_node.nextSibling()
        grid = self._compute_grid()
        if grid is None:
            upload_vertex_chunks(rects_node, [])
            text_node.clear()
            return node
        rects, labels, muted, _font, _ruler = grid
        upload_vertex_chunks(rects_node, [rects.build()])
        text_node.clear()
        if labels:
            text_node.setColor(muted)
            for lx, ly, layout in labels:
                text_node.addTextLayout(QPointF(lx, ly), layout)
        return node

    def _paint_software(self, painter: QPainter):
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


class EqResponseItem(_AudioGraphItem):
    pointsChanged = Signal()

    def __init__(self, parent=None):
        import numpy as np
        super().__init__(parent)
        self._ux = np.empty(0, dtype=np.float32)
        self._gy = np.empty(0, dtype=np.float32)

    @Property(QJSValue, notify=pointsChanged)
    def points(self):
        return QJSValue()

    @points.setter
    def points(self, value):
        import numpy as np
        raw = value.toVariant() if hasattr(value, 'toVariant') else value
        pts = raw or ()
        if pts:
            self._ux = np.asarray([point['x'] for point in pts], dtype=np.float32)
            self._gy = np.asarray([point['y'] for point in pts], dtype=np.float32)
        else:
            self._ux = self._gy = np.empty(0, dtype=np.float32)
        self.pointsChanged.emit()
        self.update()

    def _build_chunks(self, dpr: float) -> list[np.ndarray]:
        from vwa.ui.quick_gpu_geom import color_rgba, decimate_screen_curve, extrude_aa_ribbon, extrude_area_fill
        import numpy as np
        if len(self._ux) < 2 or len(self._viewport) != 5:
            return []
        left, top, width, height, stroke = self._viewport
        if width <= 0 or height <= 0:
            return []
        sx = np.float32(left) + self._ux * np.float32(width)
        clamped = np.clip(self._gy, np.float32(-18.0), np.float32(18.0))
        sy = np.float32(top) + (np.float32(18.0) - clamped) * np.float32(height / 36.0)
        sx, sy = decimate_screen_curve(sx, sy, max(256, int(width)))
        zero = float(top) + float(height) * 0.5
        feather = max(0.65, 1.0 / max(1.0, dpr))
        return [
            extrude_area_fill(sx, sy, zero, color_rgba(self._ink, 0.10)),
            extrude_aa_ribbon(sx, sy, float(stroke), color_rgba(self._ink), feather=feather),
        ]

    def _paint_software(self, painter: QPainter):
        if len(self._ux) < 2 or len(self._viewport) != 5:
            return
        left, top, width, height, stroke = self._viewport
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        for index, (unit, gain) in enumerate(zip(self._ux.tolist(), self._gy.tolist())):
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
        path.lineTo(left + float(self._ux[-1]) * width, zero)
        path.lineTo(left + float(self._ux[0]) * width, zero)
        path.closeSubpath()
        fill = QColor(self._ink)
        fill.setAlphaF(.10)
        painter.fillPath(path, QBrush(fill))
