import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

UiCard {
    id: card
    required property var receipt
    property bool expanded: false
    visible: !!receipt.available
    implicitHeight: content.implicitHeight + 16
    ColumnLayout {
        id: content
        x: 10; y: 8; width: parent.width - 20
        UiButton {
            Layout.fillWidth: true
            theme: card.theme
            quiet: true
            text: (card.expanded ? "▾ " : "▸ ") + qsTr("表现力回执")
            onClicked: card.expanded = !card.expanded
        }
        Label {
            Layout.fillWidth: true
            visible: !!text
            text: (card.receipt.curves || []).join("\n")
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: card.theme.text
        }
        Label {
            Layout.fillWidth: true
            visible: card.expanded && !!text
            color: card.theme.muted
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            text: (card.receipt.proposals || []).join("\n")
        }
        Repeater {
            model: [[qsTr("直接写入"), card.receipt.direct || []],
                    [qsTr("近似映射"), card.receipt.approximated || []],
                    [qsTr("当前软件不支持"), card.receipt.unsupported || []]]
            delegate: ColumnLayout {
                required property var modelData
                Layout.fillWidth: true
                visible: modelData[1].length > 0
                UiBadge { theme: card.theme; text: modelData[0] + " · " + modelData[1].length }
                Label {
                    Layout.fillWidth: true
                    visible: card.expanded
                    color: card.theme.text
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    text: modelData[1].join("\n")
                }
            }
        }
    }
}
