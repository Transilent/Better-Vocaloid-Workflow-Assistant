import QtQuick
import VwaTheme
import QtQuick.Layouts

UiSurface {
    id: banner
    property string tone: "info"
    property string message: ""
    property alias action: trailing.data
    readonly property color ink: label.color
    readonly property int inset: Math.round(10 * theme.scale)
    implicitWidth: row.implicitWidth + 2 * inset
    implicitHeight: row.implicitHeight + 2 * inset
    tintColor: Qt.tint(theme.surface, Qt.alpha(ink, 0.09))
    borderColor: Qt.alpha(ink, 0.3)

    RowLayout {
        id: row
        anchors.fill: parent
        anchors.margins: banner.inset
        UiText {
            id: label
            theme: banner.theme
            Layout.fillWidth: true
            text: banner.message
            tone: banner.tone === "info" ? "accent" : banner.tone
            wrapMode: Text.Wrap
        }
        RowLayout { id: trailing; visible: children.length > 0 }
    }
}
