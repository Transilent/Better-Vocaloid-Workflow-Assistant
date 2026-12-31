import QtQuick
import VwaTheme
import QtQuick.Controls

TextField {
    id: field
    property QtObject theme: VwaTheme
    property string leadingGlyph: ""
    font.family: theme.uiFont
    font.pixelSize: theme.fontBody
    color: theme.text
    placeholderTextColor: theme.muted
    selectedTextColor: theme.accentInk
    selectionColor: theme.accent
    selectByMouse: true
    implicitHeight: 34
    leftPadding: leadingGlyph ? 34 : 10
    rightPadding: 10
    Accessible.name: placeholderText

    TextEditContextMenu { editor: field; theme: field.theme }

    background: UiG2Rect {
        fillColor: field.theme.dark && field.theme.glassEnabled
            ? Qt.rgba(0.095, 0.114, 0.162, 0.62)
            : (field.theme.glassEnabled ? field.theme.glassControl : field.theme.bgRaised)
        radius: field.theme.radiusMd
        borderWidth: field.activeFocus ? 2 : 1
        borderColor: field.activeFocus ? field.theme.accent
            : (field.theme.dark && field.theme.glassEnabled
                ? Qt.rgba(1, 1, 1, field.hovered ? 0.16 : 0.10) : field.theme.glassBorder)
        Behavior on borderColor {
            enabled: !field.theme.reduceMotion
            ColorAnimation { duration: 120 }
        }
        UiG2Rect {
            z: -1
            anchors.fill: parent
            anchors.margins: -2
            radius: parent.radius + 2
            fillColor: Qt.rgba(field.theme.accent.r, field.theme.accent.g, field.theme.accent.b, 0.18)
            opacity: field.activeFocus && field.enabled ? 1.0 : 0.0
            visible: opacity > 0.01
            Behavior on opacity {
                enabled: !field.theme.reduceMotion
                NumberAnimation { duration: 120; easing.type: Easing.OutCubic }
            }
        }
        Loader {
            active: !!field.leadingGlyph
            x: 10
            anchors.verticalCenter: parent.verticalCenter
            width: 16; height: 16
            sourceComponent: UiGlyph { glyph: field.leadingGlyph; tint: field.activeFocus ? field.theme.accent : field.theme.muted }
        }
    }
}
