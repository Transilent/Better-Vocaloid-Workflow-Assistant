import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: banner
    objectName: "recoveryBanner"
    required property QtObject theme
    required property QtObject controller
    readonly property QtObject recovery: controller ? controller.recovery : null
    readonly property bool mixdownPriority: controller && controller.route === "audio_mixdown" && !!recovery && recovery.hasMixdownDraft
    readonly property bool showChorus: !controller || !controller.support || !controller.support.settings || controller.support.settings.show_chorus_workspace !== false
    readonly property bool chorusTarget: !mixdownPriority && showChorus && !!recovery && recovery.hasChorusDraft
    readonly property bool mixdownTarget: !chorusTarget && !!recovery && recovery.hasMixdownDraft
    readonly property bool active: chorusTarget || mixdownTarget
    readonly property string workspaceTag: chorusTarget ? controller.text("真人人声修音") : controller.text("混音")
    readonly property string draftLabel: chorusTarget
        ? (recovery ? recovery.chorusDraftLabel : "")
        : (recovery ? recovery.mixdownDraftLabel : "")

    visible: active
    Layout.fillWidth: true
    implicitHeight: active ? row.implicitHeight + Math.round(14 * theme.scale) : 0
    color: theme.glassElevated !== undefined ? theme.glassElevated : theme.raised
    border.width: 0

    Rectangle {
        visible: banner.theme.glassEnabled === true
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0.0; color: banner.theme.glassSheenTop }
            GradientStop { position: 1.0; color: "transparent" }
        }
    }
    Rectangle {
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: 3
        color: banner.theme.attention
    }
    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: 1
        color: banner.theme.glassSpecular !== undefined ? banner.theme.glassSpecular : "transparent"
    }
    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 1
        color: banner.theme.glassBorderSubtle !== undefined ? banner.theme.glassBorderSubtle : theme.line
    }

    RowLayout {
        id: row
        anchors.fill: parent
        anchors.leftMargin: Math.round(14 * banner.theme.scale)
        anchors.rightMargin: Math.round(14 * banner.theme.scale)
        spacing: Math.round(10 * banner.theme.scale)

        Rectangle {
            width: Math.round(8 * banner.theme.scale)
            height: width
            radius: width / 2
            color: banner.theme.attention
        }

        Label {
            Layout.fillWidth: true
            text: banner.controller.text("检测到上次退出前有未保存的进度")
                + "（" + banner.workspaceTag + "）"
                + (banner.draftLabel ? "：" + banner.draftLabel : "")
            color: banner.theme.text
            font.pixelSize: banner.theme.fontSm
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }

        UiButton {
            objectName: "recoveryRestoreButton"
            theme: banner.theme
            primary: true
            implicitHeight: Math.round(28 * banner.theme.scale)
            text: banner.controller.text("恢复草稿")
            onClicked: {
                if (banner.chorusTarget) {
                    banner.recovery.restoreChorusDraft()
                } else if (banner.mixdownTarget) {
                    banner.recovery.restoreMixdownDraft()
                }
            }
        }

        UiButton {
            objectName: "recoveryDiscardButton"
            theme: banner.theme
            quiet: true
            implicitHeight: Math.round(28 * banner.theme.scale)
            text: banner.controller.text("丢弃")
            onClicked: discardConfirm.open()
        }
    }

    UiDialog {
        id: discardConfirm
        objectName: "recoveryDiscardDialog"
        theme: banner.theme
        title: banner.controller.text("确认丢弃未保存草稿")
        width: Math.min(420, (Overlay.overlay ? Overlay.overlay.width : 800) - 48)
        contentItem: ColumnLayout {
            spacing: 12
            Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                color: banner.theme.text
                font.pixelSize: banner.theme.fontBody
                text: banner.controller.text("丢弃后将永久删除上次退出前的未保存草稿（{0}），无法撤销。").replace("{0}", banner.workspaceTag)
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                UiButton {
                    theme: banner.theme
                    text: banner.controller.text("取消")
                    onClicked: discardConfirm.close()
                }
                UiButton {
                    objectName: "recoveryDiscardConfirmButton"
                    theme: banner.theme
                    destructive: true
                    text: banner.controller.text("确认丢弃")
                    onClicked: {
                        discardConfirm.close()
                        if (banner.chorusTarget)
                            banner.recovery.discardChorusDraft()
                        else if (banner.mixdownTarget)
                            banner.recovery.discardMixdownDraft()
                    }
                }
            }
        }
    }
}
