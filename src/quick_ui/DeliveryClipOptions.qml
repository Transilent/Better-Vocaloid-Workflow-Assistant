import QtQuick
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: options
    required property var page
    readonly property var draft: page.draft
    readonly property bool voice: draft.pv_clip_mode === "vocal_switch"
    enabled: !page.busy
    spacing: 6

    UiCheckBox {
        objectName: "deliveryClipToggle"
        visible: !page.handoff
        theme: page.theme
        switchStyle: true
        text: qsTr("启用音符切片（关闭动态立绘）")
        checked: !!options.draft.pv_clip_enabled
        onToggled: page.controller.edit("pv_clip_enabled", checked)
    }
    UiG2Rect {
        visible: page.handoff || !!options.draft.pv_clip_enabled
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
                objectName: "deliveryClipMode"
                Layout.fillWidth: true
                theme: page.theme
                model: [{value: "alternate", label: qsTr("音符交替")},
                        {value: "pitch_map", label: qsTr("按音高映射")},
                        {value: "sequential", label: qsTr("顺序轮换")},
                        {value: "vocal_switch", label: qsTr("人声开合切换")}]
                currentIndex: Math.max(0, model.findIndex(row => row.value === options.draft.pv_clip_mode))
                onActivated: page.controller.edit("pv_clip_mode", currentValue)
            }
            UiComboBox {
                objectName: "deliveryClipSustain"
                Layout.fillWidth: true
                theme: page.theme
                model: [{value: "exact", label: qsTr("按音符时长")},
                        {value: "extend_to_next", label: qsTr("延长至下一音符")},
                        {value: "hold_last_frame", label: qsTr("片段不足时定格末帧")}]
                currentIndex: Math.max(0, model.findIndex(row => row.value === options.draft.pv_clip_sustain))
                onActivated: page.controller.edit("pv_clip_sustain", currentValue)
            }
            Repeater {
                model: 4
                delegate: RowLayout {
                    id: row
                    required property int index
                    readonly property string key: "pv_clip_source_" + (index + 1)
                    readonly property string path: options.draft[key] || ""
                    readonly property string label: options.voice && index < 2
                        ? (index === 0 ? qsTr("闭嘴视频") : qsTr("张嘴视频")) : qsTr("视频片段 %1").arg(index + 1)
                    visible: !options.voice || index < 2 || !!path
                    Layout.fillWidth: true
                    DeliveryControls.Action {
                        objectName: row.key
                        quiet: true
                        leadingGlyph: "nav_video"
                        text: row.label
                        onClicked: {
                            picker.key = row.key
                            picker.title = row.label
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
                        onClicked: options.page.controller.edit(row.key, "")
                    }
                }
            }
            UiCheckBox {
                theme: page.theme
                text: qsTr("按音符奇偶左右翻转")
                checked: !!options.draft.pv_clip_flip_on_note
                onToggled: page.controller.edit("pv_clip_flip_on_note", checked)
            }
        }
    }
    VwaFileDialog {
        id: picker
        property string key
        nameFilters: [qsTr("视频文件 (*.mp4 *.mkv *.mov *.webm *.avi)")]
        onChosen: file => page.controller.pick(key, file)
    }
}
