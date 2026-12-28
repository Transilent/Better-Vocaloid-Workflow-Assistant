import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

UiPopover {
    id: dialog
    objectName: "preparedImportDialog"
    property var plan: ({})
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    title: qsTr("确认带入的文件")
    width: parent ? Math.min(parent.width - 40, 540 * theme.scale) : 540

    function showPlan(value) {
        if (value.files && value.files.length > 0) {
            plan = value
            open()
        }
    }

    contentItem: ColumnLayout {
        spacing: 10
        Label {
            objectName: "preparedImportProject"
            Layout.fillWidth: true
            text: qsTr("来源工程：%1").arg(dialog.plan.title || "")
            textFormat: Text.PlainText
            elide: Text.ElideRight
            color: dialog.theme.text
            font.bold: true
            HoverHandler { id: projectHover }
            ToolTip.visible: projectHover.hovered && !!dialog.plan.job
            ToolTip.text: dialog.plan.job || ""
        }
        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(fileRows.implicitHeight + 4, 260 * dialog.theme.scale)
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            Column {
                id: fileRows
                width: parent.width
                spacing: 8
                Repeater {
                    model: dialog.plan.files || []
                    Label {
                        required property var modelData
                        objectName: "preparedImportFile"
                        width: fileRows.width
                        text: [modelData.role === "instrumental" ? qsTr("伴奏")
                                : modelData.role === "score" ? qsTr("参考谱") : qsTr("人声"),
                               modelData.name,
                               modelData.stage === "chorus" ? qsTr("修音")
                                : modelData.stage === "tuning" ? qsTr("校对与快速调教") : qsTr("准备")].join(" · ")
                        color: dialog.theme.text
                        textFormat: Text.PlainText
                        wrapMode: Text.WrapAnywhere
                        HoverHandler { id: fileHover }
                        ToolTip.visible: fileHover.hovered
                        ToolTip.text: modelData.path
                    }
                }
            }
        }
        RowLayout {
            Layout.alignment: Qt.AlignRight
            UiButton { theme: dialog.theme; objectName: "cancelPreparedImport"; text: qsTr("取消"); onClicked: dialog.reject() }
            UiButton {
                theme: dialog.theme
                objectName: "confirmPreparedImport"
                primary: true
                text: qsTr("带入这些文件")
                onClicked: dialog.accept()
            }
        }
    }
}
