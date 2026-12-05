import QtQuick
import Vwa.AudioGraphs 1.0
import "ChorusWaveform.js" as Wave
import "core"

CoreTimelineCanvas {
    id: pair
    objectName: "chorusPairLane"
    required property QtObject theme
    required property QtObject controller
    required property var view
    required property int headerWidth
    property int studioTool: -1
    property int studioGrid: 16
    timelineTheme: theme
    showPlayhead: true
    enableAudioTransport: true
    transportEnabled: false
    renderPianoGrid: false
    timeInset: headerWidth + 1
    timeStart: controller.viewFirst
    timeSpan: Math.max(.01, controller.viewSpan)
    timeOrigin: view.first
    timeLimit: view.last
    snapDivision: studioGrid
    bpm: controller.studio.tempo
    playheadTime: controller.position
    onTimeViewportRequested: (first, span) => controller.viewport(first, span)
    property var guidePeaks: []
    property var takePeaks: []
    property var guideAlternates: ({})
    property var takeAlternates: ({})
    property real movement: 0
    property real anchorTime: NaN
    readonly property var guide: view.reference
    readonly property var take: view.take
    readonly property real totalShift: view.shiftMs + movement
    readonly property bool canAlign: !!take.id && take.role === "vocal"
        && view.rangeLast > view.rangeFirst
    Rectangle { anchors.fill: parent; color: pair.theme.bgBase; z: -2 }
    clip: true
    implicitHeight: Math.round(108 * theme.scale)

    function rebuild() {
        if (!visible)
            return
        guidePeaks = guide.id ? controller.peaks(guide.id) : []
        takePeaks = take.id ? controller.peaks(take.id) : []
        guideAlternates = Wave.alternatePeaks(guide, controller)
        takeAlternates = Wave.alternatePeaks(take, controller)
    }
    function t(text) { return quickTranslation.text(text) }

    onVisibleChanged: rebuild()
    Connections {
        target: pair.controller
        function onChanged() { pair.rebuild() }
    }

    Rectangle {
        x: 1
        y: pair.timeRulerHeight
        width: pair.headerWidth
        height: Math.max(1, parent.height - y - 1)
        color: pair.theme.raised
        Text {
            x: 8
            y: parent.height * .25 - height / 2
            width: parent.width - 16
            text: pair.guide.name || pair.t("时间参照")
            color: pair.theme.success
            elide: Text.ElideRight
            textFormat: Text.PlainText
            font.pixelSize: Math.round(11 * pair.theme.scale)
        }
        Text {
            x: 8
            y: parent.height * .75 - height / 2
            width: parent.width - 16
            text: pair.take.name || pair.t("选中音轨")
            color: pair.theme.accent
            elide: Text.ElideRight
            textFormat: Text.PlainText
            font.pixelSize: Math.round(11 * pair.theme.scale)
        }
    }
    Item {
        id: wave
        x: pair.headerWidth + 1
        y: pair.timeRulerHeight
        width: Math.max(1, parent.width - x - 1)
        height: Math.max(1, parent.height - y - 1)
        clip: true
        Rectangle {
            readonly property real timeScale: wave.width / pair.timeSpan
            x: Math.max(0, (pair.view.rangeFirst - pair.timeStart) * timeScale)
            y: wave.height / 2
            width: Math.max(0, Math.min(wave.width, (pair.view.rangeLast - pair.timeStart) * timeScale) - x)
            height: wave.height / 2
            color: pair.theme.selected
            opacity: .55
        }
        Rectangle { width: 1; height: wave.height; color: pair.theme.line }
        Rectangle { y: wave.height / 2; width: wave.width; height: 1; color: pair.theme.line }
        ChorusWaveformItem {
            width: wave.width
            height: wave.height / 2
            viewport: [pair.timeStart, pair.timeSpan]
            ink: pair.theme.success
            source: { return {peaks: pair.guidePeaks, offset: pair.guide.offset || 0,
                duration: pair.guide.duration || 0, timing: [], takes: pair.guide.takes || [],
                alternates: pair.guideAlternates} }
        }
        ChorusWaveformItem {
            y: wave.height / 2
            width: wave.width
            height: wave.height / 2
            viewport: [pair.timeStart, pair.timeSpan, pair.view.rangeFirst, pair.view.rangeLast,
                isFinite(pair.anchorTime) ? 0 : pair.movement / 1000]
            ink: pair.theme.accent
            source: { return {peaks: pair.takePeaks, offset: pair.take.offset || 0,
                duration: pair.take.duration || 0, timing: pair.take.timing || [], takes: pair.take.takes || [],
                alternates: pair.takeAlternates} }
        }

        Repeater {
            model: pair.view.anchors
            Item {
                required property var modelData
                required property int index
                readonly property bool dragged: Math.abs(pair.anchorTime - modelData.time) < .001
                x: (modelData.time - pair.timeStart + (dragged ? pair.movement / 1000 : 0))
                    * wave.width / Math.max(.01, pair.timeSpan)
                y: wave.height * .50
                width: Math.round(2 * pair.theme.scale)
                height: wave.height * .49
                Rectangle { anchors.fill: parent; color: pair.theme.accent; opacity: parent.dragged ? 1 : .68 }
                Rectangle {
                    width: Math.round(9 * pair.theme.scale)
                    height: width
                    rotation: 45
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.top: parent.top
                    anchors.topMargin: 5
                    color: pair.theme.accent
                }
                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: 3
                    visible: parent.dragged || parent.index === 0
                        || (parent.modelData.time - pair.view.anchors[parent.index - 1].time)
                            * wave.width / pair.timeSpan >= 15 * pair.theme.scale
                    text: parent.modelData.label
                    font.pixelSize: Math.round(10 * pair.theme.scale)
                    color: pair.theme.text
                    textFormat: Text.PlainText
                }
            }
        }
        Text {
            anchors.right: parent.right
            anchors.rightMargin: 8
            anchors.top: parent.top
            anchors.topMargin: 5
            text: (pair.totalShift > 0 ? "+" : "") + Math.round(pair.totalShift) + " ms"
            color: pair.theme.text
            font.pixelSize: Math.round(11 * pair.theme.scale)
        }
        MouseArea {
            id: guideSeek
            y: 0
            height: parent.height / 2
            width: parent.width
            cursorShape: Qt.PointingHandCursor
            preventStealing: true
            function seekAt(x) {
                pair.controller.seek(pair.timeStart + Math.max(0, Math.min(1, x / Math.max(1, width))) * pair.timeSpan)
            }
            onPressed: mouse => {
                pair.controller.setFollowHold(true)
                seekAt(mouse.x)
            }
            onPositionChanged: mouse => { if (pressed) seekAt(mouse.x) }
            onReleased: pair.controller.setFollowHold(false)
            onCanceled: pair.controller.setFollowHold(false)
        }
        MouseArea {
            id: hand
            objectName: "chorusTimeDrag"
            y: parent.height / 2
            height: parent.height / 2
            width: parent.width
            cursorShape: pair.canAlign ? Qt.SizeHorCursor : Qt.PointingHandCursor
            property real pressX
            property real middleStart
            property real middleSpan
            acceptedButtons: Qt.LeftButton | Qt.MiddleButton
            onWheel: wheel => wheel.accepted = pair.trackWheel(wheel, wheel.x + pair.timeInset)
            function seek(x) {
                pair.controller.seek(pair.timeStart + Math.max(0, Math.min(1, x / Math.max(1, width))) * pair.timeSpan)
            }
            onPressed: mouse => {
                pair.controller.setFollowHold(true)
                pressX = mouse.x
                if (mouse.button === Qt.MiddleButton) {
                    middleStart = pair.timeStart
                    middleSpan = pair.timeSpan
                    return
                }
                pair.movement = 0
                pair.anchorTime = NaN
                if (!pair.canAlign)
                    return
                let near = 13 * pair.theme.scale
                for (const item of pair.view.anchors) {
                    const x = (item.time - pair.timeStart) * width / pair.timeSpan
                    if (Math.abs(x - pressX) < near) {
                        near = Math.abs(x - pressX)
                        pair.anchorTime = item.time
                    }
                }
            }
            onPositionChanged: mouse => {
                if (pressed && mouse.buttons & Qt.MiddleButton)
                    pair.dragTimeViewport(middleStart, mouse.x - pressX, middleSpan)
                else if (pressed && pair.canAlign)
                    pair.movement = 1000 * (mouse.x - pressX) * pair.timeSpan / width
            }
            onReleased: mouse => {
                pair.controller.setFollowHold(false)
                if (mouse.button === Qt.MiddleButton) return
                const exact = pair.snapToGrid(pair.timeAt(mouse.x + pair.timeInset), mouse.modifiers)
                if (pair.studioTool === 1) {
                    pair.controller.addTimeAnchor(exact)
                    return
                }
                if (!pair.canAlign) {
                    seek(mouse.x)
                    return
                }
                const drag = Math.abs(mouse.x - pressX) >= 4
                const delta = 1000 * (mouse.x - pressX) * pair.timeSpan / width
                const anchor = pair.anchorTime
                pair.movement = 0
                pair.anchorTime = NaN
                if (drag && isFinite(anchor))
                    pair.controller.moveTimeAnchor(anchor, pair.snapToGrid(anchor + delta / 1000, mouse.modifiers))
                else if (drag && pair.studioTool !== 0) {
                    const start = pair.timeAt(pressX + pair.timeInset)
                    pair.controller.addTimeAnchor(start)
                    pair.controller.moveTimeAnchor(start, exact)
                }
                else
                    seek(mouse.x)
            }
            onCanceled: {
                pair.controller.setFollowHold(false)
                pair.movement = 0
                pair.anchorTime = NaN
            }
        }
    }
}
