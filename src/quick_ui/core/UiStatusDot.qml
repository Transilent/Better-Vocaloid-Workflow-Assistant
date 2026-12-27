import QtQuick
import VwaTheme

Item {
    id: dot
    property QtObject theme: VwaTheme
    property int size: 7
    property bool pulse: state === "running"
    property color cutout: "transparent"
    readonly property color tone: state === "ready" ? theme.success
        : state === "warning" ? theme.warning
        : state === "error" ? theme.error
        : state === "running" ? theme.progressBlue : theme.muted
    state: "idle"
    implicitWidth: size
    implicitHeight: size

    Rectangle {
        anchors.centerIn: parent
        width: dot.size + 3
        height: width
        radius: width / 2
        color: dot.cutout
        visible: dot.cutout.a > 0
    }
    Rectangle {
        id: light
        anchors.centerIn: parent
        width: dot.size
        height: width
        radius: width / 2
        border.width: 1
        border.color: dot.tone
        color: dot.state === "idle" ? "transparent" : dot.tone
        SequentialAnimation on opacity {
            running: dot.pulse && dot.visible && !dot.theme.reduceMotion
            loops: Animation.Infinite
            alwaysRunToEnd: false
            NumberAnimation { to: .45; duration: 650; easing.type: Easing.InOutSine }
            NumberAnimation { to: 1; duration: 650; easing.type: Easing.InOutSine }
            onStopped: light.opacity = 1
        }
    }
}
