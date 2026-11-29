import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: bar
    objectName: "roformerOnnxStatusPanel"
    required property QtObject theme
    required property QtObject controller
    required property var health
    property bool idle: true
    spacing: 8
    readonly property var recommendation: health.recommendation || ({})
    readonly property real availableVram: recommendation.vram_gib ?? recommendation.max_dedicated_vram_gib ?? 0
    readonly property bool vramRisk: controller.onnxPrecision === "fp16" && availableVram > 0 && availableVram < 11

    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Repeater {
            model: [
                {key: "fp16_10s", label: "10 秒分段", memory: "8 GB 及以下显存", note: "较省显存，分离更稳定。"},
                {key: "fp16", label: "20 秒分段", memory: "12 GB 及以上显存", note: "适合长乐句，分段过渡更连贯。"}
            ]
            delegate: UiButton {
                id: choice
                required property var modelData
                readonly property bool installed: (bar.health.precisions || {})[modelData.key] === "ready"
                readonly property bool recommended: bar.recommendation.recommend_onnx === true
                    && bar.recommendation.recommended_precision === modelData.key
                objectName: "roformerOnnxStatus_" + modelData.key
                Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredWidth: 1
                theme: bar.theme
                selected: bar.controller.onnxPrecision === modelData.key
                enabled: bar.idle
                text: bar.controller.text(modelData.label)
                helpText: bar.controller.text(modelData.memory) + " · " + bar.controller.text(modelData.note)
                Accessible.description: helpText
                onClicked: bar.controller.setOnnxPrecision(modelData.key)
                contentItem: ColumnLayout {
                    spacing: 5
                    RowLayout {
                        Layout.fillWidth: true; spacing: 4
                        Label {
                            Layout.fillWidth: true
                            text: choice.text; font: choice.font; color: bar.theme.text
                        }
                        UiBadge {
                            theme: bar.theme; visible: choice.recommended
                            text: bar.controller.text("推荐"); ink: bar.theme.accent
                        }
                    }
                    Label {
                        Layout.fillWidth: true
                        text: bar.controller.text(choice.modelData.memory)
                        color: bar.theme.text; font.pixelSize: bar.theme.fontSm; wrapMode: Text.Wrap
                    }
                    Label {
                        Layout.fillWidth: true
                        text: bar.controller.text(choice.modelData.note)
                        color: bar.theme.muted; font.pixelSize: bar.theme.fontSm; wrapMode: Text.Wrap
                    }
                    Label {
                        Layout.fillWidth: true
                        text: bar.controller.text(choice.installed ? "已安装" : "未安装")
                        color: choice.installed ? bar.theme.success : bar.theme.muted
                        font.pixelSize: bar.theme.fontSm
                    }
                }
            }
        }
    }
    Label {
        objectName: "roformerOnnxVramWarning"
        Layout.fillWidth: true
        visible: bar.vramRisk
        text: bar.controller.text("当前显存偏少，20 秒版可能明显变慢或无法完成。建议切回 10 秒。")
        color: bar.theme.warning; font.pixelSize: bar.theme.fontSm; wrapMode: Text.Wrap
    }
}
