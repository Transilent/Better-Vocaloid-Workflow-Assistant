import QtQuick
import QtQuick.Controls

TextArea {
    id: area
    required property QtObject theme
    selectByMouse: true
    color: theme.text
    placeholderTextColor: theme.muted
    selectionColor: theme.accent
    selectedTextColor: theme.accentInk

    TextEditContextMenu { editor: area; theme: area.theme }
}
