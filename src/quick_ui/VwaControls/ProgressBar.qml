import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.ProgressBar {
    id: control
    implicitWidth: Math.max(implicitBackgroundWidth + leftInset + rightInset,
                            implicitContentWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(implicitBackgroundHeight + topInset + bottomInset,
                             implicitContentHeight + topPadding + bottomPadding)
    background: Rectangle {
        implicitWidth: Math.round(140 * VwaTheme.scale)
        implicitHeight: Math.round(5 * VwaTheme.scale)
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
