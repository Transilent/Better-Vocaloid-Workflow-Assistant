import QtQuick
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: preview
    required property var page
    objectName: "deliveryPreviewCard"
    spacing: 8

    UiG2Rect {
        readonly property bool portrait: page.pvAspect === "9:16"
        Layout.alignment: Qt.AlignHCenter
        Layout.preferredWidth: portrait ? Math.min(preview.width, 540 * 9 / 16) : preview.width
        Layout.preferredHeight: width * (portrait ? 16 / 9 : 9 / 16)
        radius: page.theme.radiusLg
        fillColor: page.theme.bgRaised
        Image {
            id: frame
            anchors.fill: parent
            anchors.margins: 6
            source: page.fileUrl(page.draft.pv_preview_image || (page.draft.pv_clip_enabled ? "" : page.draft.pv_sprite_enabled
                                  ? page.draft.pv_sprite_closed_path : page.draft.pv_effective_still_image))
            fillMode: Image.PreserveAspectFit
            cache: false
            asynchronous: true
        }
        DeliveryControls.Caption {
            anchors.centerIn: parent
            width: parent.width - 28
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            visible: frame.status !== Image.Ready
            text: page.draft.pv_pianoroll_enabled ? qsTr("选择乐谱即可预览，无混音时导出静音视频。")
                : page.draft.pv_clip_enabled ? qsTr("选择视频片段和混音后刷新预览。") : qsTr("选择曲绘和混音后，可按成片设置预览。")
        }
    }
    Flow {
        Layout.fillWidth: true
        Layout.preferredHeight: implicitHeight
        spacing: 6
        DeliveryControls.Action {
            enabled: page.canStillPv
            text: qsTr("刷新静帧预览")
            onClicked: page.controller.previewStillFrame()
        }
        DeliveryControls.Action {
            enabled: page.canStillPv
            text: qsTr("试看 5 秒短片")
            onClicked: page.controller.previewStillClip()
        }
    }
}
