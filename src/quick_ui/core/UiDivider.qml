import QtQuick

Item {
    id: divider
    required property QtObject theme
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
