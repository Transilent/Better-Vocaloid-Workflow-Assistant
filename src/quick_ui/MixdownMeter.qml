import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

RowLayout {
    id: meter
    objectName: "mixStereoMeter"
    required property QtObject theme
    property real peakLeft: NaN
    property real peakRight: NaN
    property color accentColor: theme.accent
    property string accessibleLabel: ""
    property bool clipped: false
    signal resetRequested()
    implicitWidth: 126
    implicitHeight: 40
    spacing: 4
    Accessible.role: Accessible.ProgressBar
    Accessible.name: accessibleLabel

    function ratio(db) { return isFinite(db) ? Math.max(0, Math.min(1, (db + 60) / 60)) : 0 }
    function display(db) { return isFinite(db) ? db.toFixed(1) : "—" }

    UiButton {
        Layout.preferredWidth: 19
        Layout.preferredHeight: 22
        padding: 0
        theme: meter.theme
        quiet: true
        glyph: meter.clipped ? "issues" : "activity"
        text: meter.clipped ? qsTr("重置削波提示") : qsTr("当前未削波")
        selected: meter.clipped
        selectedTint: meter.theme.error
        onClicked: meter.resetRequested()
    }

    ColumnLayout {
        Layout.fillWidth: true
        spacing: 1
        Repeater {
            model: ["L", "R"]
            delegate: RowLayout {
                id: channel
                required property int index
                required property string modelData
                readonly property real peak: index === 0 ? meter.peakLeft : meter.peakRight
                property real hold: NaN
                Layout.fillWidth: true
                spacing: 3
                onPeakChanged: {
                    if (!isFinite(peak)) { hold = NaN; release.stop() }
                    else if (!isFinite(hold) || peak >= hold) { hold = peak; release.restart() }
                    else if (!release.running) release.start()
                }
                Timer { id: release; interval: 950; onTriggered: channel.hold = channel.peak }
                Text {
                    text: channel.modelData
                    color: meter.theme.muted; font.family: meter.theme.monoFont; font.pixelSize: 10
                }
                Rectangle {
                    Layout.fillWidth: true; Layout.minimumWidth: 16; Layout.preferredHeight: 6
                    radius: meter.theme.radiusXs; color: meter.theme.bgBase
                    Rectangle {
                        width: parent.width * meter.ratio(channel.peak)
                        height: parent.height; radius: parent.radius
                        color: channel.peak >= 0 ? meter.theme.error : meter.accentColor
                        Behavior on width {
                            enabled: !meter.theme.reduceMotion
                            NumberAnimation { duration: 75; easing.type: Easing.OutCubic }
                        }
                    }
                    Repeater {
                        model: [0, .25, .5, .75, 1]
                        Rectangle {
                            required property real modelData
                            x: Math.max(0, Math.round((parent.width - 1) * modelData))
                            width: 1; height: parent.height
                            color: meter.theme.line
                        }
                    }
                    Rectangle {
                        visible: isFinite(channel.hold)
                        x: Math.max(0, Math.round((parent.width - 2) * meter.ratio(channel.hold)))
                        width: 2; height: parent.height; color: meter.theme.text
                    }
                }
                Text {
                    Layout.preferredWidth: 30
                    text: meter.display(channel.peak)
                    horizontalAlignment: Text.AlignRight
                    color: meter.theme.muted; font.family: meter.theme.monoFont; font.pixelSize: 10
                }
            }
        }
        Text {
            Layout.fillWidth: true
            horizontalAlignment: Text.AlignRight
            text: "−60  −30  0 dB"
            color: meter.theme.muted; font.family: meter.theme.monoFont; font.pixelSize: 8
            elide: Text.ElideRight
        }
    }
    HoverHandler { id: hover }
    ToolTip.visible: hover.hovered
    ToolTip.delay: 500
    ToolTip.text: accessibleLabel + " · L " + display(peakLeft) + " dB / R " + display(peakRight) + " dB"
        + "\n" + qsTr("短线标记最近的峰值。点击削波灯可清除提醒。")
}
