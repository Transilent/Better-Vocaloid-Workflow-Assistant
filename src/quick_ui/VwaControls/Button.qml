import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.Button {
    id: control
    implicitWidth: Math.max(80 * VwaTheme.scale, implicitContentWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(34 * VwaTheme.scale, implicitContentHeight + topPadding + bottomPadding)
    horizontalPadding: 12 * VwaTheme.scale
    verticalPadding: 7 * VwaTheme.scale
    hoverEnabled: true
    font.family: VwaTheme.uiFont
    font.pixelSize: VwaTheme.fontBody
    contentItem: Text {
        text: control.text
        font: control.font
        color: control.enabled ? VwaTheme.text : VwaTheme.muted
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        textFormat: Text.PlainText
    }
    background: Rectangle {
        radius: VwaTheme.radiusMd
        color: !control.enabled ? VwaTheme.disabledBg : control.down ? VwaTheme.pressed
            : control.checked ? VwaTheme.selected : control.hovered ? VwaTheme.hover
            : control.flat ? "transparent" : VwaTheme.bgRaised
        border.width: control.visualFocus ? 2 : 1
        border.color: control.visualFocus ? VwaTheme.accent : VwaTheme.line
    }
}
