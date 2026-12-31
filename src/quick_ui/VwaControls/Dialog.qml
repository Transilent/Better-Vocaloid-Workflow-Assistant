import QtQuick
import "../core"
import QtQuick.Controls.Basic as Basic
import QtQuick.Templates as T
import VwaTheme

T.Dialog {
    id: control
    implicitWidth: Math.max(implicitContentWidth + leftPadding + rightPadding, implicitHeaderWidth, implicitFooterWidth)
    implicitHeight: implicitContentHeight + topPadding + bottomPadding
        + (implicitHeaderHeight > 0 ? implicitHeaderHeight + spacing : 0)
        + (implicitFooterHeight > 0 ? implicitFooterHeight + spacing : 0)
    padding: 18 * VwaTheme.scale
    font.family: VwaTheme.uiFont
    font.pixelSize: VwaTheme.fontBody
    palette.window: VwaTheme.bgSurface
    palette.windowText: VwaTheme.text
    palette.button: VwaTheme.bgRaised
    palette.buttonText: VwaTheme.text
    palette.text: VwaTheme.text
    palette.highlight: VwaTheme.selected
    palette.highlightedText: VwaTheme.text
    background: UiG2Rect {
        radius: VwaTheme.radiusXl
        fillColor: VwaTheme.bgSurface
        borderWidth: 1
        borderColor: VwaTheme.line
    }
    header: Text {
        visible: !!control.title
        text: control.title
        font.family: VwaTheme.uiFont
        font.pixelSize: VwaTheme.fontTitle
        font.bold: true
        color: VwaTheme.text
        padding: 18 * VwaTheme.scale
        elide: Text.ElideRight
        textFormat: Text.PlainText
    }
    footer: Basic.DialogButtonBox {
        visible: count > 0
        delegate: Button {}
        background: Item {}
    }
    T.Overlay.modal: Rectangle {
        color: VwaTheme.modalScrim
    }
}
