import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

// Consolidated shell-level exit confirmation dialogs (safe save & exit,
// unsaved chorus draft guard, active background operation guard).
Item {
    id: root
    property QtObject theme: VwaTheme
    required property var shell
    required property QtObject controller

    readonly property alias safeExitDialog: safeExit
    readonly property alias chorusExitDialog: chorusExit
    readonly property alias activeTaskExitDialog: activeExit
    readonly property bool anyExitDialogVisible: safeExit.visible || chorusExit.visible || activeExit.visible

    function openSafeExit() { safeExit.open() }
    function openChorusExit() { shell.confirmExit(chorusExit) }
    function openActiveTaskExit() { shell.confirmExit(activeExit) }

    UiDialog {
        id: safeExit
        pageScoped: false
        objectName: "safeExitDialog"
        theme: root.theme
        title: root.controller.text("安全保存并退出")
        standardButtons: Dialog.NoButton
        ColumnLayout {
            width: Math.min(380, root.shell.width - 72)
            spacing: 12
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: root.controller.text("将立即保存当前全部草稿与修音工程，安全收尾正在运行的后台任务后退出。")
                color: root.theme.text
                font.pixelSize: root.theme.fontBody
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                UiButton {
                    theme: root.theme
                    quiet: true
                    text: root.controller.text("仅保存不退出")
                    onClicked: {
                        root.controller.saveAllAndFlush()
                        safeExit.close()
                    }
                }
                Item { Layout.fillWidth: true }
                UiButton {
                    theme: root.theme
                    text: root.controller.text("取消")
                    onClicked: {
                        root.shell.pendingExitConfirmation = false
                        safeExit.close()
                    }
                }
                UiButton {
                    objectName: "safeExitConfirmButton"
                    theme: root.theme
                    primary: true
                    text: root.controller.text("保存并退出")
                    onClicked: {
                        safeExit.close()
                        if (root.controller.safeSaveAndClose())
                            root.shell.discardChorusOnExit = true
                    }
                }
            }
        }
        onRejected: root.shell.pendingExitConfirmation = false
    }

    UiDialog {
        id: chorusExit
        pageScoped: false
        objectName: "chorusExitDialog"
        theme: root.theme
        title: root.controller.text("修音工程有未保存修改")
        standardButtons: Dialog.NoButton
        ColumnLayout {
            width: Math.min(380, root.shell.width - 72)
            spacing: 12
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: root.controller.text("建议先自动保存修音工程与各页草稿后再退出，避免丢失进度。")
                color: root.theme.text
                font.pixelSize: root.theme.fontBody
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                UiButton {
                    theme: root.theme
                    quiet: true
                    text: root.controller.text("放弃修改")
                    onClicked: {
                        root.shell.discardChorusOnExit = true
                        chorusExit.close()
                        if (root.controller.discardChorusAndConfirmClose())
                            root.shell.close()
                    }
                }
                Item { Layout.fillWidth: true }
                UiButton {
                    theme: root.theme
                    text: root.controller.text("取消")
                    onClicked: {
                        root.shell.closingAfterTask = false
                        root.controller.cancelPendingExit()
                        chorusExit.close()
                    }
                }
                UiButton {
                    objectName: "chorusSaveAndExitButton"
                    theme: root.theme
                    primary: true
                    text: root.controller.text("保存并退出")
                    onClicked: {
                        chorusExit.close()
                        if (root.controller.safeSaveAndClose())
                            root.shell.discardChorusOnExit = true
                    }
                }
            }
        }
        onRejected: {
            root.shell.closingAfterTask = false
            root.shell.pendingExitConfirmation = false
            root.controller.cancelPendingExit()
        }
    }

    UiDialog {
        id: activeExit
        pageScoped: false
        objectName: "activeTaskExitDialog"
        theme: root.theme
        closePolicy: Popup.CloseOnEscape
        width: Math.min((parent ? parent.width : root.shell.width) - 36, Math.round(430 * root.theme.scale))
        height: exitBody.implicitHeight + topPadding + bottomPadding
        padding: Math.round(16 * root.theme.scale)
        contentItem: Column {
            id: exitBody
            spacing: Math.round(12 * root.theme.scale)
            Text {
                width: activeExit.availableWidth
                text: root.controller.text("任务正在运行")
                color: root.theme.text
                font.pixelSize: Math.round(16 * root.theme.scale)
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
            }
            Text {
                width: activeExit.availableWidth
                text: root.controller.text("可以继续等待，或安全保存各页草稿并在收尾当前任务后退出。")
                wrapMode: Text.WordWrap
                color: root.theme.text
                font.pixelSize: Math.round(14 * root.theme.scale)
            }
            RowLayout {
                width: activeExit.availableWidth
                spacing: 8
                UiButton {
                    objectName: "activeTaskCancelAndExit"
                    theme: root.theme
                    quiet: true
                    text: root.controller.text("直接取消退出")
                    onClicked: {
                        activeExit.close()
                        root.controller.cancelAndClose()
                    }
                }
                Item { Layout.fillWidth: true }
                UiButton {
                    objectName: "activeTaskSafeSaveExit"
                    theme: root.theme
                    text: root.controller.text("安全保存并退出")
                    onClicked: {
                        activeExit.close()
                        if (root.controller.safeSaveAndClose())
                            root.shell.discardChorusOnExit = true
                    }
                }
                UiButton {
                    id: keepRunning
                    objectName: "activeTaskKeepRunning"
                    theme: root.theme
                    primary: true
                    text: root.controller.text("继续等待")
                    onClicked: {
                        root.shell.closingAfterTask = false
                        root.shell.pendingExitConfirmation = false
                        root.controller.cancelPendingExit()
                        activeExit.close()
                    }
                }
            }
        }
        onRejected: {
            root.shell.closingAfterTask = false
            root.shell.pendingExitConfirmation = false
            root.controller.cancelPendingExit()
        }
        onOpened: keepRunning.forceActiveFocus()
    }
}
