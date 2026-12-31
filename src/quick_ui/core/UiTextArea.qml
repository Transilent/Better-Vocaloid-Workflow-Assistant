import QtQuick
import VwaTheme
import QtQuick.Controls

TextArea {
    id: area
    property QtObject theme: VwaTheme
    selectByMouse: true
    color: theme.text
    placeholderTextColor: theme.muted
    selectionColor: theme.accent
    selectedTextColor: theme.accentInk

    background: UiG2Rect {
        radius: area.theme.radiusMd
        fillColor: area.theme.bgRaised
        borderWidth: area.activeFocus ? 2 : 1
        borderColor: area.activeFocus ? area.theme.accent : area.theme.surfaceBorderSubtle
    }

    TextEditContextMenu { editor: area; theme: area.theme }
}
