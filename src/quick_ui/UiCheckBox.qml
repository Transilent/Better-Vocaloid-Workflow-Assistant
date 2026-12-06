import QtQuick
import QtQuick.Controls
import VwaTheme

CheckBox {
    id: control
    property QtObject theme: VwaTheme

    implicitHeight: Math.max(Math.round(32 * theme.scale), implicitContentHeight + Math.round(6 * theme.scale))
    spacing: Math.round(8 * theme.scale)
    font.family: theme.uiFont || "Microsoft YaHei UI"
    font.pixelSize: Math.max(12, Math.round(13 * theme.scale))
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.name: text
    HoverHandler {
        enabled: control.enabled
        cursorShape: Qt.PointingHandCursor
    }

    indicator: Rectangle {
        implicitWidth: Math.round(16 * control.theme.scale)
        implicitHeight: implicitWidth
        x: control.leftPadding
        y: (control.height - height) / 2
        radius: control.theme.radiusSm || 6
        color: control.checked
            ? (control.down ? control.theme.accentPressed : control.theme.accent)
            : (control.hovered ? control.theme.hover : control.theme.raised)
        border.width: control.visualFocus ? 2 : 1
        border.color: control.visualFocus
            ? control.theme.accent
            : (control.checked ? control.theme.accent : control.theme.line)
        opacity: control.enabled ? 1.0 : 0.48
        Behavior on color {
            enabled: !control.theme.reduceMotion
            ColorAnimation { duration: 100 }
        }
        Rectangle {
            x: 4; y: 1; width: parent.width - 8; height: 1
            color: control.theme.highlightTop || "transparent"
        }
        UiIcon {
            anchors.centerIn: parent
            width: Math.round(12 * control.theme.scale)
            height: width
            visible: control.checked
            glyph: "check"
            tint: control.theme.accentInk !== undefined ? control.theme.accentInk : (control.theme.dark ? "#141022" : "#ffffff")
        }
    }

    contentItem: Text {
        leftPadding: control.indicator.width + control.spacing
        text: control.text
        font: control.font
        color: control.enabled ? control.theme.text : control.theme.muted
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
    }
}
