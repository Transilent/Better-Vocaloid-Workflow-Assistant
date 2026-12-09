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
    palette.window: theme ? theme.menuBg : VwaTheme.menuBg
    palette.windowText: theme ? theme.text : VwaTheme.text
    palette.base: theme ? theme.menuBg : VwaTheme.menuBg
    palette.text: theme ? theme.text : VwaTheme.text
    palette.button: theme ? theme.menuButtonBg : VwaTheme.menuButtonBg
    palette.buttonText: theme ? theme.text : VwaTheme.text
    palette.highlight: theme ? theme.menuHighlight : VwaTheme.menuHighlight
    palette.highlightedText: theme ? theme.menuHighlightText : VwaTheme.menuHighlightText
    palette.mid: theme ? theme.menuSeparator : VwaTheme.menuSeparator

    background: Rectangle {
        readonly property QtObject t: menu.theme || VwaTheme
        implicitWidth: Math.round(212 * menu.s)
        radius: t.radiusLg !== undefined ? t.radiusLg : Math.round(10 * menu.s)
        color: t.menuSurface !== undefined ? t.menuSurface : VwaTheme.menuSurface
        border.width: 1
        border.color: t.menuBorder !== undefined ? t.menuBorder : VwaTheme.menuBorder
        Rectangle {
            z: -1
            anchors.fill: parent
            anchors.leftMargin: -1
            anchors.rightMargin: -1
            anchors.topMargin: 2
            anchors.bottomMargin: -5
            radius: parent.radius + 1
            color: t.menuShadow !== undefined ? t.menuShadow : VwaTheme.menuShadow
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
