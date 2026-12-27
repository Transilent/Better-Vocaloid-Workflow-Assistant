import QtQuick
import VwaTheme

Item {
    id: divider
    property QtObject theme: VwaTheme
    property bool vertical: false
    property real inset: 0
    implicitWidth: 1
    implicitHeight: 1
    Rectangle {
        anchors.fill: parent
        anchors.leftMargin: divider.vertical ? 0 : divider.inset
        anchors.topMargin: divider.vertical ? divider.inset : 0
        color: divider.theme.glassDivider !== undefined ? divider.theme.glassDivider : divider.theme.lineSubtle
    }
}
