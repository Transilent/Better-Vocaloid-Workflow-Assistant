import QtQuick
import QtQuick.Layouts
import ".."

Item {
    id: segments
    required property QtObject theme
    property var labels: []
    property var tooltips: []
    property int currentIndex: 0
    signal activated(int index)
    readonly property int labelPadding: 22
    readonly property real minimumSegmentWidth: {
        let widest = 0
        for (const label of labels) {
            widest = Math.max(widest, metrics.advanceWidth(label))
        }
        return Math.ceil(widest + labelPadding)
    }
    implicitWidth: Math.max(120, labels.length * minimumSegmentWidth + 6)
    FontMetrics {
        id: metrics
        font.family: segments.theme.uiFont
        font.pixelSize: 13
        font.weight: Font.DemiBold
    }
    implicitHeight: 34
    property real segmentWidth: Math.max(0, width - 6) / Math.max(1, labels.length)

    Rectangle { anchors.fill: parent; radius: 9; color: segments.theme.segmentTrack }
    Rectangle {
        visible: segments.labels.length > 0 && segments.currentIndex >= 0
        x: 3 + segments.segmentWidth * Math.max(0, Math.min(segments.currentIndex, segments.labels.length - 1))
        y: 4; width: segments.segmentWidth; height: Math.max(0, parent.height - 5)
        radius: 7
        color: Qt.rgba(0, 0, 0, segments.theme.dark ? .25 : .08)
        Behavior on x {
            enabled: !segments.theme.reduceMotion
            NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
        }
        Rectangle {
            anchors.fill: parent
            anchors.bottomMargin: 2
            radius: parent.radius
            color: segments.theme.segmentThumb
        }
    }
    RowLayout {
        id: choices
        anchors.fill: parent
        anchors.margins: 3
        spacing: 0
        Repeater {
            model: segments.labels
            delegate: UiButton {
                required property string modelData
                required property int index
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: segments.segmentWidth
                topPadding: 0; bottomPadding: 0
                leftPadding: 11; rightPadding: 11
                font.pixelSize: 13
                theme: segments.theme
                quiet: true
                text: modelData
                helpText: segments.tooltips[index] || ""
                explainTruncation: segments.tooltips.length > 0
                font.weight: index === segments.currentIndex ? Font.DemiBold : Font.Normal
                Accessible.selected: index === segments.currentIndex
                onClicked: segments.activated(index)
            }
        }
    }
}
