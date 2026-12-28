import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: row
    property QtObject theme: VwaTheme
    property string title: ""
    property string detail: ""
    property Item action
    property bool explainTruncation: false
    property string helpText: ""
    HoverHandler { id: rowHover; enabled: row.explainTruncation || !!row.helpText }
    ToolTip.visible: rowHover.hovered && !!ToolTip.text
    ToolTip.delay: 500
    ToolTip.text: row.helpText || (row.explainTruncation && (heading.truncated || description.truncated)
        ? [row.title, row.detail].filter(Boolean).join("\n") : "")
    implicitHeight: Math.max((row.title || row.action) ? 54 : 28, line.implicitHeight + 20)
    implicitWidth: 260

    RowLayout {
        id: line
        anchors.fill: parent
        anchors.leftMargin: 16
        anchors.rightMargin: 16
        anchors.topMargin: 10
        anchors.bottomMargin: 10
        spacing: 12
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 45
            spacing: 3
            Text {
                id: heading
                Layout.fillWidth: true
                visible: !!text
                text: row.title
                textFormat: Text.PlainText
                font.family: row.theme.uiFont
                font.pixelSize: row.theme.fontBody
                font.weight: Font.Medium
                color: row.theme.text
                wrapMode: Text.Wrap
            }
            Text {
                id: description
                Layout.fillWidth: true
                visible: !!text
                text: row.detail
                textFormat: Text.PlainText
                font.family: row.theme.uiFont
                font.pixelSize: row.theme.fontSm
                color: row.theme.muted
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
        }
        Item {
            id: slot
            visible: !!row.action
            Layout.preferredWidth: row.action ? Math.min(row.action.implicitWidth, row.width * .52) : 0
            Layout.preferredHeight: row.action ? row.action.implicitHeight : 0
        }
    }
    onActionChanged: if (action) {
        action.parent = slot
        action.anchors.fill = slot
    }
}
