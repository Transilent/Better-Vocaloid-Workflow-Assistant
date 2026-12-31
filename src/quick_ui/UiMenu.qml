import QtQuick
import QtQuick.Controls
import VwaTheme
import "core"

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

    background: UiSurface {
        tier: VwaTheme.matteMenu(menu.parent) ? "elevated" : "glass"
        readonly property QtObject t: menu.theme || VwaTheme
        theme: t
        elevated: true
        implicitWidth: Math.round(212 * menu.s)
        radius: t.radiusLg
        readonly property color menuFill: t.menuSurface !== undefined ? t.menuSurface : VwaTheme.menuSurface
        tintColor: isGlassTier ? menuFill : Qt.rgba(menuFill.r, menuFill.g, menuFill.b, 1)
    }

    delegate: UiMenuItem {
        theme: menu.theme
    }
}
