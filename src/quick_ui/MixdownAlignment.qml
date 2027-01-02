import QtQuick
import VwaTheme
import VwaControls as Styled
import QtQuick.Controls
import QtQuick.Layouts
import Vwa.AudioGraphs 1.0
import "core"

ColumnLayout {
    id: root
    objectName: "mixdownAlignment"
    required property QtObject theme
    required property QtObject controller
    required property var tracks
    required property real positionMs
    required property bool canSeek
    required property bool canEdit

    readonly property var state: controller.alignment
    readonly property var durations: state.durations || ({})
    readonly property var errors: state.errors || ({})
    readonly property var lanes: tracks.filter(row => row.id === "instrumental")
                                  .concat(tracks.filter(row => row.id !== "instrumental"))
    readonly property var active: {
        const selected = lanes.find(row => row.id === selectedId && row.path);
        return selected || lanes.find(row => row.id !== "instrumental" && row.path) || null;
    }
    readonly property real totalMs: Math.max(1, ...lanes.map(row =>
        Number(durations[row.id] || 0) + Number(row.offset || 0) * 1000))
    readonly property real minSpan: Math.min(totalMs, 250)
    readonly property real span: clamp(totalMs / zoom, minSpan, totalMs)
    readonly property real maxStart: Math.max(0, totalMs - span)
    readonly property real start: clamp(pan, 0, maxStart)
    readonly property int labelWidth: Math.round(116 * theme.scale)
    readonly property int rulerHeight: Math.round(25 * theme.scale)
    readonly property var inks: [theme.attention, theme.success, theme.accent, theme.text]
    readonly property string lanePositions: lanes.map(row => row.id + ":" + row.offset).join("|")
    property var windows: ({})
    property real windowStart: 0
    property real windowSpan: 0
    property string selectedId: ""
    property string draggingId: ""
    property real dragMs: 0
    property real zoom: 1
    property real pan: 0

    spacing: Math.round(7 * theme.scale)

    function tr(message) {
        return typeof quickTranslation !== "undefined" && quickTranslation ? quickTranslation.text(message) : message;
    }
    function clamp(value, low, high) { return Math.min(high, Math.max(low, value)); }
    function time(ms, precise) {
        const seconds = Math.floor(Math.max(0, ms) / 1000);
        const fraction = Math.floor(Math.max(0, ms)) % 1000;
        return Math.floor(seconds / 60) + ":" + ("0" + seconds % 60).slice(-2)
            + (precise ? "." + ("00" + fraction).slice(-3) : "");
    }
    function setZoom(factor) {
        const next = clamp(zoom * factor, 1, totalMs / minSpan);
        const at = positionMs >= start && positionMs <= start + span
            ? positionMs : start + span * 0.5;
        const relative = (at - start) / span;
        const nextSpan = clamp(totalMs / next, minSpan, totalMs);
        pan = clamp(at - relative * nextSpan, 0, totalMs - nextSpan);
        zoom = next;
    }
    function resetView() { pan = 0; zoom = 1; }
    function seek(fraction) {
        if (canSeek)
            controller.commitSeek(Math.round(start + clamp(fraction, 0, 1) * span));
    }
    function refresh() {
        if (!visible || state.status === "empty") {
            windows = ({});
            windowSpan = 0;
            return;
        }
        const margin = Math.min(600000, windowSpan * .25);
        if (windowSpan === span && Math.abs(start - windowStart) <= margin)
            return;
        windowStart = start;
        windowSpan = span;
        windows = controller.alignmentWindow(start, start + span);
    }
    function clearDrag() { draggingId = ""; dragMs = 0; }
    function invalidateWindows() {
        windowSpan = 0;
        Qt.callLater(refresh);
    }

    onVisibleChanged: {
        if (!visible) clearDrag();
        invalidateWindows();
    }
    onStateChanged: {
        if (state.status === "empty") resetView();
        else if (draggingId && !durations[draggingId]) clearDrag();
        invalidateWindows();
    }
    onLanePositionsChanged: invalidateWindows()
    onStartChanged: Qt.callLater(refresh)
    onSpanChanged: Qt.callLater(refresh)

    RowLayout {
        Layout.fillWidth: true
        spacing: Math.round(6 * root.theme.scale)
        Text {
            Layout.fillWidth: true
            text: root.tr("人声与伴奏对齐")
            color: root.theme.text
            font.pixelSize: Math.round(15 * root.theme.scale)
            font.weight: Font.DemiBold
            elide: Text.ElideRight
        }
        UiButton {
            objectName: "mixdownAlignmentZoomOut"
            theme: root.theme
            text: "−"
            Accessible.name: root.tr("缩小时间轴")
            ToolTip.visible: hovered
            ToolTip.text: Accessible.name
            enabled: root.zoom > 1
            onClicked: root.setZoom(.5)
        }
        UiButton {
            objectName: "mixdownAlignmentZoomIn"
            theme: root.theme
            text: "+"
            Accessible.name: root.tr("放大时间轴")
            ToolTip.visible: hovered
            ToolTip.text: Accessible.name
            enabled: root.span > root.minSpan
            onClicked: root.setZoom(2)
        }
        UiButton {
            objectName: "mixdownAlignmentFit"
            theme: root.theme
            text: root.tr("全曲")
            enabled: root.zoom > 1
            onClicked: root.resetView()
        }
    }
    Text {
        Layout.fillWidth: true
        text: root.tr("向左右拖动歌声，伴奏固定。点时间尺可试听该处。")
        color: root.theme.muted
        wrapMode: Text.Wrap
        font.pixelSize: Math.round(11 * root.theme.scale)
    }

    UiG2Rect {
        id: timeline
        objectName: "mixdownAlignmentTimeline"
        Layout.fillWidth: true
        Layout.fillHeight: true
        fillColor: root.theme.base
        radius: VwaTheme.radiusSm
        borderWidth: 1
        borderColor: root.theme.line
        clip: true

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 1
            spacing: 1
            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: false
                Layout.minimumHeight: root.rulerHeight
                Layout.preferredHeight: root.rulerHeight
                Layout.maximumHeight: root.rulerHeight
                spacing: 1
                Item { Layout.preferredWidth: root.labelWidth }
                Item {
                    id: ruler
                    objectName: "mixdownAlignmentRuler"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Repeater {
                        model: root.totalMs > 1 ? 5 : 0
                        Text {
                            required property int index
                            x: root.clamp(ruler.width * index / 4 - implicitWidth / 2, 3,
                                          Math.max(3, ruler.width - implicitWidth - 3))
                            anchors.verticalCenter: parent.verticalCenter
                            text: root.time(root.start + root.span * index / 4, root.span < 15000)
                            color: root.theme.muted
                            font.family: "Consolas"
                            font.pixelSize: Math.round(10 * root.theme.scale)
                        }
                    }
                    MouseArea {
                        anchors.fill: parent
                        enabled: root.canSeek
                        cursorShape: Qt.PointingHandCursor
                        onClicked: mouse => root.seek(mouse.x / width)
                    }
                }
            }

            Flickable {
                id: laneViewport
                objectName: "laneViewport"
                Layout.minimumHeight: Math.round(108 * root.theme.scale)
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: width
                contentHeight: laneColumn.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                flickableDirection: Flickable.VerticalFlick
                interactive: contentHeight > height && !root.draggingId
                ScrollBar.vertical: UiScrollBar { theme: root.theme; policy: laneViewport.contentHeight > laneViewport.height ? ScrollBar.AsNeeded : ScrollBar.AlwaysOff }

                ColumnLayout {
                    id: laneColumn
                    width: laneViewport.width
                    height: Math.max(laneViewport.height, implicitHeight)
                    spacing: 1
                    Repeater {
                        model: root.lanes.length
                        RowLayout {
                            id: lane
                            required property int index
                            readonly property var row: root.lanes[index] || ({})
                            readonly property string identifier: row.id || ""
                            readonly property bool backing: identifier === "instrumental"
                            readonly property bool loaded: !!root.durations[identifier]
                            readonly property bool selected: !backing && root.active !== null && root.active.id === identifier
                            readonly property real offset: Number(row.offset || 0) * 1000
                            readonly property color ink: root.inks[index % root.inks.length]
                            Layout.fillWidth: true
                            Layout.fillHeight: root.lanes.length <= 5
                            Layout.minimumHeight: Math.round(44 * root.theme.scale)
                            Layout.preferredHeight: Math.round(52 * root.theme.scale)
                            spacing: 1

                    UiButton {
                        Layout.preferredWidth: root.labelWidth
                        Layout.fillHeight: true
                        theme: root.theme
                        text: root.tr(String(lane.row.label || ""))
                        leftAligned: true
                        quiet: true
                        enabled: !lane.backing && !!lane.row.path
                        selected: lane.selected
                        ToolTip.text: lane.backing ? root.tr("伴奏是对齐基准") : String(lane.row.name || "")
                        ToolTip.visible: hovered && !!ToolTip.text
                        onClicked: root.selectedId = lane.identifier
                    }
                    Rectangle {
                        id: plot
                        objectName: "mixdownAlignmentLane-" + lane.identifier
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        color: lane.selected ? root.theme.selected : root.theme.surface
                        clip: true

                        Repeater {
                            model: 3
                            Rectangle {
                                required property int index
                                x: Math.round(plot.width * (index + 1) / 4)
                                width: 1
                                height: plot.height
                                color: root.theme.line
                            }
                        }
                        Rectangle {
                            y: Math.floor(plot.height / 2)
                            width: plot.width
                            height: 1
                            color: root.theme.line
                        }
                        MixdownWaveformItem {
                            anchors.fill: parent
                            segment: root.windows[lane.identifier] || ({})
                            viewport: [root.start, root.span, root.draggingId === lane.identifier ? root.dragMs : 0,
                                lane.offset + Number(root.durations[lane.identifier] || 0)]
                            ink: lane.ink
                        }
                        Text {
                            visible: !lane.loaded
                            anchors.verticalCenter: parent.verticalCenter
                            x: Math.round(9 * root.theme.scale)
                            width: Math.max(0, parent.width - 2 * x)
                            text: lane.row.path ? (root.errors[lane.identifier] || root.tr("正在读取音频波形…"))
                                                : root.tr("未选素材")
                            textFormat: Text.PlainText
                            color: root.errors[lane.identifier] ? root.theme.attention : root.theme.muted
                            font.pixelSize: Math.round(11 * root.theme.scale)
                            elide: Text.ElideRight
                            ToolTip.visible: laneHover.hovered && truncated
                            ToolTip.text: text
                            HoverHandler { id: laneHover }
                        }
                        MouseArea {
                            id: gesture
                            anchors.fill: parent
                            readonly property bool canDrag: root.canEdit && !lane.backing && lane.loaded
                            property real pressX: 0
                            property real pressSpan: 0
                            property real pressOffset: 0
                            property string pressPath: ""
                            property bool moved: false
                            enabled: root.canSeek || canDrag
                            preventStealing: canDrag
                            cursorShape: canDrag ? (pressed && moved ? Qt.ClosedHandCursor : Qt.OpenHandCursor)
                                                 : Qt.PointingHandCursor
                            onPressed: mouse => {
                                forceActiveFocus(Qt.MouseFocusReason);
                                pressX = mouse.x;
                                pressSpan = root.span;
                                pressOffset = lane.offset;
                                pressPath = String(lane.row.path || "");
                                moved = false;
                                if (!lane.backing && pressPath) {
                                    root.selectedId = lane.identifier;
                                    root.invalidateWindows();
                                }
                            }
                            onPositionChanged: mouse => {
                                if (!pressed || !canDrag || pressPath !== lane.row.path) return;
                                const dx = mouse.x - pressX;
                                if (!moved && Math.abs(dx) < 4 * root.theme.scale) return;
                                moved = true;
                                root.draggingId = lane.identifier;
                                const delta = root.clamp(dx / Math.max(1, width), -1, 1) * pressSpan;
                                root.dragMs = Math.round(root.clamp(pressOffset + delta, -600000, 600000)) - pressOffset;
                            }
                            onReleased: mouse => {
                                if (moved && canDrag && root.draggingId === lane.identifier && pressPath === lane.row.path
                                        && lane.offset === pressOffset && root.dragMs !== 0)
                                    root.controller.setTrack(lane.identifier, "offset", (pressOffset + root.dragMs) / 1000);
                                else if (!moved)
                                    root.seek(mouse.x / width);
                                root.clearDrag();
                            }
                            onCanceled: root.clearDrag()
                        }
                    }
                }
            }
                }
            }
        }
        Rectangle {
            objectName: "mixdownAlignmentPlayhead"
            visible: root.canSeek && root.positionMs >= root.start && root.positionMs <= root.start + root.span
            x: root.labelWidth + 2 + (root.positionMs - root.start) * ruler.width / root.span
            y: root.rulerHeight
            width: Math.max(1, Math.round(root.theme.scale))
            height: Math.max(0, parent.height - y)
            color: root.theme.accent
        }
    }
    Styled.Slider {
        id: panSlider
        objectName: "mixdownAlignmentPan"
        Layout.fillWidth: true
        Layout.preferredHeight: Math.round(18 * root.theme.scale)
        from: 0
        to: Math.max(1, root.maxStart)
        value: root.start
        enabled: root.maxStart > 0
        visible: enabled
        wheelEnabled: false
        Accessible.name: root.tr("滚动时间轴")
        onMoved: root.pan = value
        background: Rectangle {
            y: (panSlider.height - height) / 2
            width: panSlider.width
            height: Math.round(6 * root.theme.scale)
            radius: height / 2
            color: root.theme.line
        }
        handle: Rectangle {
            width: Math.max(20 * root.theme.scale, panSlider.width * root.span / root.totalMs)
            height: Math.round(10 * root.theme.scale)
            x: panSlider.visualPosition * (panSlider.width - width)
            y: (panSlider.height - height) / 2
            radius: height / 2
            color: panSlider.pressed || panSlider.activeFocus ? root.theme.accent : root.theme.muted
        }
    }
    RowLayout {
        Layout.fillWidth: true
        spacing: Math.round(6 * root.theme.scale)
        Text {
            Layout.fillWidth: true
            text: root.active ? root.tr(String(root.active.label)) + " · " + root.tr("对齐偏移")
                              : root.tr("选择歌声文件后即可对齐")
            color: root.theme.muted
            font.pixelSize: Math.round(11 * root.theme.scale)
            elide: Text.ElideRight
        }
        UiNumberField {
            objectName: "mixdownAlignmentOffset"
            Layout.preferredWidth: Math.round(94 * root.theme.scale)
            theme: root.theme
            fieldLabel: root.tr("对齐偏移")
            unit: "ms"
            currentValue: root.active ? Math.round(root.active.offset * 1000
                + (root.draggingId === root.active.id ? root.dragMs : 0)) : 0
            minimum: -600000
            maximum: 600000
            decimals: 0
            arrowStep: 10
            scopeKey: root.active ? root.lanes.indexOf(root.active) : -1
            enabled: root.active !== null && root.canEdit
            onCommitted: (scope, value) => {
                if (root.active)
                    root.controller.setTrack(root.active.id, "offset", value / 1000);
            }
        }
        UiButton {
            objectName: "mixdownAlignmentReset"
            theme: root.theme
            text: root.tr("归零")
            enabled: root.canEdit && root.active !== null && root.active.offset !== 0
            onClicked: root.controller.setTrack(root.active.id, "offset", 0)
        }
        UiButton {
            theme: root.theme
            visible: root.state.status === "error" || root.state.status === "partial"
            text: root.tr("重读波形")
            onClicked: root.controller.retryAlignment()
        }
    }
}
