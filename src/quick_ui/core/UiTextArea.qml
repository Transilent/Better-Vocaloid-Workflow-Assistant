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

    TextEditContextMenu { editor: area; theme: area.theme }
}
