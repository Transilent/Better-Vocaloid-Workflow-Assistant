import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.Button {
    id: control
    implicitWidth: Math.max(implicitBackgroundWidth + leftInset + rightInset,
                            implicitContentWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(implicitBackgroundHeight + topInset + bottomInset,
                             implicitContentHeight + topPadding + bottomPadding)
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
        implicitWidth: Math.round(64 * VwaTheme.scale)
        implicitHeight: Math.round(32 * VwaTheme.scale)
        radius: VwaTheme.radiusMd
        color: !control.enabled ? VwaTheme.disabledBg : control.down ? VwaTheme.pressed
            : control.checked ? VwaTheme.selected : control.hovered ? VwaTheme.hover
            : control.flat ? "transparent" : VwaTheme.bgRaised
        border.width: control.visualFocus ? 2 : 1
        border.color: control.visualFocus ? VwaTheme.accent : VwaTheme.line
    }
}
