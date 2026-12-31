import QtQuick
import VwaTheme
import QtQuick.Controls

SpinBox {
    id: spin
    property QtObject theme: VwaTheme
    wheelEnabled: false
    implicitHeight: theme.numericHeight
    font.family: theme.monoFont
    font.pixelSize: theme.fontSm
    palette.text: theme.text
    palette.highlight: theme.accent
    palette.highlightedText: theme.accentInk
    background: UiG2Rect {
        radius: spin.theme.radiusMd
        fillColor: spin.theme.numericFill
        borderWidth: spin.activeFocus ? 2 : 1
        borderColor: spin.activeFocus ? spin.theme.accent : spin.theme.glassBorder
    }

    HoverHandler {
        enabled: spin.enabled
        cursorShape: Qt.PointingHandCursor
    }

    TextEditContextMenu {
        parent: spin.contentItem
        editor: spin.contentItem
        theme: spin.theme
        enabled: spin.editable
    }
}
