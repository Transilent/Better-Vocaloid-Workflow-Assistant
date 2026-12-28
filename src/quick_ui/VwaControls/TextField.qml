import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.TextField {
    id: control
    implicitWidth: implicitBackgroundWidth + leftInset + rightInset
                   || Math.max(contentWidth, placeholderTextItem.implicitWidth) + leftPadding + rightPadding
    implicitHeight: Math.max(implicitBackgroundHeight + topInset + bottomInset,
                             contentHeight + topPadding + bottomPadding,
                             placeholderTextItem.implicitHeight + topPadding + bottomPadding)
    leftPadding: 10 * VwaTheme.scale
    rightPadding: leftPadding
    topPadding: 7 * VwaTheme.scale
    bottomPadding: topPadding
    font.family: VwaTheme.uiFont
    font.pixelSize: VwaTheme.fontBody
    color: enabled ? VwaTheme.text : VwaTheme.muted
    placeholderTextColor: VwaTheme.muted
    selectionColor: VwaTheme.selected
    selectedTextColor: VwaTheme.text
    selectByMouse: true
    Text {
        id: placeholderTextItem
        x: control.leftPadding
        y: control.topPadding
        width: control.availableWidth
        height: control.availableHeight
        text: control.placeholderText
        font: control.font
        color: VwaTheme.muted
        visible: control.length === 0 && !control.preeditText
        verticalAlignment: control.verticalAlignment
        horizontalAlignment: control.horizontalAlignment
        elide: Text.ElideRight
        textFormat: Text.PlainText
    }
    background: Rectangle {
        implicitWidth: Math.round(140 * VwaTheme.scale)
        implicitHeight: Math.round(34 * VwaTheme.scale)
        radius: VwaTheme.radiusMd
        color: !control.enabled ? VwaTheme.disabledBg
            : (VwaTheme.dark && VwaTheme.glassEnabled ? Qt.rgba(0.095, 0.114, 0.162, 0.62) : VwaTheme.bgBase)
        border.width: control.activeFocus ? 2 : 1
        border.color: control.activeFocus ? VwaTheme.accent
            : (VwaTheme.dark && VwaTheme.glassEnabled
                ? Qt.rgba(1, 1, 1, control.hovered ? 0.16 : 0.10) : VwaTheme.line)
    }
}
