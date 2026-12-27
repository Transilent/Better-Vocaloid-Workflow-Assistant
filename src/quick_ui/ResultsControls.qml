import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts
import "core"

QtObject {
    component Action: UiButton {
        theme: VwaTheme
        explainTruncation: true
        helpText: leadingGlyph || trailingGlyph || glyph ? text : ""
    }
    component TextNote: Label {
        font.pixelSize: 12
        color: VwaTheme.muted
        textFormat: Text.PlainText
    }
    component Heading: Label {
        font.pixelSize: 14
        font.weight: Font.DemiBold
        color: VwaTheme.text
        textFormat: Text.PlainText
    }
}
