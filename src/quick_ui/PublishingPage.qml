import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

DeliveryWorkspace {
    id: page
    objectName: "publishingPage"
    readonly property var platforms: ["bilibili", "xiaohongshu", "general"]

    MasterDetailScaffold {
        anchors.fill: parent
        theme: page.theme
        equalSplit: true
        paneMargin: 16
        paneSpacing: 16
        headerContent: Item {
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 20; anchors.rightMargin: 20
                Label {
                    text: qsTr("投稿打包")
                    font.pixelSize: 18
                    font.bold: true
                    color: page.theme.text
                }
                Item { Layout.fillWidth: true }
                DeliveryControls.Action {
                    quiet: true
                    text: qsTr("返回 PV 制作")
                    onClicked: page.controller.openPvStudio()
                }
            }
        }
        masterContent: UiCard {
            objectName: "publishingSummaryPanel"
            theme: page.theme
            ScrollView {
                id: summary
                anchors.fill: parent
                anchors.margins: 16
                contentWidth: availableWidth
                bottomPadding: page.theme.shellDockOccupiedHeight
                clip: true
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ColumnLayout {
                    width: summary.availableWidth
                    spacing: 12
                    DeliveryOutput { page: page; Layout.fillWidth: true }
                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: implicitHeight
                        spacing: 6
                        DeliveryControls.Action {
                            text: qsTr("选择本地成品视频…")
                            enabled: !page.busy
                            onClicked: finishedFile.open()
                        }
                        DeliveryControls.Action {
                            text: qsTr("去 PV 制作重新导出")
                            quiet: true
                            onClicked: page.controller.openPvStudio()
                        }
                    }
                    UiDivider { theme: page.theme; Layout.fillWidth: true }
                    DeliveryCoverPanel { page: page; Layout.fillWidth: true }
                }
            }
        }
        detailContent: DeliveryPublicationPanel { page: page }
        footerContent: DeliveryControls.Caption {
            objectName: "deliveryMessage"
            Layout.fillWidth: true
            Layout.leftMargin: 20; Layout.rightMargin: 20
            Layout.bottomMargin: 10
            visible: !!page.draft.message && !page.busy
            text: page.draft.message || ""
            wrapMode: Text.Wrap
        }
    }
    VwaFileDialog {
        id: finishedFile
        title: qsTr("选择本地成品视频…")
        nameFilters: [qsTr("视频文件 (*.mp4 *.mkv *.mov)")]
        onChosen: f => page.controller.pickFinishedVideo(f)
    }
}
