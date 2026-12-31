import QtQuick
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: preview
    required property var page
    objectName: "deliveryPreviewCard"
    spacing: 8

    UiG2Rect {
        Layout.fillWidth: true
        Layout.preferredHeight: page.pvAspect === "9:16" ? 260 : Math.min(230, width * 9 / 16)
        radius: page.theme.radiusLg
        fillColor: page.theme.bgRaised
        Image {
            id: frame
            anchors.fill: parent
            anchors.margins: 6
            source: page.fileUrl(page.draft.pv_preview_image || "")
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
            text: qsTr("选择曲绘和混音后，可按成片设置预览。")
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
