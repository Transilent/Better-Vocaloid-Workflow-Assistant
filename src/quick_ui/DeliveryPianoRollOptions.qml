import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: options
    required property var page
    readonly property var draft: page.draft
    readonly property bool useMidiVisualizer: !!draft.midivisualizer_available
        && draft.pv_pianoroll_engine === "midivisualizer"
    enabled: !page.busy
    spacing: 6

    UiCheckBox {
        objectName: "deliveryPianoRollToggle"
        visible: !page.handoff
        theme: page.theme
        switchStyle: true
        text: qsTr("启用音高卷帘")
        checked: !!options.draft.pv_pianoroll_enabled
        onToggled: page.controller.edit("pv_pianoroll_enabled", checked)
    }
    UiG2Rect {
        visible: page.handoff || !!options.draft.pv_pianoroll_enabled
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
                objectName: "deliveryPianoRollEngine"
                Layout.fillWidth: true
                theme: page.theme
                enabled: !page.busy && !!options.draft.midivisualizer_available
                model: [{value: "builtin", label: qsTr("内置 2D 卷帘（含 F0 滑音）")},
                        {value: "midivisualizer", label: qsTr("MIDIVisualizer 3D 瀑布流")}]
                currentIndex: options.useMidiVisualizer ? 1 : 0
                ToolTip.visible: hovered && !options.draft.midivisualizer_available
                ToolTip.delay: 300
                ToolTip.text: qsTr("请先安装或指定 MIDIVisualizer.exe 后再切换 3D 瀑布流引擎。")
                onActivated: page.controller.edit("pv_pianoroll_engine", currentValue)
            }
            UiComboBox {
                objectName: "deliveryPianoRollLayout"
                Layout.fillWidth: true
                theme: page.theme
                enabled: !page.busy && !options.useMidiVisualizer
                model: [{value: "scroll", label: qsTr("横卷钢琴卷帘")},
                        {value: "waterfall", label: qsTr("瀑布流落键")}]
                currentIndex: options.draft.pv_pianoroll_layout === "waterfall" ? 1 : 0
                onActivated: page.controller.edit("pv_pianoroll_layout", currentValue)
            }
            UiCheckBox {
                objectName: "deliveryPianoRollF0"
                theme: page.theme
                enabled: !page.busy && !options.useMidiVisualizer
                text: qsTr("叠加真实人声 F0 滑音曲线")
                checked: !!options.draft.pv_pianoroll_show_f0
                onToggled: page.controller.edit("pv_pianoroll_show_f0", checked)
            }
            Repeater {
                model: [{key: "pv_pianoroll_score_path", label: qsTr("选择乐谱"),
                         filter: qsTr("乐谱 (*.mid *.midi *.svp *.ustx)")},
                        {key: "pv_midivisualizer_path", label: "MIDIVisualizer.exe", filter: "*.exe"}]
                delegate: RowLayout {
                    id: row
                    required property var modelData
                    readonly property string path: options.draft[modelData.key] || ""
                    Layout.fillWidth: true
                    DeliveryControls.Action {
                        objectName: row.modelData.key
                        text: row.modelData.label
                        quiet: true
                        onClicked: {
                            picker.key = row.modelData.key
                            picker.title = row.modelData.label
                            picker.nameFilters = [row.modelData.filter]
                            picker.open()
                        }
                    }
                    DeliveryControls.Caption {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        elide: Text.ElideMiddle
                        text: options.page.fileName(row.path || (row.modelData.key === "pv_pianoroll_score_path"
                                                               ? options.draft.pianoroll_score || "" : ""))
                        fullPath: row.path
                    }
                    DeliveryControls.Action {
                        visible: !!row.path
                        text: qsTr("清除")
                        onClicked: options.page.controller.edit(row.modelData.key, "")
                    }
                }
            }
            DeliveryControls.Caption {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: options.draft.midivisualizer_available
                    ? (options.useMidiVisualizer
                       ? qsTr("当前使用 MIDIVisualizer 3D 瀑布流引擎（需 OpenGL 3.2，不含人声 F0 曲线）。")
                       : qsTr("已找到 MIDIVisualizer，可在上方切换至 3D 瀑布流引擎。"))
                    : qsTr("未安装 MIDIVisualizer（3D 瀑布流暂不可用），仍可使用内置 2D 卷帘。")
            }
            DeliveryControls.Action {
                objectName: "deliveryInstallMidiVisualizer"
                visible: !options.draft.midivisualizer_available
                quiet: true
                enabled: !page.busy
                text: qsTr("安装 MIDIVisualizer")
                onClicked: page.controller.installOptionalComponent("pv_midivisualizer")
            }
        }
    }
    VwaFileDialog {
        id: picker
        property string key
        onChosen: file => page.controller.pick(key, file)
    }
}
