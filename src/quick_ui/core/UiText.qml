import QtQuick
import VwaTheme

Text {
    property QtObject theme: VwaTheme
    property string role: "body"
    property string tone: "primary"

    textFormat: Text.PlainText
    font.family: role === "mono" ? theme.monoFont : theme.uiFont
    font.pixelSize: role === "display" ? theme.fontDisplay
        : role === "title" ? theme.fontTitle
        : role === "caption" ? theme.fontXs : theme.fontBody
    font.weight: role === "display" ? Font.Bold
        : role === "title" || role === "section" ? Font.DemiBold : Font.Normal
    color: tone === "muted" ? theme.muted : tone === "accent" ? theme.accent
        : tone === "success" ? theme.success : tone === "warning" ? theme.warning
        : tone === "error" ? theme.error : theme.text
}
