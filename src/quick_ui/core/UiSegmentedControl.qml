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

    Rectangle {
        anchors.fill: parent
        radius: 10
        color: segments.theme.segmentTrack
        border.width: 1
        border.color: segments.theme.glassBorderSubtle
    }
    Rectangle {
        visible: segments.labels.length > 0 && segments.currentIndex >= 0
        x: 3 + segments.segmentWidth * Math.max(0, Math.min(segments.currentIndex, segments.labels.length - 1))
        y: 4; width: segments.segmentWidth; height: Math.max(0, parent.height - 5)
        radius: 7.5
        color: segments.theme.glassShadowSoft
        Behavior on x {
            enabled: !segments.theme.reduceMotion
            NumberAnimation { duration: 150; easing.type: Easing.OutCubic }
        }
        Rectangle {
            anchors.fill: parent
            anchors.bottomMargin: 2
            radius: parent.radius
            color: segments.theme.segmentThumb
            border.width: 1
            border.color: segments.theme.glassBorder
            Rectangle {
                visible: segments.theme.glassEnabled
                anchors.fill: parent
                anchors.margins: 1
                radius: Math.max(0, parent.radius - 1)
                gradient: Gradient {
                    GradientStop { position: 0.0; color: segments.theme.glassSheenTop }
                    GradientStop { position: 0.6; color: "transparent" }
                    GradientStop { position: 1.0; color: segments.theme.glassSheenBottom }
                }
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.leftMargin: 6
                anchors.rightMargin: 6
                anchors.topMargin: 1
                height: 1
                color: segments.theme.glassSpecular
            }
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
