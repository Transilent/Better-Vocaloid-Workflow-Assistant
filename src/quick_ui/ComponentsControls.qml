import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts
import "core"

QtObject {
    component Action: UiButton { theme: VwaTheme; explainTruncation: true }
    component Section: UiGroupedSection { theme: VwaTheme; Layout.fillWidth: true }
    component Caption: Label {
        Layout.fillWidth: true
        color: VwaTheme.muted
        font.pixelSize: VwaTheme.fontSm
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
    }
}
