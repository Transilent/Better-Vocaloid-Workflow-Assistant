import QtQuick
import QtQuick.Controls

SpinBox {
    id: spin
    required property QtObject theme

    TextEditContextMenu {
        parent: spin.contentItem
        editor: spin.contentItem
        theme: spin.theme
        enabled: spin.editable
    }
}
