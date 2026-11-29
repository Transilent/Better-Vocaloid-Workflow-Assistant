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
    Layout.fillWidth: true
    spacing: 7
    readonly property var recommendation: health.recommendation || ({})
    readonly property bool amdRecommended: recommendation.recommend_onnx === true
    readonly property bool vramRisk: controller.onnxPrecision === "fp16"
        && recommendation.max_dedicated_vram_gib > 0 && recommendation.max_dedicated_vram_gib < 11

    Label {
        objectName: "roformerOnnxAmdBanner"
        Layout.fillWidth: true
        text: bar.controller.text(bar.amdRecommended
            ? "检测到 AMD 显卡，推荐 WebGPU 分离。"
            : "支持 AMD WebGPU，可按显存选择片段长度。")
        color: bar.amdRecommended ? bar.theme.success : bar.theme.muted
        wrapMode: Text.Wrap
        font.pixelSize: bar.theme.fontSm
        HoverHandler { id: recommendationHover }
        ToolTip.visible: recommendationHover.hovered && !!bar.recommendation.reason
        ToolTip.delay: 500
        ToolTip.text: bar.recommendation.reason || ""
    }
    RowLayout {
        Layout.fillWidth: true
        spacing: 7
        Repeater {
            model: [{key: "fp16_10s", label: "10 秒", memory: "8 GB 显存", note: "8 GB 或更少显存建议使用 10 秒片段。"},
                    {key: "fp16", label: "20 秒", memory: "12 GB 及以上", note: "12 GB 及以上显存可用 20 秒片段，适合较长乐句。"}]
            delegate: UiButton {
                required property var modelData
                readonly property bool installed: (bar.health.precisions || {})[modelData.key] === "ready"
                objectName: "roformerOnnxStatus_" + modelData.key
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                theme: bar.theme
                selected: bar.controller.onnxPrecision === modelData.key
                enabled: bar.idle
                text: bar.controller.text(modelData.label) + " · " + bar.controller.text(modelData.memory)
                detail: bar.controller.text(installed ? "已安装" : bar.amdRecommended
                    && bar.recommendation.recommended_precision === modelData.key ? "推荐" : "未安装")
                helpText: bar.controller.text(modelData.note)
                onClicked: bar.controller.setOnnxPrecision(modelData.key)
            }
        }
    }
    Label {
        objectName: "roformerOnnxVramWarning"
        Layout.fillWidth: true
        visible: bar.vramRisk
        text: bar.controller.text("当前显存较少，使用 20 秒片段会明显变慢。建议切回 10 秒。")
        color: bar.theme.warning
        wrapMode: Text.Wrap
        font.pixelSize: bar.theme.fontSm
    }
}
