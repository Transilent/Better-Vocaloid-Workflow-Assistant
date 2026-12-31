import QtQuick
import "../core"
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
    background: UiG2Rect {
        implicitWidth: Math.round(140 * VwaTheme.scale)
        implicitHeight: Math.round(34 * VwaTheme.scale)
        radius: VwaTheme.radiusMd
        fillColor: !control.enabled ? VwaTheme.disabledBg
            : (VwaTheme.dark && VwaTheme.glassEnabled ? Qt.rgba(0.095, 0.114, 0.162, 0.62) : VwaTheme.bgBase)
        borderWidth: control.activeFocus ? 2 : 1
        borderColor: control.activeFocus ? VwaTheme.accent
            : (VwaTheme.dark && VwaTheme.glassEnabled
                ? Qt.rgba(1, 1, 1, control.hovered ? 0.16 : 0.10) : VwaTheme.line)
        Behavior on borderColor {
            enabled: !VwaTheme.reduceMotion
            ColorAnimation { duration: 120 }
        }
        UiG2Rect {
            z: -1
            anchors.fill: parent
            anchors.margins: -2
            radius: parent.radius + 2
            fillColor: Qt.rgba(VwaTheme.accent.r, VwaTheme.accent.g, VwaTheme.accent.b, 0.16)
            opacity: control.activeFocus && control.enabled ? 1.0 : 0.0
            visible: opacity > 0.01
            Behavior on opacity {
                enabled: !VwaTheme.reduceMotion
                NumberAnimation { duration: 120; easing.type: Easing.OutCubic }
            }
        }
    }
}
