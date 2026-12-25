import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

UiCard {
    id: card
    required property var receipt
    property bool expanded: false
    property bool showCounts: false
    property bool showProposals: false
    readonly property var directItems: receipt.direct || []
    readonly property var approxItems: receipt.approximated || []
    readonly property var unsupportedItems: receipt.unsupported || []
    readonly property var skippedItems: receipt.skipped || []
    readonly property string curveLine: receipt.curve_summary || (receipt.curves && receipt.curves.length ? receipt.curves[0] : "")
    visible: !!receipt.available
    implicitHeight: content.implicitHeight + 12

    ColumnLayout {
        id: content
        x: 10; y: 6; width: parent.width - 20
        spacing: card.expanded ? 6 : 0

        RowLayout {
            Layout.fillWidth: true
            spacing: 6
            UiButton {
                id: toggleBtn
                theme: card.theme
                quiet: true
                leftAligned: true
                disclosure: card.expanded ? 1 : 0
                text: qsTr("参数写入摘要")
                onClicked: card.expanded = !card.expanded
            }
            UiBadge {
                theme: card.theme
                visible: card.directItems.length > 0 || card.showCounts
                text: qsTr("直接写入") + " · " + card.directItems.length
            }
            UiBadge {
                theme: card.theme
                visible: card.approxItems.length > 0 || card.showCounts
                text: qsTr("近似映射") + " · " + card.approxItems.length
            }
            UiBadge {
                theme: card.theme
                visible: card.unsupportedItems.length > 0 || card.showCounts
                text: qsTr("当前软件不支持") + " · " + card.unsupportedItems.length
            }
            UiBadge {
                theme: card.theme
                visible: card.skippedItems.length > 0
                text: qsTr("未写入") + " · " + card.skippedItems.length
            }
            Item { Layout.fillWidth: true }
        }

        ColumnLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 8
            Layout.rightMargin: 4
            Layout.bottomMargin: 4
            visible: card.expanded
            spacing: 6

            Label {
                Layout.fillWidth: true
                visible: !!text
                text: card.curveLine
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                font.pixelSize: 12
                color: card.theme.muted
            }
            Label {
                Layout.fillWidth: true
                visible: card.showProposals && !!text
                color: card.theme.muted
                font.pixelSize: 12
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                text: (card.receipt.proposals || []).join("\n")
            }
            Repeater {
                model: [[qsTr("直接写入"), card.directItems],
                        [qsTr("近似映射"), card.approxItems],
                        [qsTr("当前软件不支持"), card.unsupportedItems],
                        [qsTr("未写入"), card.skippedItems]]
                delegate: ColumnLayout {
                    required property int index
                    required property var modelData
                    Layout.fillWidth: true
                    visible: modelData[1].length > 0
                    spacing: 2
                    Label {
                        Layout.fillWidth: true
                        text: modelData[0] + "（" + modelData[1].length + "）"
                        textFormat: Text.PlainText
                        font.pixelSize: 12
                        font.weight: Font.Medium
                        color: card.theme.muted
                    }
                    Label {
                        Layout.fillWidth: true
                        color: card.theme.text
                        font.pixelSize: 12
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        text: modelData[1].join(" · ")
                    }
                }
            }
        }
    }
}
