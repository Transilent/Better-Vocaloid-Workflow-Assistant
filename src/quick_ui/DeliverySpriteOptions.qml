import QtQuick
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: options
    required property var page
    readonly property var draft: page.draft
    readonly property string preset: draft.pv_sprite_preset || "hajimi_bounce"
    enabled: !page.busy
    spacing: 6

    UiCheckBox {
        objectName: "deliverySpriteToggle"
        theme: page.theme
        switchStyle: true
        text: qsTr("启用会唱立绘 / 哈基米表情包")
        checked: !!options.draft.pv_sprite_enabled
        onToggled: page.controller.edit("pv_sprite_enabled", checked)
    }
    UiG2Rect {
        visible: !!options.draft.pv_sprite_enabled
        Layout.fillWidth: true
        implicitHeight: fields.implicitHeight + 20
        radius: page.theme.radiusLg
        fillColor: page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised
        ColumnLayout {
            id: fields
            anchors.fill: parent
            anchors.margins: 10
            spacing: 4
            UiComboBox {
                objectName: "deliverySpritePreset"
                Layout.fillWidth: true
                theme: page.theme
                model: [{value: "singing", label: qsTr("开口唱歌 (2图)")},
                        {value: "hajimi_bounce", label: qsTr("鬼畜 / 哈基米弹跳 (1–3图)")},
                        {value: "full_expression", label: qsTr("完整表情与眨眼 (4图)")}]
                currentIndex: Math.max(0, model.findIndex(row => row.value === options.preset))
                onActivated: page.controller.edit("pv_sprite_preset", currentValue)
            }
            Repeater {
                model: [{key: "pv_sprite_closed_path", label: qsTr("闭嘴 / 常态图")},
                        {key: "pv_sprite_open_path", label: qsTr("张嘴图")},
                        {key: "pv_sprite_high_path", label: qsTr("高音 / 夸张表情图")},
                        {key: "pv_sprite_blink_path", label: qsTr("眨眼图")}]
                delegate: RowLayout {
                    id: row
                    required property var modelData
                    required property int index
                    readonly property string path: options.draft[modelData.key] || ""
                    visible: index < 2 || options.preset === "full_expression"
                             || (index === 2 && options.preset === "hajimi_bounce")
                    Layout.fillWidth: true
                    DeliveryControls.Action {
                        objectName: row.modelData.key
                        quiet: true
                        leadingGlyph: "image_frame"
                        text: row.modelData.label
                        onClicked: {
                            picker.key = row.modelData.key
                            picker.title = row.modelData.label
                            picker.open()
                        }
                    }
                    DeliveryControls.Caption {
                        Layout.fillWidth: true
                        elide: Text.ElideMiddle
                        text: options.page.fileName(row.path)
                        fullPath: row.path
                    }
                    DeliveryControls.Action {
                        visible: !!row.path
                        text: qsTr("清除")
                        onClicked: options.page.controller.edit(row.modelData.key, "")
                    }
                }
            }
            UiCheckBox {
                theme: page.theme
                text: qsTr("按音符奇偶左右翻转")
                checked: !!options.draft.pv_sprite_flip_on_note
                onToggled: page.controller.edit("pv_sprite_flip_on_note", checked)
            }
            UiCheckBox {
                theme: page.theme
                text: qsTr("音符 / 节奏弹跳")
                checked: !!options.draft.pv_sprite_bounce_enabled
                onToggled: page.controller.edit("pv_sprite_bounce_enabled", checked)
            }
        }
    }
    VwaFileDialog {
        id: picker
        property string key
        nameFilters: ["PNG / JPG / WebP (*.png *.jpg *.jpeg *.webp)"]
        onChosen: file => page.controller.pick(key, file)
    }
}
