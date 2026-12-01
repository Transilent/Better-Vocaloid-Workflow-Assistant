import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: bar
    objectName: "roformerRuntimeStatusRow"
    required property QtObject theme
    required property QtObject controller
    required property var health
    property bool idle: true
    Layout.fillWidth: true
    spacing: 7

    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Repeater {
            model: [{key: "cuda", label: "NVIDIA CUDA", note: "用 NVIDIA 显卡加速。"},
                    {key: "cpu", label: "CPU", note: "用处理器分离。可与显卡版本同时保留。"}]
            delegate: UiButton {
                required property var modelData
                readonly property bool installed: (bar.health.runtimes || {})[modelData.key] === "ready"
                    || bar.health.ready_runtime === modelData.key
                objectName: "roformerStatus_" + modelData.key
                theme: bar.theme
                selected: bar.controller.runtime === modelData.key
                enabled: bar.idle
                leadingGlyph: installed ? "check_circle" : ""
                text: modelData.label + " · " + bar.controller.text(installed ? "已安装" : "未安装")
                helpText: bar.controller.text(modelData.note)
                onClicked: bar.controller.setRuntime(modelData.key)
            }
        }
        Item { Layout.fillWidth: true }
    }
    Label {
        Layout.fillWidth: true
        text: bar.controller.text("两种版本可同时保留，按本机硬件切换即可。")
        color: bar.theme.muted
        font.pixelSize: bar.theme.fontSm
        wrapMode: Text.Wrap
    }
}
