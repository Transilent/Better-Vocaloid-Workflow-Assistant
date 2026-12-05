import QtQuick
import QtQuick.Templates as T

T.ToolTip {
    id: tip
    objectName: "workspaceToolTip"
    readonly property var tokens: visible && parent ? parent.Window.window?.tokens : null
    x: parent ? (parent.width - width) / 2 : 0
    y: -height - 5
    margins: 8
    horizontalPadding: 10
    verticalPadding: 6
    implicitWidth: Math.min(metrics.advanceWidth, 420) + leftPadding + rightPadding
    implicitHeight: implicitContentHeight + topPadding + bottomPadding
    closePolicy: T.Popup.CloseOnEscape | T.Popup.CloseOnPressOutsideParent
                 | T.Popup.CloseOnReleaseOutsideParent

    TextMetrics { id: metrics; text: tip.text; font: tip.font }
    contentItem: Text {
        text: tip.text
        font: tip.font
        textFormat: Text.PlainText
        color: tip.tokens?.text ?? tip.palette.toolTipText
        wrapMode: Text.WrapAnywhere
    }
    background: Rectangle {
        radius: 6
        color: tip.tokens ? (tip.tokens.dark ? tip.tokens.bgRaised : tip.tokens.bgSurface)
                          : tip.palette.toolTipBase
        border.color: color.hslLightness < 0.5 ? "#3a3f54" : "#d4d8e3"
    }
}
