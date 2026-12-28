import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

UiPopover {
    id: dialog
    objectName: "preparedStyleDialog"
    required property QtObject actions
    property var profile: ({})
    property string errorText: ""
    readonly property var operation: actions.preparedStyleAction
    readonly property bool busy: operation.busy === true && operation.jobId === profile.jobId
    readonly property var qualityLabels: ({
        high: qsTr("高"), medium: qsTr("中"), low: qsTr("低")
    })
    readonly property var metrics: [
        ["pitch", qsTr("音高")], ["onset", qsTr("起音")], ["connection", qsTr("衔接")],
        ["vibrato", qsTr("颤音")], ["release", qsTr("收腔")], ["loudness", qsTr("力度")],
        ["tension", qsTr("张力")], ["breathiness", qsTr("气声")], ["voicing", qsTr("发声强度")]
    ]
    width: Math.min(600, parent ? parent.width - 40 : 600)
    title: qsTr("收藏原唱风格…")
    pageScoped: !busy
    closePolicy: busy ? Popup.NoAutoClose : (Popup.CloseOnEscape | Popup.CloseOnPressOutside)
    showCloseButton: !busy

    function showProfile(value) {
        if (!value.available) return
        profile = value
        styleName.text = value.suggestedName
        styleTags.text = value.suggestedTags
        errorText = ""
        open()
        styleName.forceActiveFocus()
        styleName.selectAll()
    }

    Connections {
        target: dialog.actions
        function onPreparedStyleActionChanged() {
            const result = dialog.operation
            if (!dialog.opened || result.jobId !== dialog.profile.jobId || result.busy) return
            if (result.ok) dialog.close()
            else dialog.errorText = result.error || ""
        }
    }

    component Note: Label {
        Layout.fillWidth: true
        color: dialog.theme.muted
        font.pixelSize: 13
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
    }
    component Action: UiButton { theme: dialog.theme }

    contentItem: ColumnLayout {
        spacing: 10
        Note {
            text: qsTr("核心唱段 %1 · %2 个音符").arg(dialog.profile.spanText || "").arg(dialog.profile.noteCount || 0)
            color: dialog.theme.text
        }
        Flow {
            Layout.fillWidth: true
            spacing: 6
            UiBadge {
                theme: dialog.theme
                text: dialog.profile.sourcePurity === "mixed_vocal" ? qsTr("混合人声") : qsTr("独立主唱")
            }
            UiBadge {
                theme: dialog.theme
                text: qsTr("参考质量 %1").arg(dialog.qualityLabels[dialog.profile.qualityTier] || "")
            }
            Repeater {
                model: dialog.metrics.filter(row => ["pitch", "loudness", "tension", "breathiness", "voicing"].includes(row[0])
                    || (dialog.profile.summary || {})[row[0]])
                delegate: UiBadge {
                    required property var modelData
                    theme: dialog.theme
                    text: modelData[1] + " " + ((dialog.profile.summary || {})[modelData[0]] || "—")
                }
            }
        }
        Note {
            visible: !!dialog.profile.qualityNote
            text: dialog.profile.qualityNote || ""
            color: dialog.theme.warning
        }
        UiTextField {
            id: styleName
            objectName: "preparedStyleName"
            theme: dialog.theme; Layout.fillWidth: true
            placeholderText: qsTr("风格名称")
            Accessible.name: placeholderText
            maximumLength: 80
            enabled: !dialog.busy
        }
        UiTextField {
            id: styleTags
            objectName: "preparedStyleTags"
            theme: dialog.theme; Layout.fillWidth: true
            placeholderText: qsTr("标签（可选，逗号分隔）")
            Accessible.name: placeholderText
            enabled: !dialog.busy
        }
        Note {
            visible: !!dialog.errorText
            color: dialog.theme.warning
            text: dialog.errorText
        }
        Flow {
            Layout.fillWidth: true
            spacing: 8
            Action {
                quiet: true
                text: qsTr("取消")
                enabled: !dialog.busy
                onClicked: dialog.close()
            }
            Action {
                objectName: "preparedStyleLibrary"
                text: qsTr("在风格卡片库微调选段")
                enabled: !dialog.busy
                onClicked: {
                    const request = dialog.actions.openPreparedStyleLibrary(dialog.profile.jobId)
                    dialog.errorText = request.error || ""
                }
            }
            Action {
                objectName: "preparedStyleSave"
                primary: true
                text: dialog.profile.saved ? qsTr("已保存到个人风格库") : qsTr("保存到个人风格库")
                enabled: !dialog.busy && !dialog.profile.saved
                onClicked: {
                    const request = dialog.actions.savePreparedStyle(dialog.profile.jobId, styleName.text, styleTags.text)
                    dialog.errorText = request.error || ""
                }
            }
        }
    }
}
