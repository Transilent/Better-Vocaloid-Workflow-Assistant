import QtQuick
import QtQuick.Shapes
import QtQuick.Controls
import ".."

UiButton {
    id: node
    property string status: "idle"
    property int count: 0
    property real fraction: -1
    property bool active: false
    property bool currentStage: false
    property bool managedPill: false
    property string summary: ""
    selected: active || currentStage
    liquidSelected: managedPill
    borderlessSelected: true
    quiet: true
    leftPadding: 8
    rightPadding: 8
    topPadding: 0
    bottomPadding: 0
    implicitHeight: 26
    Accessible.description: summary
    ToolTip.visible: (hovered || visualFocus) && !!summary
    ToolTip.text: summary

    contentItem: Row {
        spacing: 5
        Item {
            width: 12
            height: 12
            anchors.verticalCenter: parent.verticalCenter
            UiStatusDot {
                theme: node.theme
                state: node.status
                anchors.centerIn: parent
                size: 7
                visible: node.status !== "running"
            }
            Shape {
                id: meter
                anchors.fill: parent
                visible: node.status === "running"
                preferredRendererType: Shape.CurveRenderer
                ShapePath {
                    fillColor: "transparent"
                    strokeColor: node.theme.line
                    strokeWidth: 1.5
                    PathAngleArc { centerX: 6; centerY: 6; radiusX: 5; radiusY: 5; startAngle: -90; sweepAngle: 360 }
                }
                ShapePath {
                    fillColor: "transparent"
                    strokeColor: node.theme.accent
                    strokeWidth: 1.6
                    capStyle: ShapePath.RoundCap
                    PathAngleArc {
                        centerX: 6; centerY: 6; radiusX: 5; radiusY: 5
                        startAngle: -90
                        sweepAngle: node.fraction < 0 ? 120 : Math.max(16, 360 * Math.min(1, node.fraction))
                    }
                }
                SequentialAnimation on opacity {
                    running: meter.visible && !node.theme.reduceMotion
                    loops: Animation.Infinite
                    NumberAnimation { to: .52; duration: 700; easing.type: Easing.InOutSine }
                    NumberAnimation { to: 1; duration: 700; easing.type: Easing.InOutSine }
                    onStopped: meter.opacity = 1
                }
            }
        }

        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: node.text
            color: (node.active || node.currentStage) ? node.theme.accent
                : node.hovered ? node.theme.text
                : node.status === "idle" ? node.theme.muted : node.theme.text
            Behavior on color {
                enabled: !node.theme.reduceMotion
                ColorAnimation { duration: 110 }
            }
            font.family: node.theme.uiFont
            font.pixelSize: 12
            font.weight: (node.active || node.currentStage) ? Font.DemiBold : Font.Medium
        }
        UiBadge {
            anchors.verticalCenter: parent.verticalCenter
            theme: node.theme
            visible: !!text
            text: node.status === "running" && node.fraction >= 0 ? Math.round(100 * node.fraction) + "%"
                : node.count > 0 ? String(node.count) : ""
        }
    }
}
