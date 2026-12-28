import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts
import "core"

Dialog {
    id: dialog
    property QtObject theme: VwaTheme
    property bool pageScoped: true
    property string inlineError: ""
    property string primaryText: ""
    property string secondaryText: ""
    property bool primaryEnabled: true
    signal primaryTriggered()
    signal secondaryTriggered()
    property var _afterClosedAction: null

    onVisibleChanged: {
        if (visible) VwaTheme.registerModal(dialog)
        else VwaTheme.unregisterModal(dialog)
    }
    Component.onDestruction: VwaTheme.unregisterModal(dialog)
    readonly property Connections pageConnections: Connections {
        target: VwaTheme
        enabled: dialog.pageScoped
        function onClosePageModalsRequested() {
            dialog._afterClosedAction = null
            if (dialog.visible) dialog.close()
        }
    }

    function openAfterClosed(callback) {
        if (visible) {
            _afterClosedAction = callback
            close()
        } else if (callback) {
            Qt.callLater(callback)
        }
    }

    onClosed: {
        if (inlineError) inlineError = ""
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

    // Reserve space above the native footer so standardButtons and custom footers
    // retain Qt's accept/reject wiring and their own implicit sizes.
    readonly property int actionGap: actionArea.implicitHeight > 0 ? Math.round(8 * theme.scale) : 0
    bottomPadding: padding + actionGap + actionArea.implicitHeight
    readonly property ColumnLayout actionArea: ColumnLayout {
        parent: dialog.background
        x: dialog.leftPadding
        width: dialog.availableWidth
        y: dialog.contentItem ? dialog.contentItem.y + dialog.contentItem.height + dialog.actionGap : 0
        spacing: Math.round(8 * dialog.theme.scale)
        UiText {
            objectName: "dialogInlineError"
            Layout.fillWidth: true
            visible: !!text
            theme: dialog.theme
            tone: "error"
            text: dialog.inlineError
            wrapMode: Text.Wrap
        }
        RowLayout {
            visible: !!dialog.primaryText || !!dialog.secondaryText
            Layout.fillWidth: true
            Item { Layout.fillWidth: true }
            UiButton {
                theme: dialog.theme
                visible: !!text
                text: dialog.secondaryText
                onClicked: dialog.secondaryTriggered()
            }
            UiButton {
                theme: dialog.theme
                objectName: "dialogPrimaryAction"
                primary: true
                visible: !!text
                enabled: dialog.primaryEnabled
                text: dialog.primaryText
                onClicked: dialog.primaryTriggered()
            }
        }
    }

    Overlay.modal: Rectangle {
        color: dialog.theme.modalScrim !== undefined ? dialog.theme.modalScrim : VwaTheme.modalScrim
    }

    enter: Transition {
        enabled: !dialog.theme.reduceMotion
        ParallelAnimation {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 140; easing.type: Easing.OutCubic }
            NumberAnimation { property: "scale"; from: 0.96; to: 1.0; duration: 165; easing.type: Easing.OutBack; easing.overshoot: 1.08 }
        }
    }
    exit: Transition {
        enabled: !dialog.theme.reduceMotion
        ParallelAnimation {
            NumberAnimation { property: "opacity"; from: 1; to: 0; duration: 100; easing.type: Easing.InCubic }
            NumberAnimation { property: "scale"; from: 1.0; to: 0.96; duration: 100; easing.type: Easing.InCubic }
        }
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
            UiText {
                Layout.fillWidth: true
                theme: dialog.theme
                role: "title"
                text: dialog.title
                elide: Text.ElideRight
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
