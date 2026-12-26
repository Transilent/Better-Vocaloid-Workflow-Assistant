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
    width: Math.min(parent ? parent.width - 36 : 780, Math.round(780 * theme.scale))
    height: Math.min(parent ? parent.height - 36 : 580, Math.round(580 * theme.scale))

    function tr(message) { return controller.text(message) }
    function sync() {
        if (diagnostic.open && !visible)
            open()
        else if (!diagnostic.open && visible)
            close()
    }

    Component.onCompleted: sync()
    onDiagnosticChanged: sync()
    onClosed: if (diagnostic.open) controller.closeDiagnostics()

    Overlay.modal: Rectangle { color: Qt.rgba(dialog.theme.base.r, dialog.theme.base.g, dialog.theme.base.b, 0.82) }
    background: Rectangle {
        color: dialog.theme.surface
        radius: Math.round(10 * theme.scale)
        border.color: dialog.theme.line
    }
    contentItem: ColumnLayout {
        spacing: Math.round(8 * theme.scale)
        Text {
            Layout.fillWidth: true
            text: dialog.tr("问题排查与反馈")
            color: dialog.theme.text
            font.pixelSize: Math.round(18 * theme.scale)
            font.weight: Font.DemiBold
        }
        Rectangle {
            Layout.fillWidth: true
            radius: Math.round(8 * theme.scale)
            color: dialog.theme.raised
            border.color: dialog.theme.line
            implicitHeight: guideCol.implicitHeight + Math.round(16 * theme.scale)
            ColumnLayout {
                id: guideCol
                anchors.fill: parent
                anchors.margins: Math.round(8 * theme.scale)
                spacing: Math.round(4 * theme.scale)
                Text {
                    Layout.fillWidth: true
                    text: dialog.tr("遇到报错、卡住或闪退？点下方「导出反馈压缩包（.zip）」，通过「在线反馈」上传，或发到 QQ 群 490619616 / GitHub 即可。不会自动上传，已自动隐藏歌名、歌词、本地路径与账号隐私。")
                    color: dialog.theme.text
                    font.pixelSize: Math.round(12 * theme.scale)
                    wrapMode: Text.Wrap
                }
                Text {
                    Layout.fillWidth: true
                    text: dialog.tr("会用 Codex / Claude Code / Cursor 等本地 AI 工具？可点「复制 AI 排障提示词」直接粘贴给 AI，让它只读排查并生成给作者的精简反馈。")
                    color: dialog.theme.muted
                    font.pixelSize: Math.round(11 * dialog.theme.scale)
                    wrapMode: Text.Wrap
                }
            }
        }
        Text {
            Layout.fillWidth: true
            visible: dialog.diagnostic.busy
            text: dialog.tr("正在读取本机诊断…")
            color: dialog.theme.muted
            font.pixelSize: Math.round(12 * theme.scale)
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
                radius: Math.round(7 * theme.scale)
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
                font.pixelSize: Math.round(11 * theme.scale)
                padding: Math.round(10 * theme.scale)
                background: null
                Accessible.name: dialog.tr("本机诊断摘要正文")
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: (dialog.diagnostic.message || "").length > 0 || !!(dialog.diagnostic.bundlePath || "")
            spacing: Math.round(8 * theme.scale)
            Text {
                objectName: "diagnosticsNotice"
                Layout.fillWidth: true
                text: dialog.diagnostic.message || ""
                visible: text.length > 0
                color: dialog.theme.accent
                font.pixelSize: Math.round(11 * theme.scale)
                wrapMode: Text.Wrap
            }
            UiButton {
                objectName: "revealExportedBundle"
                visible: !!(dialog.diagnostic.bundlePath || "")
                theme: dialog.theme
                quiet: true
                leadingGlyph: "folder"
                text: dialog.tr("定位压缩包")
                onClicked: dialog.controller.revealExportedBundle()
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Math.round(7 * dialog.theme.scale)
            UiButton {
                objectName: "exportDiagnosticsBundle"
                theme: dialog.theme
                primary: true
                text: dialog.tr("导出反馈压缩包（.zip）")
                helpText: dialog.tr("打包近期错误记录与环境信息（已自动隐藏隐私），适合直接发给作者排查。")
                enabled: !dialog.diagnostic.busy && !!dialog.diagnostic.text
                onClicked: exportBundleDialog.open()
            }
            UiButton {
                objectName: "copyLocalAgentPrompt"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("复制 AI 排障提示词")
                helpText: dialog.tr("复制含 VWA 4.x 目录说明与当前摘要的只读排查提示词，粘贴给本地 AI 工具使用。")
                enabled: !dialog.diagnostic.busy && !!dialog.diagnostic.text
                onClicked: dialog.controller.copyAgentPrompt()
            }
            UiButton {
                objectName: "copyDiagnostics"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("复制摘要")
                enabled: !dialog.diagnostic.busy && !!dialog.diagnostic.text
                onClicked: dialog.controller.copyDiagnostics()
            }
            UiButton {
                objectName: "openDiagnosticLogs"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("日志目录")
                onClicked: dialog.controller.openDiagnosticLogs()
            }
            UiButton {
                objectName: "diagnosticsFeedback"
                theme: dialog.theme
                quiet: true
                leadingGlyph: "external"
                text: dialog.tr("在线反馈")
                helpText: dialog.tr("打开在线反馈页（自动预填版本号、算力后端与报错阶段），可直接上传导出的 .zip 诊断包。")
                onClicked: dialog.controller.openFailureFeedback("app_diagnostics")
            }
            Item { Layout.fillWidth: true }
            UiButton {
                objectName: "refreshDiagnostics"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("刷新")
                enabled: !dialog.diagnostic.busy
                onClicked: dialog.controller.refreshDiagnostics()
            }
            UiButton {
                id: closeButton
                objectName: "closeDiagnostics"
                theme: dialog.theme
                quiet: true
                text: dialog.tr("关闭")
                onClicked: dialog.close()
            }
        }
    }
    VwaFileDialog {
        id: exportBundleDialog
        title: dialog.tr("保存脱敏诊断包")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "zip"
        nameFilters: [dialog.tr("ZIP 压缩包 (*.zip)")]
        onChosen: f => dialog.controller.exportDiagnosticsBundle(f)
    }

    onOpened: closeButton.forceActiveFocus()
}
