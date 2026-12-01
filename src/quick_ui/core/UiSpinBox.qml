import QtQuick
import QtQuick.Controls

SpinBox {
    id: spin
    required property QtObject theme
    wheelEnabled: false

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
