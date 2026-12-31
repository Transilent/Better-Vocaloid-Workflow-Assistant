import QtQuick
import QtQuick.Controls
import VwaTheme

// Shared by application and text editor menus.
MenuSeparator {
    id: sep
    property QtObject theme: VwaTheme
    readonly property QtObject t: theme
    readonly property real s: t ? (t.scale || 1) : 1
    readonly property bool isDark: t ? !!t.dark : true

    implicitWidth: visible ? Math.round(180 * s) : 0
    implicitHeight: visible ? Math.round(9 * s) : 0
    height: visible ? implicitHeight : 0
    topPadding: visible ? Math.round(4 * s) : 0
    bottomPadding: visible ? Math.round(4 * s) : 0
    leftPadding: Math.round(8 * s)
    rightPadding: Math.round(8 * s)

    contentItem: Rectangle {
        visible: sep.visible
        implicitWidth: Math.round(164 * sep.s)
        implicitHeight: 1
        color: sep.t ? sep.t.line : VwaTheme.menuSeparator
        opacity: sep.isDark ? 0.85 : 0.9
    }
    background: Item {}
}
