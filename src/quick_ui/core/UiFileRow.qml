import QtQuick
import QtQuick.Controls

UiActionButton {
    id: row
    property string fileIcon: "file"
    property string sizeText: ""
    property string url: ""
    property string fullPath: ""
    property bool playExternally: false
    signal playRequested()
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
    ToolTip.visible: (overRow.hovered || visualFocus) && (!!fullPath || truncatedName.truncated)
    ToolTip.delay: 500
    ToolTip.text: fullPath || text
    onClicked: if (!playExternally) openRequested()
    onDoubleClicked: if (playExternally) playRequested()
    Keys.onPressed: event => {
        if (!playExternally || ![Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space].includes(event.key)) return
        event.accepted = true
        if (!event.isAutoRepeat) playRequested()
    }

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
        UiActionButton {
            id: reveal
            theme: row.theme
            quiet: true
            width: 26; height: 26; padding: 0
            glyph: "folder"
            text: qsTr("在资源管理器定位")
            onClicked: row.revealRequested()
        }
        UiActionButton {
            id: openFile
            theme: row.theme
            quiet: true
            width: 26; height: 26; padding: 0
            glyph: row.playExternally ? "play" : "external"
            text: row.playExternally ? qsTr("用外部播放器播放") : qsTr("用外部程序打开")
            onClicked: row.playExternally ? row.playRequested() : row.openRequested()
        }
    }
    Drag.active: dragHandle.active && !!url
    Drag.dragType: Drag.Automatic
    Drag.supportedActions: Qt.CopyAction
    Drag.mimeData: ({"text/uri-list": row.url + "\r\n"})
    DragHandler { id: dragHandle; target: null; acceptedButtons: Qt.LeftButton }
    TapHandler { acceptedButtons: Qt.RightButton; onTapped: row.contextRequested() }
}
