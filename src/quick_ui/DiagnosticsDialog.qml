import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Dialog {
    id: dialog
    objectName: "diagnosticsDialog"
    required property QtObject theme
    required property QtObject controller
    readonly property var diagnostic: controller.diagnostics
    parent: Overlay.overlay
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape
    padding: Math.round(16 * theme.scale)
    anchors.centerIn: parent
    width: Math.min(parent ? parent.width - 36 : 760, Math.round(760 * theme.scale))
    height: Math.min(parent ? parent.height - 36 : 580, Math.round(580 * theme.scale))

    function tr(message) { return controller.text(message) }
    function sync() {
        if (diagnostic.open && !opened)
            open()
        else if (!diagnostic.open && opened)
            close()
    }

    Component.onCompleted: sync()
    onDiagnosticChanged: sync()
    onClosed: if (diagnostic.open) controller.closeDiagnostics()

    Overlay.modal: Rectangle { color: Qt.rgba(dialog.theme.base.r, dialog.theme.base.g, dialog.theme.base.b, 0.82) }
    background: Rectangle {
        color: dialog.theme.surface
        radius: Math.round(10 * dialog.theme.scale)
        border.color: dialog.theme.line
    }
    contentItem: ColumnLayout {
        spacing: Math.round(8 * dialog.theme.scale)
        Text {
            Layout.fillWidth: true
            text: dialog.tr("本机诊断摘要")
            color: dialog.theme.text
            font.pixelSize: Math.round(18 * dialog.theme.scale)
            font.weight: Font.DemiBold
        }
        Text {
            Layout.fillWidth: true
            text: dialog.tr("包含当前操作和近期技术事件；不会上传，也不包含项目路径、歌词或账号。")
            color: dialog.theme.muted
            font.pixelSize: Math.round(12 * dialog.theme.scale)
            wrapMode: Text.Wrap
        }
        Text {
            Layout.fillWidth: true
            visible: dialog.diagnostic.busy
            text: dialog.tr("正在读取本机诊断…")
            color: dialog.theme.muted
            font.pixelSize: Math.round(12 * dialog.theme.scale)
        }
        ScrollView {
            id: summary
            objectName: "diagnosticsScroll"
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            background: Rectangle {
                color: dialog.theme.base
                radius: Math.round(7 * dialog.theme.scale)
                border.color: dialog.theme.line
            }
            UiTextArea {
                theme: dialog.theme
                objectName: "diagnosticsText"
                width: summary.availableWidth
                text: dialog.diagnostic.text || ""
                readOnly: true
                selectByMouse: true
                selectByKeyboard: true
                wrapMode: TextEdit.WrapAnywhere
                textFormat: TextEdit.PlainText
                color: dialog.theme.text
                selectionColor: dialog.theme.accent
                selectedTextColor: dialog.theme.base
                font.family: "Consolas"
                font.pixelSize: Math.round(11 * dialog.theme.scale)
                padding: Math.round(10 * dialog.theme.scale)
                background: null
                Accessible.name: dialog.tr("本机诊断摘要正文")
            }
        }
        Text {
            objectName: "diagnosticsNotice"
            Layout.fillWidth: true
            text: dialog.diagnostic.message || ""
            visible: text.length > 0
            color: dialog.theme.muted
            font.pixelSize: Math.round(11 * dialog.theme.scale)
            wrapMode: Text.Wrap
        }
        Flow {
            Layout.fillWidth: true
            spacing: Math.round(7 * dialog.theme.scale)
            UiButton {
                objectName: "copyDiagnostics"
                theme: dialog.theme
                text: dialog.tr("复制摘要")
                enabled: !dialog.diagnostic.busy && !!dialog.diagnostic.text
                onClicked: dialog.controller.copyDiagnostics()
            }
            UiButton {
                objectName: "copyLocalAgentPrompt"
                theme: dialog.theme
                text: dialog.tr("复制本地 Agent 排障提示")
                enabled: !dialog.diagnostic.busy && !!dialog.diagnostic.text
                onClicked: dialog.controller.copyAgentPrompt()
            }
            UiButton {
                objectName: "previewIssuePackage"
                theme: dialog.theme
                primary: true
                text: dialog.tr("预览并导出 Issue 包")
                enabled: !dialog.diagnostic.busy && !!dialog.diagnostic.text
                onClicked: issueDialog.open()
            }
            UiButton {
                objectName: "exportDiagnosticsBundle"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("导出诊断包…")
                enabled: !dialog.diagnostic.busy && !!dialog.diagnostic.text
                onClicked: exportBundleDialog.open()
            }
            UiButton {
                objectName: "refreshDiagnostics"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("刷新摘要")
                enabled: !dialog.diagnostic.busy
                onClicked: dialog.controller.refreshDiagnostics()
            }
            UiButton {
                objectName: "openDiagnosticLogs"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("打开日志目录")
                onClicked: dialog.controller.openDiagnosticLogs()
            }
            UiButton {
                objectName: "diagnosticsFeedback"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("GitHub 反馈")
                onClicked: dialog.controller.openFeedback()
            }
            UiButton {
                id: closeButton
                objectName: "closeDiagnostics"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("关闭")
                onClicked: dialog.controller.closeDiagnostics()
            }
        }
    }
    FileDialog {
        id: exportBundleDialog
        title: dialog.tr("保存脱敏诊断包")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "zip"
        nameFilters: [dialog.tr("ZIP 压缩包 (*.zip)")]
        onAccepted: { const f = selectedFile; Qt.callLater(() => dialog.controller.exportDiagnosticsBundle(f)) }
    }
    UiDialog {
        id: issueDialog
        objectName: "issuePackageDialog"
        theme: dialog.theme
        title: dialog.tr("预览并导出 Issue 包")
        width: Math.min(parent ? parent.width - 36 : 680, Math.round(680 * theme.scale))
        height: Math.min(parent ? parent.height - 36 : 520, Math.round(520 * theme.scale))
        readonly property var receipt: dialog.controller.issue
        readonly property bool reviewing: !!receipt.preview
        onClosed: {
            dialog.controller.clearIssuePreview()
            reproduction.text = ""
            suggestedChange.text = ""
            rollback.text = ""
        }
        onOpened: reproduction.forceActiveFocus()
        contentItem: ColumnLayout {
            spacing: 8
            Label {
                Layout.fillWidth: true
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                color: dialog.theme.muted
                text: issueDialog.reviewing
                    ? dialog.tr("将按此预览保存 UTF-8 JSON（{0} 字节）。").replace("{0}", issueDialog.receipt.size)
                    : dialog.tr("仅包含结构化诊断和手动填写的文字。请概述故障，避开账号、凭据、路径、歌词和工程内容。")
            }
            StackLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                currentIndex: issueDialog.reviewing ? 1 : 0
                ScrollView {
                    contentWidth: availableWidth
                    clip: true
                    ColumnLayout {
                        width: parent.width
                        Label { text: dialog.tr("复现步骤"); color: dialog.theme.text }
                        UiTextArea {
                            id: reproduction
                            objectName: "issueReproduction"
                            Accessible.name: dialog.tr("复现步骤")
                            Layout.fillWidth: true
                            Layout.preferredHeight: 72
                            theme: dialog.theme
                            color: dialog.theme.text
                            wrapMode: TextEdit.Wrap
                        }
                        Label { text: dialog.tr("修改建议"); color: dialog.theme.text }
                        UiTextArea {
                            id: suggestedChange
                            objectName: "issueSuggestedChange"
                            Accessible.name: dialog.tr("修改建议")
                            Layout.fillWidth: true
                            Layout.preferredHeight: 72
                            theme: dialog.theme
                            color: dialog.theme.text
                            wrapMode: TextEdit.Wrap
                        }
                        Label { text: dialog.tr("回滚方式"); color: dialog.theme.text }
                        UiTextArea {
                            id: rollback
                            objectName: "issueRollback"
                            Accessible.name: dialog.tr("回滚方式")
                            Layout.fillWidth: true
                            Layout.preferredHeight: 72
                            theme: dialog.theme
                            color: dialog.theme.text
                            wrapMode: TextEdit.Wrap
                        }
                    }
                }
                ScrollView {
                    id: issueScroll
                    contentWidth: availableWidth
                    clip: true
                    UiTextArea {
                        objectName: "issuePackagePreview"
                        width: issueScroll.availableWidth
                        Accessible.name: dialog.tr("Issue 包正文")
                        theme: dialog.theme
                        color: dialog.theme.text
                        readOnly: true
                        selectByMouse: true
                        wrapMode: TextEdit.WrapAnywhere
                        textFormat: TextEdit.PlainText
                        text: issueDialog.receipt.preview
                    }
                }
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                color: dialog.theme.text
                visible: !!text
                text: issueDialog.receipt.message
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                UiButton {
                    theme: dialog.theme
                    text: dialog.tr("关闭")
                    onClicked: issueDialog.close()
                }
                UiButton {
                    theme: dialog.theme
                    visible: issueDialog.reviewing
                    text: dialog.tr("返回编辑")
                    onClicked: dialog.controller.clearIssuePreview()
                }
                UiButton {
                    objectName: "buildIssuePreview"
                    theme: dialog.theme
                    primary: true
                    visible: !issueDialog.reviewing
                    text: dialog.tr("生成预览")
                    onClicked: dialog.controller.previewIssue(reproduction.text, suggestedChange.text, rollback.text)
                }
                UiButton {
                    objectName: "saveIssuePackage"
                    theme: dialog.theme
                    primary: true
                    visible: issueDialog.reviewing
                    text: dialog.tr("保存本地 JSON…")
                    onClicked: saveIssueDialog.open()
                }
            }
        }
        FileDialog {
            id: saveIssueDialog
            objectName: "issueSaveFileDialog"
            title: dialog.tr("保存本地 Issue 包")
            fileMode: FileDialog.SaveFile
            defaultSuffix: "json"
            nameFilters: ["JSON (*.json)"]
            onAccepted: dialog.controller.exportIssue(selectedFile)
        }
    }

    onOpened: closeButton.forceActiveFocus()
}
