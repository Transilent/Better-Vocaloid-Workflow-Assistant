import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import VwaTheme
import "core"

ColumnLayout {
    id: coverPanel
    required property var page
    spacing: 10
    DeliveryControls.Heading { text: qsTr("视频封面") }
    RowLayout {
        Layout.fillWidth: true
        spacing: 10
        UiG2Rect {
            Layout.preferredWidth: 146; Layout.preferredHeight: 82
            radius: page.theme.radiusLg
            fillColor: coverDrop.containsDrag ? page.theme.glassSelected
                : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
            borderWidth: coverDrop.containsDrag ? 1.5 : 1
            borderColor: coverDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
            clip: true
            HoverHandler { id: coverHover }
            ToolTip.visible: coverHover.hovered
            ToolTip.delay: 500
            ToolTip.text: page.draft.cover_path || qsTr("可从桌面或产物栏拖入封面图片。")
            DeliveryControls.MediaDrop {
                page: coverPanel.page
                id: coverDrop
                objectName: "deliveryCoverDrop"
                anchors.fill: parent
                purpose: "cover_path"
            }
            UiIcon {
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.top: parent.top; anchors.topMargin: 15
                width: 24; height: 24
                glyph: "image_frame"; tint: page.theme.muted
                visible: !coverImage.source.toString()
            }
            DeliveryControls.Caption {
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.bottom: parent.bottom; anchors.bottomMargin: 14
                text: qsTr("拖入封面图片")
                visible: !coverImage.source.toString()
            }
            Image {
                id: coverImage
                anchors.fill: parent
                source: page.draft.cover_preview || page.fileUrl(page.draft.cover_path)
                asynchronous: true
                cache: false
                fillMode: Image.PreserveAspectFit
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            DeliveryControls.Action {
                objectName: "deliveryOriginalCover"
                leadingGlyph: "link"
                text: qsTr("获取本家原始封面")
                enabled: !!page.draft.reference_bv && !page.busy
                helpText: page.draft.reference_bv ? text : qsTr("请先在投稿打包中填写本家 BV 号或链接。")
                onClicked: page.controller.fetchOriginalCover(page.draft.reference_bv)
            }
            DeliveryControls.Action {
                objectName: "deliveryPickVideoFrame"
                leadingGlyph: "image_frame"
                text: qsTr("从视频取帧")
                enabled: (!!page.draft.frame_source_video || page.hasVideo) && !page.busy
                onClicked: {
                    frameTime.value = 0
                    framePicker.open()
                    page.controller.frame(0, false)
                }
            }
            RowLayout {
                spacing: 6
                DeliveryControls.Action {
                    leadingGlyph: "folder"
                    text: qsTr("选择本地图片…")
                    enabled: !page.busy
                    onClicked: coverFile.open()
                }
                DeliveryControls.Action {
                    objectName: "deliveryOpenCoverFolder"
                    quiet: true; glyph: "folder"
                    padding: 0
                    implicitWidth: 32; implicitHeight: 32
                    text: qsTr("打开封面所在目录")
                    visible: !!page.draft.cover_path
                    enabled: !!page.draft.cover_path
                    onClicked: page.controller.openFolder("cover")
                }
                DeliveryControls.Action {
                    objectName: "deliveryClearCover"
                    quiet: true
                    text: qsTr("清除")
                    visible: !!page.draft.cover_path
                    enabled: !!page.draft.cover_path && !page.busy
                    onClicked: page.controller.edit("cover_path", "")
                }
            }
        }
    }
    UiInspectorDrawer {
        id: framePicker
        theme: page.theme
        title: qsTr("从视频取帧")
        preferredWidth: 440
        contentItem: ColumnLayout {
            spacing: 12
            ScrollView {
                id: framePickerScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ColumnLayout {
                    width: framePickerScroll.availableWidth
                    spacing: 12
                    Image {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 218
                        fillMode: Image.PreserveAspectFit
                        source: page.draft.cover_preview || ""
                        cache: false
                        asynchronous: true
                    }
                    UiSlider {
                        id: frameTime
                        theme: page.theme
                        Layout.fillWidth: true
                        fieldLabel: qsTr("取帧时间")
                        hoverEnabled: true
                        ToolTip.visible: hovered || activeFocus
                        ToolTip.delay: 500
                        ToolTip.text: qsTr("拖动选择要用作封面的视频画面。")
                        from: 0
                        to: Math.max(0.01, ((page.draft.frame_video_info || page.draft.video_info || {}).duration || 1) - 0.05)
                        stepSize: 0.01
                        valueText: value.toFixed(2) + " s"
                        onMoved: if (!pressed && framePicker.visible && !page.busy)
                            page.controller.frame(value, false)
                        onPressedChanged: if (!pressed && framePicker.visible && !page.busy)
                            page.controller.frame(value, false)
                    }
                    Label {
                        Layout.fillWidth: true
                        visible: !!page.draft.frame_error && !page.busy
                        text: page.draft.frame_error || ""
                        color: page.theme.error
                        font.pixelSize: 12
                        wrapMode: Text.Wrap
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                DeliveryControls.Action { text: qsTr("取消"); onClicked: framePicker.close() }
                DeliveryControls.Action {
                    text: qsTr("保存为封面")
                    primary: true; enabled: !page.busy
                    onClicked: { page.controller.frame(frameTime.value, true); framePicker.close() }
                }
            }
        }
    }
    VwaFileDialog {
        id: coverFile
        title: qsTr("选择封面图片")
        nameFilters: [qsTr("图片 (*.png *.jpg *.jpeg *.webp *.bmp)")]
        onChosen: f => page.controller.pick("cover_path", f)
    }
}
