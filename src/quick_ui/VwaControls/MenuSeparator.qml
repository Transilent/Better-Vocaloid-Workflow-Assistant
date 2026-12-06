import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.MenuSeparator {
    id: control
    implicitWidth: 180 * VwaTheme.scale
    implicitHeight: 9 * VwaTheme.scale
    verticalPadding: 4 * VwaTheme.scale
    horizontalPadding: 8 * VwaTheme.scale
    contentItem: Rectangle {
        implicitWidth: 164 * VwaTheme.scale
        implicitHeight: 1
        color: VwaTheme.line
    }
}
