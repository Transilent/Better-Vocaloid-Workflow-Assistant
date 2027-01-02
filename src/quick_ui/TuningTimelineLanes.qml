import QtQuick
import QtQuick.Controls
import "core"

Item {
    id: lanesLayer
    required property var timeline
    anchors.fill: parent

    Repeater {
        id: laneInputs
        model: lanesLayer.timeline.multi ? lanesLayer.timeline.laneTracks : []
        Item {
            id: laneInput
            required property var modelData
            required property int index
            objectName: "tuningTrackLane_" + String(modelData.track.id)
            x: 0
            y: lanesLayer.timeline.laneY(index)
            width: lanesLayer.timeline.plotRight
            height: lanesLayer.timeline.laneRowHeight
            Accessible.role: Accessible.Pane
            Accessible.name: String(modelData.track.name || modelData.track.id)
            Accessible.description: lanesLayer.timeline.laneDescription(modelData)

            MouseArea {
                id: laneHit
                property bool headerPress: false
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton | Qt.MiddleButton
                hoverEnabled: true
                preventStealing: true
                cursorShape: Qt.PointingHandCursor
                onPressed: mouse => {
                    const tl = lanesLayer.timeline
                    if (tl.view.busy) {
                        mouse.accepted = false
                        return
                    }
                    headerPress = mouse.button === Qt.LeftButton && mouse.x < tl.plotLeft
                    tl.forceActiveFocus(Qt.MouseFocusReason)
                    if (mouse.button === Qt.MiddleButton) {
                        tl.gestureType = "pan"
                        tl.panGesture = tl.beginPan(mouse.x, mouse.y)
                    } else if (mouse.x >= tl.plotLeft) {
                        tl.startRange(mouse.x - tl.plotLeft, mouse.y, mouse.modifiers)
                    }
                }
                onPositionChanged: function(mouse) {
                    const tl = lanesLayer.timeline
                    if (pressed && tl.panGesture) {
                        tl.movePan(tl.panGesture, mouse.x, mouse.y)
                        return
                    }
                    if (pressed && isFinite(tl.pressTime))
                        tl.dragTime = tl.snapAt(tl.timeForPlotX(mouse.x - tl.plotLeft), mouse.modifiers, "")
                    tl.hoveredLaneNote = tl.laneNoteAt(mouse.x,
                        mouse.y + laneInput.y, modelData.track.id)
                }
                onExited: {
                    const tl = lanesLayer.timeline
                    if (tl.hoveredLaneNote
                            && tl.hoveredLaneNote.trackId === String(modelData.track.id))
                        tl.hoveredLaneNote = null
                }
                onReleased: function(mouse) {
                    const tl = lanesLayer.timeline
                    const header = headerPress
                    headerPress = false
                    if (tl.view.busy || mouse.button !== Qt.LeftButton) {
                        tl.clearGesture()
                        return
                    }
                    if (!header && !tl.gestureType)
                        return
                    if (isFinite(tl.pressTime) && tl.finishRange(mouse.x - tl.plotLeft, mouse.modifiers))
                        return
                    if (mouse.x < 0 || mouse.x > width || mouse.y < 0 || mouse.y > height)
                        return
                    const note = tl.laneNoteAt(mouse.x, mouse.y + laneInput.y,
                        modelData.track.id)
                    if (note)
                        tl.selectNote(note)
                    else
                        tl.controller.focusTrack(String(modelData.track.id))
                }
                onCanceled: { headerPress = false; lanesLayer.timeline.clearGesture() }
                onWheel: wheel => wheel.accepted = pressed || lanesLayer.timeline.viewportWheel(wheel, wheel.x - lanesLayer.timeline.plotLeft)
                ToolTip.visible: containsMouse
                ToolTip.delay: 500
                ToolTip.text: lanesLayer.timeline.laneDescription(modelData)
            }
        }
    }

    Repeater {
        model: lanesLayer.timeline.styleBlocks
        Item {
            id: styleBlock
            required property var modelData
            readonly property var region: modelData.region
            readonly property color tint: region.color || lanesLayer.timeline.theme.accent
            readonly property real firstX: lanesLayer.timeline.xForTime(Number(region.start))
            readonly property real lastX: lanesLayer.timeline.xForTime(Number(region.end))
            x: Math.max(lanesLayer.timeline.plotLeft, firstX)
            y: lanesLayer.timeline.rulerHeight + modelData.row * lanesLayer.timeline.regionRowHeight + 1
            width: Math.max(0, Math.min(lanesLayer.timeline.plotRight, lastX) - x)
            height: lanesLayer.timeline.regionBandHeight
            visible: width > 0

            function openRegion() {
                lanesLayer.timeline.regionFocused()
                lanesLayer.timeline.controller.editRegion(String(region.id))
            }

            UiButton {
                id: regionButton
                theme: lanesLayer.timeline.theme
                objectName: "tuningStyleBand_" + String(styleBlock.region.id)
                anchors.fill: parent
                hoverEnabled: true
                padding: 0
                leftPadding: Math.round(5 * lanesLayer.timeline.scale)
                rightPadding: leftPadding
                text: String(styleBlock.region.label)
                enabled: !lanesLayer.timeline.view.busy
                Accessible.name: styleBlock.region.trackName + " · " + text
                ToolTip.visible: (styleDrag.containsMouse || visualFocus) && !styleDrag.pressed
                ToolTip.text: Accessible.name + " · " + lanesLayer.timeline.formatTime(styleBlock.region.start, 3)
                    + " – " + lanesLayer.timeline.formatTime(styleBlock.region.end, 3)
                ToolTip.delay: 500
                onClicked: styleBlock.openRegion()
                contentItem: Text {
                    text: regionButton.text
                    color: lanesLayer.timeline.theme.regionInk
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Math.max(12, Math.round(10 * lanesLayer.timeline.scale))
                    textFormat: Text.PlainText
                }
                background: Rectangle {
                    radius: lanesLayer.timeline.theme.radiusXs
                    color: Qt.darker(styleBlock.tint, styleDrag.containsMouse ? 1 : 1.25)
                    border.color: regionButton.visualFocus || styleBlock.region.id === lanesLayer.timeline.selection.regionId
                        ? lanesLayer.timeline.theme.text : styleBlock.tint
                    Repeater {
                        model: styleDrag.containsMouse && parent.width >= 26 ? 2 : 0
                        Rectangle {
                            required property int index
                            x: index === 0 ? 2 : parent.width - 4
                            y: 3
                            width: 2
                            height: Math.max(0, parent.height - 6)
                            radius: width / 2
                            color: lanesLayer.timeline.theme.regionInk
                            opacity: 0.65
                        }
                    }
                }
            }

            Rectangle {
                visible: styleDrag.pressed && styleDrag.moved && lanesLayer.timeline.gestureType === "clip"
                x: Math.max(lanesLayer.timeline.plotLeft, lanesLayer.timeline.xForTime(styleDrag.start)) - styleBlock.x
                width: Math.max(0, Math.min(lanesLayer.timeline.plotRight, lanesLayer.timeline.xForTime(styleDrag.end))
                    - styleBlock.x - x)
                height: parent.height
                border.color: lanesLayer.timeline.theme.text
                color: Qt.rgba(styleBlock.tint.r, styleBlock.tint.g, styleBlock.tint.b, 0.55)
                radius: lanesLayer.timeline.theme.radiusXs
            }
            MouseArea {
                id: styleDrag
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton
                hoverEnabled: true
                preventStealing: true
                enabled: regionButton.enabled
                property real pressX
                property real start
                property real end
                property bool moved: false
                property string mode: ""
                function grip(x) {
                    const tl = lanesLayer.timeline
                    const hit = Math.min(8 * tl.scale, width / 3)
                    return x < hit && styleBlock.firstX >= tl.plotLeft ? "left"
                        : x > width - hit && styleBlock.lastX <= tl.plotRight ? "right" : "move"
                }
                cursorShape: (pressed ? mode : grip(mouseX)) !== "move" ? Qt.SizeHorCursor
                    : (pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor)
                onPressed: mouse => {
                    lanesLayer.timeline.gestureType = "clip"
                    pressX = mouse.x
                    mode = grip(mouse.x)
                    start = Number(styleBlock.region.start)
                    end = Number(styleBlock.region.end)
                    moved = false
                    regionButton.forceActiveFocus(Qt.MouseFocusReason)
                }
                onPositionChanged: mouse => {
                    const tl = lanesLayer.timeline
                    const delta = mouse.x - pressX
                    if (!pressed || tl.gestureType !== "clip" || (!moved && Math.abs(delta) < 3))
                        return
                    moved = true
                    const first = Number(styleBlock.region.start)
                    const last = Number(styleBlock.region.end)
                    const shift = delta * tl.visibleSpan / tl.plotWidth
                    const track = String(styleBlock.region.trackId)
                    if (mode === "left") {
                        start = tl.clamp(tl.snapAt(first + shift, mouse.modifiers, track),
                                         tl.origin, last - .025)
                    } else if (mode === "right") {
                        end = tl.clamp(tl.snapAt(last + shift, mouse.modifiers, track),
                                       first + .025, tl.fullEnd)
                    } else {
                        const nearFirst = tl.snapAt(first + shift, mouse.modifiers, track) - first
                        const nearLast = tl.snapAt(last + shift, mouse.modifiers, track) - last
                        const snapped = nearFirst === shift ? nearLast : nearLast === shift ? nearFirst
                            : (Math.abs(nearFirst - shift) <= Math.abs(nearLast - shift) ? nearFirst : nearLast)
                        const bounded = tl.clamp(snapped, tl.origin - first, tl.fullEnd - last)
                        start = first + bounded
                        end = last + bounded
                    }
                }
                onReleased: {
                    const tl = lanesLayer.timeline
                    if (tl.gestureType !== "clip")
                        return
                    tl.clearGesture()
                    if (moved) {
                        const nextStart = start
                        const nextEnd = end
                        moved = false
                        tl.regionFocused()
                        tl.controller.moveRegion(String(styleBlock.region.id), nextStart, nextEnd)
                    } else {
                        styleBlock.openRegion()
                    }
                }
                onCanceled: { moved = false; lanesLayer.timeline.clearGesture() }
            }
        }
    }
}
