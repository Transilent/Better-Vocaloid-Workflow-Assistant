import QtQuick
import QtQuick.Controls
import VwaTheme

QtObject {
    component Button: UiButton { font.pixelSize: 13; explainTruncation: true }
    component Tool: Button { quiet: true; implicitHeight: 30; topPadding: 0; bottomPadding: 0 }
    component Small: Label {
        color: VwaTheme.muted; font.pixelSize: 12
        elide: Text.ElideRight; textFormat: Text.PlainText
    }
}
