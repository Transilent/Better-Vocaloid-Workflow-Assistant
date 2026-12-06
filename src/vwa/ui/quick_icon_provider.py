"""Cached QQuickImageProvider for UiIcon mono-line SVG glyphs.

Replaces hundreds of per-icon QtQuick.Shapes CurveRenderer instances with cached
HiDPI QImage textures rendered once per (glyph, color, pixelSize).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
from xml.sax.saxutils import escape

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtSvg import QSvgRenderer

_PAIR_RE = re.compile(r'([A-Za-z0-9_]+)\s*:\s*"([^"]+)"')
_FILLED_GLYPHS = frozenset(('play', 'pause'))


@lru_cache(maxsize=4)
def load_icon_paths(js_path: str) -> dict[str, str]:
    path = Path(js_path)
    if not path.is_file():
        return {}
    text = path.read_text(encoding='utf-8')
    return {match.group(1): match.group(2) for match in _PAIR_RE.finditer(text)}


@lru_cache(maxsize=512)
def _render_icon_cached(path_d: str, color_hex: str, alpha_f: float, filled: bool, px: int) -> QImage:
    size = max(12, min(128, int(px)))
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    if not path_d or alpha_f <= 0.0:
        return image
    fill_attr = color_hex if filled else 'none'
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path d="{escape(path_d)}" fill="{fill_attr}" fill-opacity="{alpha_f:.4f}" '
        f'stroke="{color_hex}" stroke-opacity="{alpha_f:.4f}" stroke-width="1.75" '
        f'stroke-linecap="round" stroke-linejoin="round"/>'
        f'</svg>'
    ).encode('utf-8')
    renderer = QSvgRenderer(QByteArray(svg))
    if renderer.isValid():
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            renderer.render(painter)
        finally:
            painter.end()
    return image


class VwaIconProvider(QQuickImageProvider):
    """Serve cached icons via `image://vwa-icon/<glyph>/<argb_hex>`."""

    def __init__(self, root: Path):
        super().__init__(QQuickImageProvider.ImageType.Image)
        self._js_path = str(Path(root) / 'src/quick_ui/core/IconPaths.js')

    def requestImage(self, icon_id: str, size: QSize, requestedSize: QSize) -> QImage:
        # Format: "<glyph>/<argb_hex>" (e.g. "play/ff58b4ff")
        glyph, _, color_part = (icon_id or '').partition('/')
        paths = load_icon_paths(self._js_path)
        path_d = paths.get(glyph, '')
        color = QColor('#' + color_part) if color_part else QColor('#ffffff')
        if not color.isValid():
            color = QColor('#ffffff')
        px = max(requestedSize.width(), requestedSize.height(), 24)
        img = _render_icon_cached(
            path_d,
            color.name(QColor.NameFormat.HexRgb),
            round(color.alphaF(), 3),
            glyph in _FILLED_GLYPHS,
            px,
        )
        if size is not None:
            size.setWidth(img.width())
            size.setHeight(img.height())
        return img
