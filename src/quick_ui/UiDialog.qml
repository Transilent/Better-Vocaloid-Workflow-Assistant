import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts
import "core"

Dialog {
    id: dialog
    property QtObject theme: VwaTheme
    property var _afterClosedAction: null

    function openAfterClosed(callback) {
        if (visible) {
            _afterClosedAction = callback
            close()
        } else if (callback) {
            Qt.callLater(callback)
        }
    }

    onClosed: {
        if (_afterClosedAction) {
            const action = _afterClosedAction
            _afterClosedAction = null
            Qt.callLater(action)
        }
    }

    parent: Overlay.overlay
    x: parent ? Math.round((parent.width - width) / 2) : 0
    y: parent ? Math.round((parent.height - height) / 2) : 0
    modal: true
    focus: true
    padding: Math.round(18 * theme.scale)
    topPadding: title.length > 0 ? Math.round(12 * theme.scale) : padding

    Overlay.modal: Rectangle {
        color: dialog.theme.modalScrim !== undefined ? dialog.theme.modalScrim : VwaTheme.modalScrim
    }

    enter: Transition {
        enabled: !dialog.theme.reduceMotion
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 130; easing.type: Easing.OutCubic }
        NumberAnimation { property: "scale"; from: 0.97; to: 1.0; duration: 140; easing.type: Easing.OutCubic }
    }
    exit: Transition {
        enabled: !dialog.theme.reduceMotion
        NumberAnimation { property: "opacity"; from: 1; to: 0; duration: 90; easing.type: Easing.InCubic }
    }

    background: UiGlassSurface {
        theme: dialog.theme
        elevated: true
        radius: dialog.theme.radiusXl !== undefined ? dialog.theme.radiusXl : Math.round(18 * dialog.theme.scale)
    }

    header: Item {
        visible: dialog.title.length > 0
        implicitHeight: visible ? titleRow.implicitHeight + Math.round(20 * dialog.theme.scale) : 0
        RowLayout {
            id: titleRow
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: Math.round(18 * dialog.theme.scale)
            anchors.rightMargin: Math.round(18 * dialog.theme.scale)
            anchors.topMargin: Math.round(16 * dialog.theme.scale)
            spacing: Math.round(8 * dialog.theme.scale)
            Text {
                Layout.fillWidth: true
                text: dialog.title
                color: dialog.theme.text
                font.pixelSize: Math.round(16 * dialog.theme.scale)
                font.weight: Font.DemiBold
                elide: Text.ElideRight
                textFormat: Text.PlainText
            }
        }
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 1
            color: dialog.theme.lineSubtle !== undefined ? dialog.theme.lineSubtle : dialog.theme.line
        }
    }
}
