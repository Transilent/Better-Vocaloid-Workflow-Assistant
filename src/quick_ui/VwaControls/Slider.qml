import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.Slider {
    id: control
    property real previewPosition: NaN
    readonly property real displayPosition: isFinite(previewPosition)
        ? Math.max(0, Math.min(1, previewPosition)) : position
    readonly property real displayVisualPosition: horizontal
        ? (mirrored ? 1 - displayPosition : displayPosition) : 1 - displayPosition
    implicitWidth: Math.max(implicitBackgroundWidth + leftInset + rightInset,
                            implicitHandleWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(implicitBackgroundHeight + topInset + bottomInset,
                             implicitHandleHeight + topPadding + bottomPadding)
    hoverEnabled: true
    background: Rectangle {
        implicitWidth: control.horizontal ? Math.round(140 * VwaTheme.scale) : Math.round(4 * VwaTheme.scale)
        implicitHeight: control.horizontal ? Math.round(4 * VwaTheme.scale) : Math.round(140 * VwaTheme.scale)
        x: control.horizontal ? control.leftPadding + control.handle.width / 2
            : control.leftPadding + (control.availableWidth - width) / 2
        y: control.horizontal ? control.topPadding + (control.availableHeight - height) / 2
            : control.topPadding + control.handle.height / 2
        width: control.horizontal ? Math.max(0, control.availableWidth - control.handle.width) : 4 * VwaTheme.scale
        height: control.horizontal ? 4 * VwaTheme.scale : Math.max(0, control.availableHeight - control.handle.height)
        radius: 2 * VwaTheme.scale
        color: VwaTheme.line
        Rectangle {
            x: control.horizontal && control.mirrored ? parent.width - width : 0
            y: control.horizontal ? 0 : parent.height - height
            width: control.horizontal ? parent.width * control.displayPosition : parent.width
            height: control.horizontal ? parent.height : parent.height * control.displayPosition
            radius: parent.radius
            color: control.enabled ? VwaTheme.accent : VwaTheme.muted
        }
    }
    handle: Rectangle {
        x: control.leftPadding + (control.horizontal ? control.displayVisualPosition * (control.availableWidth - width)
            : (control.availableWidth - width) / 2)
        y: control.topPadding + (control.horizontal ? (control.availableHeight - height) / 2
            : control.displayVisualPosition * (control.availableHeight - height))
        implicitWidth: 16 * VwaTheme.scale
        implicitHeight: implicitWidth
        radius: width / 2
        color: control.enabled ? VwaTheme.text : VwaTheme.muted
        border.width: control.pressed || control.visualFocus ? 3 : 2
        border.color: control.enabled ? VwaTheme.accent : VwaTheme.line
    }
}
