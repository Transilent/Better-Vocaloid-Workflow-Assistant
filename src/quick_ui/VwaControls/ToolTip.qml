import QtQuick
import "../core"
import QtQuick.Templates as T
import VwaTheme

T.ToolTip {
    id: tip
    objectName: "workspaceToolTip"
    readonly property var tokens: VwaTheme
    font.family: VwaTheme.uiFont
    font.pixelSize: VwaTheme.fontSm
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
        color: VwaTheme.text
        wrapMode: Text.WrapAnywhere
    }
    background: UiG2Rect {
        radius: VwaTheme.radiusSm
        fillColor: VwaTheme.bgRaised
        borderWidth: 1
        borderColor: VwaTheme.line
    }
}
