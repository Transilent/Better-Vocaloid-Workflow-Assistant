"""Vectorized NumPy ColoredPoint2D geometry builders for Qt Quick SceneGraph."""
from __future__ import annotations

from ctypes import memmove
from functools import lru_cache
import math

import numpy as np
from PySide6.QtGui import QColor
from PySide6.QtQuick import QSGGeometry, QSGGeometryNode, QSGNode, QSGVertexColorMaterial


# QSGGeometry.ColoredPoint2D: float32 x, float32 y, uint8 r, g, b, a (premultiplied).
VERTEX_DTYPE = np.dtype(
    [('x', '<f4'), ('y', '<f4'), ('r', 'u1'), ('g', 'u1'), ('b', 'u1'), ('a', 'u1')],
    align=False,
)
VERTEX_BYTES = VERTEX_DTYPE.itemsize  # 12 bytes
assert VERTEX_BYTES == 12

_COLORED_POINT_ATTRS = None
_EMPTY_VERTS = np.empty(0, dtype=VERTEX_DTYPE)
_OCTAGON_ANGLES = np.linspace(0.0, 2.0 * math.pi, 9, dtype=np.float32)
_OCT_COS = np.cos(_OCTAGON_ANGLES)
_OCT_SIN = np.sin(_OCTAGON_ANGLES)


def colored_point_attrs():
    global _COLORED_POINT_ATTRS
    if _COLORED_POINT_ATTRS is None:
        _COLORED_POINT_ATTRS = QSGGeometry.defaultAttributes_ColoredPoint2D()
    return _COLORED_POINT_ATTRS


def make_vertex_color_node() -> QSGGeometryNode:
    geometry = QSGGeometry(colored_point_attrs(), 0)
    geometry.setDrawingMode(QSGGeometry.DrawingMode.DrawTriangles)
    geometry.setVertexDataPattern(QSGGeometry.DataPattern.StreamPattern)
    material = QSGVertexColorMaterial()
    node = QSGGeometryNode()
    node.setFlag(QSGNode.Flag.OwnedByParent, False)
    node.setFlag(QSGNode.Flag.OwnsGeometry)
    node.setFlag(QSGNode.Flag.OwnsMaterial)
    node.setGeometry(geometry)
    node.setMaterial(material)
    return node


def upload_vertex_chunks(node: QSGGeometryNode, chunks: list[np.ndarray]) -> int:
    """Copy one or more VERTEX_DTYPE arrays directly into a QSGGeometryNode."""
    geometry = node.geometry()
    non_empty = [chunk for chunk in chunks if len(chunk)]
    total = sum(len(chunk) for chunk in non_empty)
    geometry.allocate(total)
    if total:
        base_ptr = int(geometry.vertexData())
        offset = 0
        for chunk in non_empty:
            arr = np.ascontiguousarray(chunk, dtype=VERTEX_DTYPE)
            nbytes = arr.nbytes
            memmove(base_ptr + offset, arr.ctypes.data, nbytes)
            offset += nbytes
    geometry.markVertexDataDirty()
    node.markDirty(QSGNode.DirtyStateBit.DirtyGeometry)
    return total


def upload_triangle_batches(nodes: list[QSGGeometryNode], chunks: list[np.ndarray]) -> None:
    """Keep every draw addressable by Qt's 16-bit scene graph indices.

    The root draws batch zero. Retain Python references to its non-owned
    children and reuse them on zoom, including when a single ribbon spans
    multiple batches. A boundary must never split a triangle.
    """
    limit = 60_000
    index = used = 0
    batch = []

    def flush():
        nonlocal index, used
        if index == len(nodes):
            child = make_vertex_color_node()
            nodes[0].appendChildNode(child)
            nodes.append(child)
        upload_vertex_chunks(nodes[index], batch)
        index += 1
        used = 0
        batch.clear()

    for chunk in chunks:
        offset = 0
        while offset < len(chunk):
            count = min(limit - used, len(chunk) - offset)
            batch.append(chunk if count == len(chunk) else chunk[offset:offset + count])
            offset += count
            used += count
            if used == limit:
                flush()
    if used or not index:
        flush()
    while len(nodes) > index:
        nodes[0].removeChildNode(nodes.pop())


@lru_cache(maxsize=512)
def premultiplied_rgba_int(rgba: int) -> tuple[int, int, int, int]:
    alpha = (rgba >> 24) & 255
    r = (((rgba >> 16) & 255) * alpha + 127) // 255
    g = (((rgba >> 8) & 255) * alpha + 127) // 255
    b = ((rgba & 255) * alpha + 127) // 255
    return r, g, b, alpha


def color_rgba(value, opacity: float = 1.0) -> tuple[int, int, int, int]:
    if isinstance(value, QColor):
        color = QColor(value) if opacity != 1.0 else value
    else:
        color = QColor(value)
    if opacity != 1.0:
        color.setAlphaF(max(0.0, min(1.0, color.alphaF() * opacity)))
    return premultiplied_rgba_int(color.rgba())


def split_curve_points(points, *, factor: float = 1.0, offset: float = 0.0):
    """Normalize point sequences or NumPy arrays into gap-free (xs, ys, bounds) segments.

    Returns a list of tuples: (xs_f32, ys_f32, x_min, x_max, y_min, y_max).
    """
    if points is None:
        return []
    if isinstance(points, tuple) and len(points) == 2 and isinstance(points[0], np.ndarray):
        xs_all = np.asarray(points[0], dtype=np.float32)
        ys_all = np.asarray(points[1], dtype=np.float32)
        if factor != 1.0 or offset != 0.0:
            ys_all = ys_all * np.float32(factor) + np.float32(offset)
        return _split_finite_arrays(xs_all, ys_all)
    if isinstance(points, np.ndarray):
        if points.ndim == 2 and points.shape[1] >= 2 and len(points):
            xs_all = np.ascontiguousarray(points[:, 0], dtype=np.float32)
            ys_all = np.ascontiguousarray(points[:, 1], dtype=np.float32)
            if factor != 1.0 or offset != 0.0:
                ys_all = ys_all * np.float32(factor) + np.float32(offset)
            return _split_finite_arrays(xs_all, ys_all)
        return []

    segments = []
    cur_x: list[float] = []
    cur_y: list[float] = []
    for pt in points:
        if pt is None:
            if cur_x:
                segments.append(_finalize_segment(cur_x, cur_y))
                cur_x, cur_y = [], []
            continue
        x = float(pt[0])
        y = float(pt[1]) * factor + offset
        if not (math.isfinite(x) and math.isfinite(y)):
            if cur_x:
                segments.append(_finalize_segment(cur_x, cur_y))
                cur_x, cur_y = [], []
            continue
        cur_x.append(x)
        cur_y.append(y)
    if cur_x:
        segments.append(_finalize_segment(cur_x, cur_y))
    return segments


def _finalize_segment(xs_list: list[float], ys_list: list[float]):
    xs = np.asarray(xs_list, dtype=np.float32)
    ys = np.asarray(ys_list, dtype=np.float32)
    return (xs, ys, float(xs.min()), float(xs.max()), float(ys.min()), float(ys.max()))


def _split_finite_arrays(xs: np.ndarray, ys: np.ndarray):
    if len(xs) == 0:
        return []
    valid = np.isfinite(xs) & np.isfinite(ys)
    if valid.all():
        return [(xs, ys, float(xs.min()), float(xs.max()), float(ys.min()), float(ys.max()))]
    segments = []
    n = len(xs)
    idx = 0
    while idx < n:
        while idx < n and not valid[idx]:
            idx += 1
        start = idx
        while idx < n and valid[idx]:
            idx += 1
        if idx > start:
            sx = np.ascontiguousarray(xs[start:idx], dtype=np.float32)
            sy = np.ascontiguousarray(ys[start:idx], dtype=np.float32)
            segments.append((sx, sy, float(sx.min()), float(sx.max()), float(sy.min()), float(sy.max())))
    return segments


def slice_visible_segment(xs: np.ndarray, ys: np.ndarray, x0: float, x1: float):
    """Slice a monotonic x-sorted curve to [x0, x1] keeping one guard sample on each side."""
    n = len(xs)
    if n < 2:
        return xs, ys
    if xs[0] <= xs[-1]:
        i0 = int(np.searchsorted(xs, x0, side='left'))
        i1 = int(np.searchsorted(xs, x1, side='right'))
        start = max(0, i0 - 1)
        end = min(n, i1 + 1)
        if end - start < 2:
            return xs[:0], ys[:0]
        return xs[start:end], ys[start:end]
    return xs, ys


def decimate_screen_curve(sx: np.ndarray, sy: np.ndarray, max_bins: int) -> tuple[np.ndarray, np.ndarray]:
    """Envelope-preserving pixel-column min/max decimation for ultra-dense curves."""
    n = len(sx)
    bins = max(256, int(max_bins))
    if n <= bins * 2 + 4:
        return sx, sy
    # Keep first and last points exact; bin interior into uniform index chunks (fast O(N) C-level reshape).
    interior = n - 2
    stride = max(2, interior // bins)
    groups = interior // stride
    usable = groups * stride
    mid_x = sx[1:1 + usable].reshape(groups, stride)
    mid_y = sy[1:1 + usable].reshape(groups, stride)
    lo_idx = np.argmin(mid_y, axis=1)
    hi_idx = np.argmax(mid_y, axis=1)
    rows = np.arange(groups)
    first_idx = np.minimum(lo_idx, hi_idx)
    second_idx = np.maximum(lo_idx, hi_idx)
    out_x = np.empty(groups * 2 + 2, dtype=np.float32)
    out_y = np.empty(groups * 2 + 2, dtype=np.float32)
    out_x[0], out_y[0] = sx[0], sy[0]
    out_x[1:-1:2] = mid_x[rows, first_idx]
    out_y[1:-1:2] = mid_y[rows, first_idx]
    out_x[2:-1:2] = mid_x[rows, second_idx]
    out_y[2:-1:2] = mid_y[rows, second_idx]
    out_x[-1], out_y[-1] = sx[-1], sy[-1]
    return out_x, out_y


def _apply_screen_dash(sx: np.ndarray, sy: np.ndarray, dash: tuple[float, ...]):
    """Split a screen-space polyline into dash-on sub-segments."""
    if not dash or len(sx) < 2:
        return [(sx[:-1], sy[:-1], sx[1:], sy[1:])]
    on_len = max(1.0, float(dash[0]))
    off_len = max(1.0, float(dash[1] if len(dash) > 1 else dash[0]))
    period = on_len + off_len
    x0, y0 = sx[:-1], sy[:-1]
    x1, y1 = sx[1:], sy[1:]
    dx = x1 - x0
    dy = y1 - y0
    seg_len = np.hypot(dx, dy)
    valid = seg_len > 1e-4
    if not valid.any():
        return []
    x0, y0, x1, y1, seg_len = x0[valid], y0[valid], x1[valid], y1[valid], seg_len[valid]
    cum_end = np.cumsum(seg_len)
    cum_start = cum_end - seg_len
    # Fast path when most segments are shorter than a dash (dense pitch curves).
    if float(seg_len.max()) <= period * 0.75:
        mid_phase = ((cum_start + cum_end) * 0.5) % period
        mask = mid_phase <= on_len
        if not mask.any():
            return []
        return [(x0[mask], y0[mask], x1[mask], y1[mask])]
    # Exact analytical split when long straight segments span multiple dash cycles.
    out_x0, out_y0, out_x1, out_y1 = [], [], [], []
    for a0, b0, a1, b1, s0, s1, L in zip(x0.tolist(), y0.tolist(), x1.tolist(), y1.tolist(),
                                         cum_start.tolist(), cum_end.tolist(), seg_len.tolist()):
        cycle = math.floor(s0 / period) * period
        while cycle < s1:
            d0 = max(s0, cycle)
            d1 = min(s1, cycle + on_len)
            if d1 > d0 + 1e-3:
                t0 = (d0 - s0) / L
                t1 = (d1 - s0) / L
                out_x0.append(a0 + (a1 - a0) * t0)
                out_y0.append(b0 + (b1 - b0) * t0)
                out_x1.append(a0 + (a1 - a0) * t1)
                out_y1.append(b0 + (b1 - b0) * t1)
            cycle += period
    if not out_x0:
        return []
    return [(np.asarray(out_x0, dtype=np.float32), np.asarray(out_y0, dtype=np.float32),
             np.asarray(out_x1, dtype=np.float32), np.asarray(out_y1, dtype=np.float32))]


def extrude_aa_ribbon(
    sx: np.ndarray,
    sy: np.ndarray,
    stroke_width: float,
    rgba: tuple[int, int, int, int],
    *,
    feather: float = 0.9,
    dash: tuple[float, ...] | None = None,
) -> np.ndarray:
    """Extrude a screen-space polyline into a 3-strip analytical-AA ColoredPoint2D triangle array."""
    if len(sx) < 2 or rgba[3] == 0 or stroke_width <= 0:
        return _EMPTY_VERTS
    if dash:
        parts = _apply_screen_dash(sx, sy, dash)
        if not parts:
            return _EMPTY_VERTS
        x0, y0, x1, y1 = parts[0]
    else:
        x0, y0 = sx[:-1], sy[:-1]
        x1, y1 = sx[1:], sy[1:]

    dx = x1 - x0
    dy = y1 - y0
    seg_len = np.hypot(dx, dy)
    keep = seg_len > 1e-4
    if not keep.all():
        x0, y0, x1, y1 = x0[keep], y0[keep], x1[keep], y1[keep]
        dx, dy, seg_len = dx[keep], dy[keep], seg_len[keep]
    m = len(x0)
    if m == 0:
        return _EMPTY_VERTS

    inv_len = np.float32(1.0) / seg_len
    tx = dx * inv_len
    ty = dy * inv_len
    nx = -ty
    ny = tx

    half = max(0.35, float(stroke_width) * 0.5)
    f = max(0.5, float(feather))
    core = max(0.15, half - f * 0.35)
    outer = core + f
    # Slight tangent extension closes wedge gaps at bends without miter spikes.
    cap = np.float32(min(core * 0.65, 1.25))
    ax0 = x0 - tx * cap
    ay0 = y0 - ty * cap
    ax1 = x1 + tx * cap
    ay1 = y1 + ty * cap

    cx = nx * np.float32(core)
    cy = ny * np.float32(core)
    ox = nx * np.float32(outer)
    oy = ny * np.float32(outer)

    # 3 strips per segment (left feather, solid core, right feather) = 18 vertices per segment.
    v = np.empty(m * 18, dtype=VERTEX_DTYPE)
    r, g, b, a = rgba

    def _set_quad(slot: int, px0, py0, px1, py1, px2, py2, px3, py3, c0, c1):
        # Quad corners: (0=start-A, 1=start-B, 2=end-A, 3=end-B) -> tris (0,1,2) & (1,2,3)
        i0 = slot
        v['x'][i0::18], v['y'][i0::18] = px0, py0
        v['x'][i0 + 1::18], v['y'][i0 + 1::18] = px1, py1
        v['x'][i0 + 2::18], v['y'][i0 + 2::18] = px2, py2
        v['x'][i0 + 3::18], v['y'][i0 + 3::18] = px1, py1
        v['x'][i0 + 4::18], v['y'][i0 + 4::18] = px2, py2
        v['x'][i0 + 5::18], v['y'][i0 + 5::18] = px3, py3
        for idx, col in ((i0, c0), (i0 + 1, c1), (i0 + 2, c0), (i0 + 3, c1), (i0 + 4, c0), (i0 + 5, c1)):
            v['r'][idx::18] = col[0]
            v['g'][idx::18] = col[1]
            v['b'][idx::18] = col[2]
            v['a'][idx::18] = col[3]

    zero = (0, 0, 0, 0)
    solid = (r, g, b, a)
    # Strip 0: outer-left (transparent) -> core-left (solid)
    _set_quad(0, ax0 + ox, ay0 + oy, ax0 + cx, ay0 + cy, ax1 + ox, ay1 + oy, ax1 + cx, ay1 + cy, zero, solid)
    # Strip 1: core-left (solid) -> core-right (solid)
    _set_quad(6, ax0 + cx, ay0 + cy, ax0 - cx, ay0 - cy, ax1 + cx, ay1 + cy, ax1 - cx, ay1 - cy, solid, solid)
    # Strip 2: core-right (solid) -> outer-right (transparent)
    _set_quad(12, ax0 - cx, ay0 - cy, ax0 - ox, ay0 - oy, ax1 - cx, ay1 - cy, ax1 - ox, ay1 - oy, solid, zero)
    return v


def extrude_area_fill(
    sx: np.ndarray,
    sy: np.ndarray,
    baseline_y: float,
    rgba: tuple[int, int, int, int],
) -> np.ndarray:
    """Fill area between a screen-space polyline and horizontal baseline_y."""
    m = len(sx) - 1
    if m <= 0 or rgba[3] == 0:
        return _EMPTY_VERTS
    v = np.empty(m * 6, dtype=VERTEX_DTYPE)
    by = np.float32(baseline_y)
    x0, y0 = sx[:-1], sy[:-1]
    x1, y1 = sx[1:], sy[1:]
    v['x'][0::6], v['y'][0::6] = x0, y0
    v['x'][1::6], v['y'][1::6] = x0, by
    v['x'][2::6], v['y'][2::6] = x1, y1
    v['x'][3::6], v['y'][3::6] = x0, by
    v['x'][4::6], v['y'][4::6] = x1, y1
    v['x'][5::6], v['y'][5::6] = x1, by
    v['r'], v['g'], v['b'], v['a'] = rgba
    return v


def extrude_nodes(
    sx: np.ndarray,
    sy: np.ndarray,
    radius: float,
    rgba: tuple[int, int, int, int],
) -> np.ndarray:
    """Extrude 8-sided (octagon) GPU discs for visible curve anchor points."""
    n = len(sx)
    if n == 0 or radius <= 0 or rgba[3] == 0:
        return _EMPTY_VERTS
    rad = np.float32(radius)
    # 8 triangles * 3 vertices = 24 vertices per point.
    v = np.empty(n * 24, dtype=VERTEX_DTYPE)
    for k in range(8):
        off = k * 3
        v['x'][off::24] = sx
        v['y'][off::24] = sy
        v['x'][off + 1::24] = sx + _OCT_COS[k] * rad
        v['y'][off + 1::24] = sy + _OCT_SIN[k] * rad
        v['x'][off + 2::24] = sx + _OCT_COS[k + 1] * rad
        v['y'][off + 2::24] = sy + _OCT_SIN[k + 1] * rad
    v['r'], v['g'], v['b'], v['a'] = rgba
    return v


def extrude_vertical_bars(
    xs: np.ndarray,
    y_top: np.ndarray,
    y_bottom: np.ndarray,
    half_width: float,
    rgba: tuple[int, int, int, int],
) -> np.ndarray:
    """Extrude N vertical bars (waveforms, grid ticks) in one vectorized pass."""
    n = len(xs)
    if n == 0 or rgba[3] == 0:
        return _EMPTY_VERTS
    hw = np.float32(max(0.5, half_width))
    x0 = xs - hw
    x1 = xs + hw
    v = np.empty(n * 6, dtype=VERTEX_DTYPE)
    v['x'][0::6], v['y'][0::6] = x0, y_top
    v['x'][1::6], v['y'][1::6] = x1, y_top
    v['x'][2::6], v['y'][2::6] = x0, y_bottom
    v['x'][3::6], v['y'][3::6] = x0, y_bottom
    v['x'][4::6], v['y'][4::6] = x1, y_top
    v['x'][5::6], v['y'][5::6] = x1, y_bottom
    v['r'], v['g'], v['b'], v['a'] = rgba
    return v


class RectBatch:
    """Collect colored axis-aligned rectangles and pack all vertices via NumPy in one shot."""

    __slots__ = ('_x0', '_y0', '_x1', '_y1', '_r', '_g', '_b', '_a')

    def __init__(self):
        self._x0: list[float] = []
        self._y0: list[float] = []
        self._x1: list[float] = []
        self._y1: list[float] = []
        self._r: list[int] = []
        self._g: list[int] = []
        self._b: list[int] = []
        self._a: list[int] = []

    def add(self, x: float, y: float, w: float, h: float, rgba: tuple[int, int, int, int]):
        if w <= 0 or h <= 0 or rgba[3] == 0:
            return
        self._x0.append(x)
        self._y0.append(y)
        self._x1.append(x + w)
        self._y1.append(y + h)
        self._r.append(rgba[0])
        self._g.append(rgba[1])
        self._b.append(rgba[2])
        self._a.append(rgba[3])

    def build(self) -> np.ndarray:
        n = len(self._x0)
        if n == 0:
            return _EMPTY_VERTS
        x0 = np.asarray(self._x0, dtype=np.float32)
        y0 = np.asarray(self._y0, dtype=np.float32)
        x1 = np.asarray(self._x1, dtype=np.float32)
        y1 = np.asarray(self._y1, dtype=np.float32)
        r = np.asarray(self._r, dtype=np.uint8)
        g = np.asarray(self._g, dtype=np.uint8)
        b = np.asarray(self._b, dtype=np.uint8)
        a = np.asarray(self._a, dtype=np.uint8)
        v = np.empty(n * 6, dtype=VERTEX_DTYPE)
        v['x'][0::6], v['y'][0::6] = x0, y0
        v['x'][1::6], v['y'][1::6] = x1, y0
        v['x'][2::6], v['y'][2::6] = x0, y1
        v['x'][3::6], v['y'][3::6] = x0, y1
        v['x'][4::6], v['y'][4::6] = x1, y0
        v['x'][5::6], v['y'][5::6] = x1, y1
        for k in range(6):
            v['r'][k::6] = r
            v['g'][k::6] = g
            v['b'][k::6] = b
            v['a'][k::6] = a
        return v
