import QtQuick
import VwaTheme
import QtQuick.Layouts
import ".."

ColumnLayout {
    id: section
    property QtObject theme: VwaTheme
    property string title: ""
    property bool expanded: true
    default property alias body: controls.data
    spacing: 0

    UiButton {
        Layout.fillWidth: true
        theme: section.theme
        quiet: true
        leftAligned: true
        disclosure: section.expanded ? 1 : 0
        text: section.title
        font.weight: Font.DemiBold
        onClicked: section.expanded = !section.expanded
    }
    ColumnLayout {
        id: controls
        visible: section.expanded
        Layout.fillWidth: true
        Layout.leftMargin: 12
        Layout.rightMargin: 12
        Layout.bottomMargin: visible ? 10 : 0
        spacing: 8
    }
    UiDivider { theme: section.theme; Layout.fillWidth: true }
}
