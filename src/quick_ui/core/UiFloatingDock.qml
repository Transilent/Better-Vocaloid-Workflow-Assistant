import QtQuick
import VwaTheme
import QtQuick.Controls

Control {
    id: dock
    property QtObject theme: VwaTheme
    property Item blurSource: null
    property real blurOffsetX: x
    property real blurOffsetY: y
    anchors.horizontalCenter: parent.horizontalCenter
    anchors.bottom: parent.bottom
    anchors.bottomMargin: Math.round(16 * theme.scale)
    padding: Math.round(8 * theme.scale)
    implicitWidth: implicitContentWidth + leftPadding + rightPadding
    implicitHeight: implicitContentHeight + topPadding + bottomPadding
    background: UiSurface {
        theme: dock.theme
        tier: "glass"
        elevated: true
        radius: height / 2
        blurSource: dock.blurSource
        blurOffsetX: dock.blurOffsetX
        blurOffsetY: dock.blurOffsetY
    }
}
