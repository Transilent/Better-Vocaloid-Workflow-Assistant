import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.MenuItem {
    id: control
    implicitWidth: Math.max(188 * VwaTheme.scale, implicitContentWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(32 * VwaTheme.scale, implicitContentHeight + topPadding + bottomPadding)
    leftPadding: (checkable ? 32 : 12) * VwaTheme.scale
    rightPadding: (subMenu ? 28 : 12) * VwaTheme.scale
    topPadding: 6 * VwaTheme.scale
    bottomPadding: topPadding
    hoverEnabled: true
    font.family: VwaTheme.uiFont
    font.pixelSize: VwaTheme.fontBody
    contentItem: Text {
        text: control.text
        font: control.font
        color: control.enabled ? VwaTheme.text : VwaTheme.muted
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        textFormat: Text.PlainText
    }
    indicator: Text {
        x: 10 * VwaTheme.scale
        y: (control.height - height) / 2
        text: control.checked ? "\u2713" : ""
        font: control.font
        color: control.enabled ? VwaTheme.accent : VwaTheme.muted
        visible: control.checkable
    }
    arrow: Text {
        x: control.mirrored ? 10 * VwaTheme.scale : control.width - width - 10 * VwaTheme.scale
        y: (control.height - height) / 2
        text: control.mirrored ? "\u2039" : "\u203a"
        font: control.font
        color: control.enabled ? VwaTheme.text : VwaTheme.muted
        visible: !!control.subMenu
    }
    background: Rectangle {
        radius: VwaTheme.radiusSm
        color: !control.enabled ? "transparent" : control.highlighted || control.down
            ? VwaTheme.glassSelected : control.hovered ? VwaTheme.hover : "transparent"
    }
}
