import QtQuick
import VwaTheme
import QtQuick.Controls

Drawer {
    id: sheet
    property QtObject theme: VwaTheme
    property Item blurSource: null
    edge: Qt.RightEdge
    modal: false
    dim: false
    interactive: false
    closePolicy: Popup.CloseOnEscape
    padding: Math.round(16 * theme.scale)
    width: Math.min(parent ? parent.width : 360, Math.round(360 * theme.scale))
    height: parent ? parent.height : 0
    background: UiSurface {
        theme: sheet.theme
        tier: "glass"
        elevated: true
        blurSource: sheet.blurSource
        blurOffsetX: sheet.x
        blurOffsetY: sheet.y
    }
}
