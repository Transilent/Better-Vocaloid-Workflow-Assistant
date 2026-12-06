import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.Menu {
    id: control
    implicitWidth: Math.max(212 * VwaTheme.scale, implicitContentWidth + leftPadding + rightPadding)
    implicitHeight: implicitContentHeight + topPadding + bottomPadding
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
    background: Rectangle {
        radius: VwaTheme.radiusLg
        color: VwaTheme.bgRaised
        border.color: VwaTheme.line
    }
}
