import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts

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

    background: Rectangle {
        radius: dialog.theme.radiusXl !== undefined ? dialog.theme.radiusXl : Math.round(16 * dialog.theme.scale)
        color: dialog.theme.glassElevated !== undefined ? dialog.theme.glassElevated : dialog.theme.surface
        border.width: 1
        border.color: dialog.theme.glassBorder !== undefined ? dialog.theme.glassBorder : dialog.theme.line
        Rectangle {
            z: -1
            anchors.fill: parent
            anchors.leftMargin: -2
            anchors.rightMargin: -2
            anchors.topMargin: 2
            anchors.bottomMargin: -6
            radius: parent.radius + 2
            color: dialog.theme.glassShadow !== undefined ? dialog.theme.glassShadow : VwaTheme.glassShadow
        }
        Rectangle {
            visible: dialog.theme.glassEnabled === true
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, parent.radius - 1)
            gradient: Gradient {
                GradientStop { position: 0.0; color: dialog.theme.glassSheenTop }
                GradientStop { position: 0.45; color: "transparent" }
                GradientStop { position: 1.0; color: dialog.theme.glassSheenBottom }
            }
        }
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: parent.radius
            anchors.rightMargin: parent.radius
            anchors.topMargin: 1
            height: 1
            color: dialog.theme.glassSpecular !== undefined ? dialog.theme.glassSpecular
                : (dialog.theme.highlightTop !== undefined ? dialog.theme.highlightTop : VwaTheme.highlightTop)
        }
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
