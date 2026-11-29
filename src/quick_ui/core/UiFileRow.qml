import QtQuick
import QtQuick.Controls
import ".."

UiButton {
    id: row
    property string fileIcon: "file"
    property string sizeText: ""
    property string url: ""
    signal revealRequested()
    signal openRequested()
    signal contextRequested()
    readonly property bool showActions: overRow.hovered || activeFocus
        || reveal.activeFocus || openFile.activeFocus
    quiet: true
    leftAligned: true
    leadingGlyph: fileIcon
    leadingIconSize: 16
    rightPadding: 61
    implicitHeight: 34
    ToolTip.visible: (hovered || visualFocus) && truncatedName.truncated
    ToolTip.text: text
    onClicked: openRequested()

    HoverHandler { id: overRow; blocking: false }
    Text {
        id: truncatedName
        visible: false
        width: Math.max(0, row.availableWidth - 24)
        text: row.text
        font: row.font
        elide: Text.ElideRight
    }
    Text {
        visible: !row.showActions
        anchors.right: parent.right
        anchors.rightMargin: 9
        anchors.verticalCenter: parent.verticalCenter
        text: row.sizeText
        color: row.theme.muted
        font.family: row.theme.monoFont
        font.pixelSize: 11
    }
    Row {
        anchors.right: parent.right
        anchors.rightMargin: 4
        anchors.verticalCenter: parent.verticalCenter
        spacing: 2
        visible: row.showActions
        UiButton {
            id: reveal
            theme: row.theme
            quiet: true
            width: 26; height: 26; padding: 0
            glyph: "folder"
            text: qsTr("在资源管理器定位")
            onClicked: row.revealRequested()
        }
        UiButton {
            id: openFile
            theme: row.theme
            quiet: true
            width: 26; height: 26; padding: 0
            glyph: "external"
            text: qsTr("用外部程序打开")
            onClicked: row.openRequested()
        }
    }
    Drag.active: dragHandle.active && !!url
    Drag.dragType: Drag.Automatic
    Drag.supportedActions: Qt.CopyAction
    Drag.mimeData: ({"text/uri-list": row.url + "\r\n"})
    DragHandler { id: dragHandle; target: null; acceptedButtons: Qt.LeftButton }
    TapHandler { acceptedButtons: Qt.RightButton; onTapped: row.contextRequested() }
}
