import QtQuick
import "../core"
import QtQuick.Templates as T
import VwaTheme

T.Menu {
    id: control
    implicitWidth: Math.max(implicitBackgroundWidth + leftInset + rightInset,
                            contentWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(implicitBackgroundHeight + topInset + bottomInset,
                             contentHeight + topPadding + bottomPadding)
    padding: Math.round(6 * VwaTheme.scale)
    margins: 8
    overlap: 1
    delegate: MenuItem {}
    contentItem: ListView {
        implicitHeight: contentHeight
        model: control.contentModel
        currentIndex: control.currentIndex
        clip: true
        interactive: contentHeight > height
        boundsBehavior: Flickable.StopAtBounds
    }
    background: UiG2Rect {
        implicitWidth: Math.round(200 * VwaTheme.scale)
        radius: VwaTheme.radiusLg
        fillColor: VwaTheme.bgRaised
        borderWidth: 1
        borderColor: VwaTheme.line
    }
}
