import QtQuick
import "../core"
import QtQuick.Templates as T
import VwaTheme

T.CheckBox {
    id: control
    implicitWidth: Math.max(implicitBackgroundWidth + leftInset + rightInset,
                            implicitContentWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(implicitBackgroundHeight + topInset + bottomInset,
                             implicitContentHeight + topPadding + bottomPadding,
                             implicitIndicatorHeight + topPadding + bottomPadding)
    padding: 4 * VwaTheme.scale
    spacing: 8 * VwaTheme.scale
    hoverEnabled: true
    font.family: VwaTheme.uiFont
    font.pixelSize: VwaTheme.fontBody
    indicator: UiG2Rect {
        implicitWidth: 18 * VwaTheme.scale
        implicitHeight: implicitWidth
        x: control.mirrored ? control.width - width - control.rightPadding : control.leftPadding
        y: (control.height - height) / 2
        radius: VwaTheme.radiusSm
        fillColor: control.checkState !== Qt.Unchecked ? VwaTheme.accent
            : control.hovered ? VwaTheme.hover : VwaTheme.bgRaised
        borderWidth: control.visualFocus ? 2 : 1
        borderColor: control.enabled ? VwaTheme.accent : VwaTheme.muted
        Text {
            anchors.centerIn: parent
            text: control.checkState === Qt.PartiallyChecked ? "\u2212" : control.checked ? "\u2713" : ""
            font: control.font
            color: VwaTheme.accentInk
        }
    }
    contentItem: Text {
        leftPadding: !control.mirrored ? control.indicator.width + control.spacing : 0
        rightPadding: control.mirrored ? control.indicator.width + control.spacing : 0
        text: control.text
        font: control.font
        color: control.enabled ? VwaTheme.text : VwaTheme.muted
        verticalAlignment: Text.AlignVCenter
        textFormat: Text.PlainText
    }
}
