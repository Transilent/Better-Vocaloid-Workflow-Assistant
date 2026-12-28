import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

UiInspectorDrawer {
    id: sheet
    objectName: editable ? "shortcutSettingsDialog" : "shortcutSheetDialog"
    required property QtObject controller
    property bool editable: false
    property string recording: ""
    property string feedback: ""
    preferredWidth: 560
    closePolicy: recording ? Popup.NoAutoClose : Popup.CloseOnEscape
    title: controller.text(editable ? "键盘快捷键" : "快捷键速查")

    function stopRecording() {
        recording = ""
        controller.setShortcutRecording(false)
    }
    onClosed: {
        stopRecording()
        feedback = ""
    }

    contentItem: ColumnLayout {
        spacing: 10
        Label {
            visible: sheet.editable
            Layout.fillWidth: true
            color: sheet.theme.muted
            text: sheet.controller.text("点击一个键位，然后按下想使用的新组合。")
            wrapMode: Text.Wrap
        }
        ScrollView {
            id: list
            Layout.fillWidth: true; Layout.fillHeight: true
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: list.availableWidth
                spacing: 10
                Repeater {
                    model: sheet.controller.shortcutGroups
                    UiGroupedSection {
                        required property var modelData
                        Layout.fillWidth: true
                        theme: sheet.theme
                        title: modelData.group
                        Repeater {
                            model: modelData.items
                            UiSettingRow {
                                id: shortcutRow
                                required property var modelData
                                objectName: "shortcutRow_" + modelData.id
                                Layout.fillWidth: true
                                theme: sheet.theme
                                title: modelData.desc
                                action: UiButton {
                                    id: binding
                                    objectName: "shortcutKey_" + shortcutRow.modelData.id
                                    theme: sheet.theme
                                    quiet: true
                                    selected: sheet.recording === shortcutRow.modelData.id
                                    enabled: sheet.editable && shortcutRow.modelData.editable
                                    text: selected ? sheet.controller.text("请按键…") : shortcutRow.modelData.keys
                                    onClicked: {
                                        sheet.feedback = ""
                                        sheet.recording = shortcutRow.modelData.id
                                        sheet.controller.setShortcutRecording(true)
                                        forceActiveFocus()
                                    }
                                    Keys.priority: Keys.BeforeItem
                                    Keys.onShortcutOverride: event => {
                                        if (binding.selected) event.accepted = true
                                    }
                                    Keys.onPressed: event => {
                                        if (!binding.selected || event.isAutoRepeat) return
                                        event.accepted = true
                                        if (event.key === Qt.Key_Escape) {
                                            sheet.stopRecording()
                                            return
                                        }
                                        sheet.feedback = sheet.controller.recordShortcut(shortcutRow.modelData.id,
                                                                                      event.key, event.modifiers)
                                        if (!sheet.feedback) sheet.stopRecording()
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        Label {
            visible: !!text
            Layout.fillWidth: true
            text: sheet.feedback
            color: sheet.theme.warning
            wrapMode: Text.Wrap
        }
        RowLayout {
            Layout.fillWidth: true
            Item { Layout.fillWidth: true }
            UiButton {
                theme: sheet.theme
                visible: sheet.editable
                text: sheet.controller.text("恢复默认")
                onClicked: { sheet.stopRecording(); sheet.feedback = sheet.controller.resetShortcuts() }
            }
            UiButton {
                theme: sheet.theme; primary: true
                text: sheet.controller.text("完成")
                onClicked: sheet.close()
            }
        }
    }
}
