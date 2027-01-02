import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property var page
    spacing: 10
    RowLayout {
        Layout.fillWidth: true
        DeliveryControls.Heading { text: qsTr("成品视频") }
        Item { Layout.fillWidth: true }
        UiBadge {
            text: page.draft.export_status === "current" ? qsTr("已更新")
                : page.draft.export_status === "stale" ? qsTr("需重新导出")
                : page.draft.export_status === "unknown" ? qsTr("待检查") : qsTr("尚未导出 MP4")
        }
    }
    DeliveryControls.Caption {
        Layout.fillWidth: true
        visible: !!fullPath
        fullPath: page.draft.last_mp4_path || ""
        text: page.fileName(fullPath)
        elide: Text.ElideMiddle
    }
    Flow {
        Layout.fillWidth: true
        Layout.preferredHeight: implicitHeight
        spacing: 6
        DeliveryControls.Action {
            leadingGlyph: "external"
            text: qsTr("用外部播放器检查")
            enabled: !!page.draft.last_mp4_path
            onClicked: page.controller.openResult(false)
        }
        DeliveryControls.Action {
            objectName: "deliveryOpenVideoFolder"
            leadingGlyph: "folder"
            text: qsTr("打开视频目录")
            enabled: !!page.draft.last_mp4_path
            onClicked: page.controller.openResult(true)
        }
        DeliveryControls.Action {
            objectName: "deliveryClearVideo"
            quiet: true
            text: qsTr("清除")
            visible: !!page.draft.last_mp4_path
            enabled: !!page.draft.last_mp4_path && !page.busy
            onClicked: page.controller.edit("last_mp4_path", "")
        }
    }
}
