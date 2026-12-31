"""Cached QQuickImageProvider for Phosphor Duotone SVG glyphs.

Replaces hundreds of per-icon QtQuick.Shapes CurveRenderer instances with cached
HiDPI QImage textures rendered once per (glyph, color, variant, pixelSize).
Supports 256x256 Phosphor Duotone filled contours (primary outline + soft
translucent interior layer) with clean fallback for legacy 24x24 stroke paths.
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
_VIEWBOX_RE = re.compile(r'\bvar\s+viewBox\s*=\s*(\d+)')
_BLOCK_RE = re.compile(r'\bvar\s+(paths|duotoneFills)\s*=\s*\{(.*?)\n\}', re.DOTALL)
_FILLED_GLYPHS = frozenset(('play', 'pause', 'stop'))
_CRISP_OUTLINE_GLYPHS = frozenset((
    'window_minimize', 'window_maximize', 'window_restore', 'close',
    'plus', 'minus', 'check', 'more',
    'chevron', 'chevron_up', 'chevron_down', 'chevron_left',
))


@lru_cache(maxsize=4)
def load_icon_catalog(js_path: str) -> tuple[int, dict[str, str], dict[str, str]]:
    """Return `(viewbox_size, primary_paths, duotone_fill_paths)` from IconPaths.js."""
    path = Path(js_path)
    if not path.is_file():
        return 24, {}, {}
    text = path.read_text(encoding='utf-8')
    vb_match = _VIEWBOX_RE.search(text)
    viewbox = int(vb_match.group(1)) if vb_match else 24
    blocks: dict[str, dict[str, str]] = {}
    for block_match in _BLOCK_RE.finditer(text):
        name = block_match.group(1)
        body = block_match.group(2)
        blocks[name] = {m.group(1): m.group(2) for m in _PAIR_RE.finditer(body)}
    if 'paths' not in blocks:
        blocks['paths'] = {m.group(1): m.group(2) for m in _PAIR_RE.finditer(text)}
    return viewbox, blocks.get('paths', {}), blocks.get('duotoneFills', {})


@lru_cache(maxsize=4)
def load_icon_paths(js_path: str) -> dict[str, str]:
    return load_icon_catalog(js_path)[1]


@lru_cache(maxsize=1024)
def _render_icon_cached(
    path_d: str,
    color_hex: str,
    alpha_f: float,
    filled: bool,
    px: int,
    fill_d: str = '',
    viewbox: int = 256,
    duotone_opacity: float = 0.22,
) -> QImage:
    size = max(12, min(128, int(px)))
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    if not path_d or alpha_f <= 0.0:
        return image
    if viewbox >= 128:
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {viewbox} {viewbox}">']
        if fill_d and duotone_opacity > 0.0:
            duo_alpha = max(0.0, min(1.0, alpha_f * duotone_opacity))
            parts.append(
                f'<path d="{escape(fill_d)}" fill="{color_hex}" fill-opacity="{duo_alpha:.4f}"/>'
            )
        parts.append(
            f'<path d="{escape(path_d)}" fill="{color_hex}" fill-opacity="{alpha_f:.4f}"/>'
        )
        parts.append('</svg>')
        svg = ''.join(parts).encode('utf-8')
    else:
        fill_attr = color_hex if filled else 'none'
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {viewbox} {viewbox}">'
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
    """Serve cached icons via `image://vwa-icon/<glyph>/<argb_hex>[/active]`."""

    def __init__(self, root: Path):
        super().__init__(QQuickImageProvider.ImageType.Image)
        self._js_path = str(Path(root) / 'src/quick_ui/core/IconPaths.js')

    def requestImage(self, icon_id: str, size: QSize, requestedSize: QSize) -> QImage:
        # Format: "<glyph>/<argb_hex>" or "<glyph>/<argb_hex>/active"
        parts = (icon_id or '').split('/')
        glyph = parts[0] if parts else ''
        color_part = parts[1] if len(parts) > 1 else ''
        variant = parts[2] if len(parts) > 2 else ''
        viewbox, paths, fills = load_icon_catalog(self._js_path)
        path_d = paths.get(glyph, '')
        fill_d = fills.get(glyph, '')
        color = QColor('#' + color_part) if color_part else QColor('#ffffff')
        if not color.isValid():
            color = QColor('#ffffff')
        px = max(requestedSize.width(), requestedSize.height(), 24)
        active = variant in ('active', 'solid')
        if glyph in _CRISP_OUTLINE_GLYPHS:
            duotone_opacity = 0.0
        elif glyph in _FILLED_GLYPHS:
            duotone_opacity = 0.62 if active else 0.44
        else:
            duotone_opacity = 0.36 if active else 0.22
        img = _render_icon_cached(
            path_d,
            color.name(QColor.NameFormat.HexRgb),
            round(color.alphaF(), 3),
            glyph in _FILLED_GLYPHS,
            px,
            fill_d,
            viewbox,
            duotone_opacity,
        )
        if size is not None:
            size.setWidth(img.width())
            size.setHeight(img.height())
        return img
