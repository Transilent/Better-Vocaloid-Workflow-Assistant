import QtQuick
import ".."

UiButton {
    id: atom
    property string status: "idle"
    property bool showStatus: true
    implicitWidth: 32
    implicitHeight: 32
    padding: 0
    UiStatusDot {
        theme: atom.theme
        state: atom.status
        visible: atom.showStatus
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 4
        cutout: atom.selected ? atom.theme.selected : atom.theme.bgRaised
    }
}
