import QtQuick
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: meter
    required property QtObject theme
    property real peakLeft: NaN
    property real peakRight: NaN
    property color accentColor: theme.accent
    property string accessibleLabel: ""
    property bool clipped: false
    signal resetRequested()
    implicitWidth: 34
    implicitHeight: 116
    spacing: 5
    Accessible.role: Accessible.ProgressBar
    Accessible.name: accessibleLabel

    UiStatusDot {
        Layout.alignment: Qt.AlignHCenter
        theme: meter.theme
        state: meter.clipped ? "error" : "idle"
        TapHandler { onTapped: meter.resetRequested() }
    }
    Row {
        Layout.fillHeight: true
        Layout.alignment: Qt.AlignHCenter
        spacing: 3
        Repeater {
            model: [meter.peakLeft, meter.peakRight]
            delegate: Rectangle {
                required property real modelData
                width: 7; height: parent.height
                radius: 3
                color: meter.theme.bgBase
                border.color: meter.theme.line
                Rectangle {
                    anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                    height: parent.height * (isFinite(parent.modelData) ? Math.min(1, Math.max(0, (parent.modelData + 60) / 60)) : 0)
                    radius: 3
                    color: parent.modelData > 0 ? meter.theme.error : meter.accentColor
                    Behavior on height {
                        enabled: !meter.theme.reduceMotion
                        NumberAnimation { duration: 75; easing.type: Easing.OutCubic }
                    }
                }
            }
        }
    }
}
