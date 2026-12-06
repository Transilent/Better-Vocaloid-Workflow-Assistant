import QtQuick
import QtQuick.Controls
import VwaTheme

Menu {
    id: menu
    property QtObject theme: VwaTheme
    readonly property real s: theme ? (theme.scale || 1) : 1
    readonly property bool isDark: theme ? !!theme.dark : true

    topPadding: Math.round(6 * s)
    bottomPadding: Math.round(6 * s)
    leftPadding: Math.round(6 * s)
    rightPadding: Math.round(6 * s)

    // Safety-net palette so even any native/default child inherits readable contrast.
    palette.window: isDark ? "#1a1e2a" : "#ffffff"
    palette.windowText: theme ? theme.text : (isDark ? "#f3f4f9" : "#16181f")
    palette.base: isDark ? "#1a1e2a" : "#ffffff"
    palette.text: theme ? theme.text : (isDark ? "#f3f4f9" : "#16181f")
    palette.button: isDark ? "#232838" : "#f5f6fa"
    palette.buttonText: theme ? theme.text : (isDark ? "#f3f4f9" : "#16181f")
    palette.highlight: isDark ? "#2d3348" : (theme ? theme.selected : "#efeafd")
    palette.highlightedText: isDark ? "#ffffff" : (theme ? theme.accentDeep : "#4328a6")
    palette.mid: theme ? theme.line : (isDark ? "#2f3548" : "#d9dde8")

    background: Rectangle {
        readonly property QtObject t: menu.theme
        implicitWidth: Math.round(212 * menu.s)
        radius: t && t.radiusLg !== undefined ? t.radiusLg : Math.round(10 * menu.s)
        color: menu.isDark ? Qt.rgba(0.105, 0.122, 0.169, 0.98) : Qt.rgba(1.0, 1.0, 1.0, 0.99)
        border.width: 1
        border.color: menu.isDark ? "#38405a" : "#cfd5e4"
        Rectangle {
            z: -1
            anchors.fill: parent
            anchors.leftMargin: -1
            anchors.rightMargin: -1
            anchors.topMargin: 2
            anchors.bottomMargin: -5
            radius: parent.radius + 1
            color: menu.isDark ? Qt.rgba(0, 0, 0, 0.56) : Qt.rgba(0.10, 0.13, 0.24, 0.14)
        }
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: parent.radius
            anchors.rightMargin: parent.radius
            anchors.topMargin: 1
            height: 1
            color: menu.isDark ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.95)
        }
    }

    delegate: UiMenuItem {
        theme: menu.theme
    }
}
