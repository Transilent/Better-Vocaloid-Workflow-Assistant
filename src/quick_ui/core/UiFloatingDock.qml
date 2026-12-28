import QtQuick
import VwaTheme
import QtQuick.Controls

Control {
    id: dock
    property QtObject theme: VwaTheme
    property Item blurSource: null
    property real blurOffsetX: x
    property real blurOffsetY: y
    property bool dockToParent: false
    anchors.horizontalCenter: dockToParent && parent ? parent.horizontalCenter : undefined
    anchors.bottom: dockToParent && parent ? parent.bottom : undefined
    anchors.bottomMargin: dockToParent ? Math.round(16 * theme.scale) : 0
    topPadding: Math.round(8 * theme.scale)
    bottomPadding: Math.round(8 * theme.scale)
    leftPadding: Math.round(18 * theme.scale)
    rightPadding: Math.round(18 * theme.scale)
    implicitWidth: implicitContentWidth + leftPadding + rightPadding
    implicitHeight: implicitContentHeight + topPadding + bottomPadding
    background: UiSurface {
        theme: dock.theme
        tier: "glass"
        elevated: true
        radius: Math.min(height / 2, Math.round(24 * dock.theme.scale))
        blurSource: dock.visible ? dock.blurSource : null
        blurOffsetX: dock.blurOffsetX
        blurOffsetY: dock.blurOffsetY
    }
}
