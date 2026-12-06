import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.ProgressBar {
    id: control
    implicitWidth: 140 * VwaTheme.scale
    implicitHeight: 5 * VwaTheme.scale
    background: Rectangle {
        radius: height / 2
        color: VwaTheme.line
    }
    contentItem: Item {
        clip: true
        Rectangle {
            id: fill
            x: control.indeterminate ? (parent.width - width) / 2
                : control.mirrored ? parent.width - width : 0
            width: parent.width * (control.indeterminate ? 0.32 : control.position)
            height: parent.height
            radius: height / 2
            color: control.enabled ? VwaTheme.accent : VwaTheme.muted
            SequentialAnimation on x {
                running: control.indeterminate && control.visible && !VwaTheme.reduceMotion
                loops: Animation.Infinite
                NumberAnimation { from: -fill.width; to: control.availableWidth; duration: 1150 }
            }
        }
    }
}
