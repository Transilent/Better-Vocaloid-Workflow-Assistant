import QtQuick
import VwaTheme
import QtQuick.Controls

Popup {
    id: popover
    property QtObject theme: VwaTheme
    property Item blurSource: null
    property real blurOffsetX: x
    property real blurOffsetY: y
    parent: Overlay.overlay
    modal: false
    dim: false
    focus: true
    margins: Math.round(8 * theme.scale)
    padding: Math.round(12 * theme.scale)
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    function openAt(anchor, dx, dy) {
        const point = anchor.mapToItem(parent, dx || 0, dy === undefined ? anchor.height : dy)
        x = Math.max(margins, Math.min(point.x, parent.width - width - margins))
        y = Math.max(margins, Math.min(point.y, parent.height - height - margins))
        open()
    }

    background: UiSurface {
        theme: popover.theme
        tier: "glass"
        elevated: true
        blurSource: popover.blurSource
        blurOffsetX: popover.blurOffsetX
        blurOffsetY: popover.blurOffsetY
    }
}
