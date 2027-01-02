import QtQuick
import QtQuick.Controls
import QtQuick.Shapes
import "core"

Item {
    id: interactionLayer
    required property var lane
    required property var overlays

    x: lane.headerWidth + 1
    y: 1
    width: Math.max(1, parent.width - x - 1)
    height: Math.max(1, parent.height - 2)
    clip: true

    Shape {
        anchors.fill: parent
        visible: interactionLayer.lane.stroke.length > 1
        ShapePath {
            strokeColor: interactionLayer.lane.drawnCurveColor
            strokeWidth: 2.4
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            fillColor: "transparent"
            PathPolyline {
                path: interactionLayer.lane.stroke.map(point =>
                    Qt.point(interactionLayer.lane.timeToPlotX(point.time), interactionLayer.lane.midiToY(point.note)))
            }
        }
    }

    Item {
        objectName: "chorusPitchPlayhead"
        readonly property real px: Math.round((interactionLayer.lane.controller.position - interactionLayer.lane.timeStart)
            * parent.width / Math.max(.01, interactionLayer.lane.timeSpan))
        x: px
        y: 0
        width: 1
        height: parent.height
        visible: interactionLayer.lane.showPlayhead && px >= -1 && px <= parent.width + 1
        Rectangle {
            x: 0
            y: 0
            width: 1
            height: parent.height
            color: interactionLayer.lane.theme.accent
        }
        Rectangle {
            x: -Math.floor(width / 2)
            y: 0
            width: Math.round(7 * interactionLayer.lane.theme.scale)
            height: Math.round(5 * interactionLayer.lane.theme.scale)
            radius: Math.min(interactionLayer.lane.theme.radiusXs, height / 2)
            color: interactionLayer.lane.theme.accent
        }
    }

    MouseArea {
        id: inputArea
        objectName: "chorusPitchDrawArea"
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
        hoverEnabled: true
        cursorShape: panning ? Qt.ClosedHandCursor
            : interactionLayer.lane.drawing ? Qt.CrossCursor
            : interactionLayer.lane.splitting ? Qt.SplitHCursor
            : interactionLayer.lane.draggingNote ? Qt.SizeVerCursor
            : (interactionLayer.lane.hoveredNote && interactionLayer.lane.tool === "note") ? Qt.OpenHandCursor
            : Qt.ArrowCursor
        preventStealing: true
        property real startTime: 0
        property real pressX: 0
        property real pressY: 0
        property var pressedNote: null
        property bool dragged: false
        property bool panning: false
        property bool rightPending: false
        property real panLastX: 0
        property real panStartY: 0
        property real panStartLow: 48

        function at(x) {
            return interactionLayer.lane.timeStart + Math.max(0, Math.min(1, x / Math.max(1, width))) * interactionLayer.lane.timeSpan
        }
        function dot(x, y, modifiers) {
            const ln = interactionLayer.lane
            return {
                time: ln.snapToGrid(at(x), modifiers),
                note: ln.highNote + .5 - Math.max(0, Math.min(1, y / Math.max(1, height))) * (ln.highNote - ln.lowNote + 1)
            }
        }
        function commitSelection(keys) {
            const ln = interactionLayer.lane
            ln.selectedKeys = keys
            ln.controller.selectPitchNotes(ln.selectedSpans())
            ln.schedulePlotPaint()
        }

        onEntered: { interactionLayer.lane.hoverX = mouseX; interactionLayer.lane.hoverY = mouseY }
        onExited: {
            interactionLayer.lane.hoverX = -1
            interactionLayer.lane.hoverY = -1
            interactionLayer.lane.hoveredNote = null
            interactionLayer.lane.schedulePlotPaint()
        }

        onWheel: wheel => wheel.accepted = interactionLayer.lane.trackWheel(wheel, wheel.x + interactionLayer.lane.timeInset, wheel.y)

        onPressed: mouse => {
            const ln = interactionLayer.lane
            pressX = mouse.x
            pressY = mouse.y
            startTime = ln.snapToGrid(at(mouse.x), mouse.modifiers)
            dragged = false
            pressedNote = null
            panning = false
            rightPending = false

            if (mouse.button === Qt.MiddleButton) {
                panning = true
                panLastX = mouse.x
                panStartY = mouse.y
                panStartLow = ln.lowNote
                ln.controller.setFollowHold(true)
                return
            }

            if (mouse.button === Qt.RightButton) {
                const hit = ln.noteAt(mouse.x, mouse.y)
                ln.contextNote = hit
                ln.contextTime = startTime
                rightPending = true
                panLastX = mouse.x
                panStartY = mouse.y
                panStartLow = ln.lowNote
                return
            }

            ln.controller.setFollowHold(true)
            if (ln.drawing) {
                ln.stroke = [dot(mouse.x, mouse.y, mouse.modifiers)]
                return
            }
            if (ln.splitting) {
                const hit = ln.noteAt(mouse.x, mouse.y)
                if (hit)
                    ln.controller.splitPitchNote(hit.takeStart, hit.takeEnd, startTime)
                return
            }
            const hit = ln.noteAt(mouse.x, mouse.y)
            if (hit && ln.view.take.role === "vocal") {
                pressedNote = hit
                const multi = !!(mouse.modifiers & (Qt.ShiftModifier | Qt.ControlModifier))
                let next = ln.selectedKeys.slice()
                const idx = next.indexOf(hit.id)
                if (multi) {
                    if (idx >= 0) {
                        next.splice(idx, 1)
                        pressedNote = null
                    } else {
                        next.push(hit.id)
                    }
                } else if (idx < 0) {
                    next = [hit.id]
                }
                commitSelection(next)
                if (pressedNote) {
                    ln.dragAnchorMidi = hit.targetMidi
                    ln.dragDeltaSemitones = 0
                    ln.dragMouseX = mouse.x
                    ln.dragMouseY = mouse.y
                }
            } else {
                ln.marqueeX1 = mouse.x
                ln.marqueeY1 = mouse.y
                ln.marqueeX2 = mouse.x
                ln.marqueeY2 = mouse.y
            }
        }

        onPositionChanged: mouse => {
            const ln = interactionLayer.lane
            ln.hoverX = mouse.x
            ln.hoverY = mouse.y
            if (!pressed) {
                ln.hoveredNote = ln.noteAt(mouse.x, mouse.y)
                return
            }
            if (rightPending) {
                if (!panning && Math.hypot(mouse.x - pressX, mouse.y - pressY) >= 4 * ln.theme.scale) {
                    panning = true
                    ln.controller.setFollowHold(true)
                }
                if (!panning)
                    return
            }
            if (panning) {
                const dxPx = mouse.x - panLastX
                panLastX = mouse.x
                if (Math.abs(dxPx) >= 1)
                    ln.dragTimeViewport(ln.timeStart, dxPx, ln.timeSpan)
                const deltaSemis = Math.round((mouse.y - panStartY) / Math.max(6, ln.rowHeight()))
                const span = ln.highNote - ln.lowNote
                const nextLow = Math.max(24, Math.min(96 - span, panStartLow + deltaSemis))
                if (nextLow !== ln.lowNote) {
                    ln.lowNote = nextLow
                    ln.highNote = nextLow + span
                    ln.manualPitchRange = true
                    ln.schedulePlotPaint()
                }
                return
            }
            if (ln.drawing) {
                ln.stroke = ln.stroke.concat([dot(mouse.x, mouse.y, mouse.modifiers)])
                return
            }
            if (ln.splitting)
                return
            if (pressedNote) {
                if (!dragged && Math.abs(mouse.y - pressY) >= 4)
                    dragged = true
                if (dragged) {
                    ln.draggingNote = true
                    ln.dragMouseX = mouse.x
                    ln.dragMouseY = mouse.y
                    const rawDelta = (pressY - mouse.y) / Math.max(1, ln.rowHeight())
                    const snap = ln.view.pitchSnap && ln.snapAllowed(mouse.modifiers)
                    ln.dragDeltaSemitones = snap
                        ? (Math.round(ln.dragAnchorMidi + rawDelta) - ln.dragAnchorMidi)
                        : rawDelta
                    const targetMidi = Math.round(ln.dragAnchorMidi + ln.dragDeltaSemitones)
                    if (targetMidi !== ln.lastAuditionMidi) {
                        ln.lastAuditionMidi = targetMidi
                        ln.controller.playPianoNote(targetMidi, true)
                    }
                }
            } else {
                if (!dragged && (Math.abs(mouse.x - pressX) >= 5 || Math.abs(mouse.y - pressY) >= 5))
                    dragged = true
                if (dragged) {
                    ln.marqueeActive = true
                    ln.marqueeX2 = mouse.x
                    ln.marqueeY2 = mouse.y
                    ln.schedulePlotPaint()
                }
            }
        }

        onReleased: mouse => {
            const ln = interactionLayer.lane
            ln.controller.setFollowHold(false)
            if (rightPending) {
                const wasPan = panning
                rightPending = false
                panning = false
                if (!wasPan) {
                    const hit = ln.contextNote
                    if (hit && ln.view.take.role === "vocal" && !ln.isSelected(hit))
                        commitSelection([hit.id])
                    noteContextMenu.popup(mouse.x, mouse.y)
                }
                return
            }
            if (panning) {
                panning = false
                return
            }
            if (mouse.button === Qt.RightButton)
                return
            const end = ln.snapToGrid(at(mouse.x), mouse.modifiers)
            if (ln.drawing) {
                const captured = ln.stroke.concat([dot(mouse.x, mouse.y, mouse.modifiers)])
                ln.stroke = []
                ln.controller.drawPitch(captured)
                return
            }
            if (ln.splitting)
                return
            if (pressedNote) {
                const wasDragging = ln.draggingNote
                const deltaCents = ln.dragDeltaSemitones * 100
                ln.draggingNote = false
                ln.dragDeltaSemitones = 0
                ln.lastAuditionMidi = -999
                pressedNote = null
                if (wasDragging && Math.abs(deltaCents) >= 0.5) {
                    ln.controller.shiftPitchNotes(ln.selectedSpans(), deltaCents)
                } else if (!wasDragging && !(mouse.modifiers & (Qt.ShiftModifier | Qt.ControlModifier))) {
                    ln.controller.seek(end)
                }
                return
            }
            if (ln.marqueeActive) {
                const xMin = Math.min(ln.marqueeX1, ln.marqueeX2)
                const xMax = Math.max(ln.marqueeX1, ln.marqueeX2)
                const yMin = Math.min(ln.marqueeY1, ln.marqueeY2)
                const yMax = Math.max(ln.marqueeY1, ln.marqueeY2)
                ln.marqueeActive = false
                const picked = []
                const notes = ln.curve.notes || []
                for (let i = 0; i < notes.length; i++) {
                    const b = ln.noteBox(notes[i])
                    if (b.x + b.w >= xMin && b.x <= xMax && b.y + b.h >= yMin && b.y <= yMax)
                        picked.push(notes[i].id)
                }
                if (picked.length > 0) {
                    if (mouse.modifiers & Qt.ShiftModifier)
                        commitSelection(Array.from(new Set(ln.selectedKeys.concat(picked))))
                    else if (mouse.modifiers & Qt.ControlModifier) {
                        const nextSet = new Set(ln.selectedKeys)
                        for (const id of picked) {
                            if (nextSet.has(id)) nextSet.delete(id)
                            else nextSet.add(id)
                        }
                        commitSelection(Array.from(nextSet))
                    } else
                        commitSelection(picked)
                } else if (!(mouse.modifiers & (Qt.ShiftModifier | Qt.ControlModifier)))
                    ln.controller.selectRange(startTime, end)
            } else {
                if (ln.selectedKeys.length > 0)
                    commitSelection([])
                ln.controller.seek(end)
            }
        }

        onDoubleClicked: mouse => {
            const ln = interactionLayer.lane
            if (mouse.button !== Qt.LeftButton || ln.tool !== "note" || ln.view.take.role !== "vocal")
                return
            const hit = ln.noteAt(mouse.x, mouse.y)
            if (hit)
                ln.controller.snapPitchNotesToSemitone([{takeStart: hit.takeStart, takeEnd: hit.takeEnd}])
        }

        onCanceled: {
            const ln = interactionLayer.lane
            ln.controller.setFollowHold(false)
            ln.stroke = []
            ln.draggingNote = false
            ln.dragDeltaSemitones = 0
            ln.lastAuditionMidi = -999
            ln.marqueeActive = false
            panning = false
            rightPending = false
            pressedNote = null
        }

        UiMenu {
            id: noteContextMenu
            theme: interactionLayer.lane.theme
            UiMenuItem {
                text: interactionLayer.lane.t("对齐到最近半音 (Q)")
                enabled: interactionLayer.lane.selectedKeys.length > 0 && interactionLayer.lane.view.take.role === "vocal"
                onTriggered: interactionLayer.lane.controller.snapPitchNotesToSemitone([])
            }
            UiMenuItem {
                text: interactionLayer.lane.t("对齐到背景 MIDI 音高")
                visible: !!interactionLayer.lane.view.score && !!interactionLayer.lane.view.take.scoreLane
                enabled: interactionLayer.lane.selectedKeys.length > 0 && interactionLayer.lane.view.take.role === "vocal"
                onTriggered: interactionLayer.lane.controller.snapPitchNotesToScore([])
            }
            UiMenuItem {
                action: interactionLayer.lane.editActions ? interactionLayer.lane.editActions.split : null
                text: action ? action.text : interactionLayer.lane.t("在此处拆分音符")
                enabled: action ? action.enabled : !!interactionLayer.lane.contextNote && interactionLayer.lane.view.take.role === "vocal"
                onTriggered: {
                    const ln = interactionLayer.lane
                    if (!action && ln.contextNote)
                        ln.controller.splitPitchNote(ln.contextNote.takeStart, ln.contextNote.takeEnd, ln.contextTime)
                }
            }
            UiMenuItem {
                action: interactionLayer.lane.editActions ? interactionLayer.lane.editActions.merge : null
                text: action ? action.text : interactionLayer.lane.t("合并所选音符 (M)")
                enabled: action ? action.enabled : interactionLayer.lane.view.canMergeNotes && interactionLayer.lane.view.take.role === "vocal"
                onTriggered: if (!action) interactionLayer.lane.controller.mergePitchNotes([])
            }
            UiMenuItem {
                text: interactionLayer.lane.t("循环试听选中音符")
                enabled: interactionLayer.lane.selectedKeys.length > 0
                onTriggered: interactionLayer.lane.controller.loopSelectedNotes()
            }
            UiMenuSeparator {}
            UiMenuItem {
                text: interactionLayer.lane.t("精确调整音高与时间…")
                enabled: !!interactionLayer.lane.contextNote && interactionLayer.lane.view.take.role === "vocal"
                onTriggered: interactionLayer.overlays.openPreciseEditor()
            }
            UiMenuItem {
                action: interactionLayer.lane.editActions ? interactionLayer.lane.editActions.deleteNotes : null
                text: action ? action.text : interactionLayer.lane.t("还原所选音符 (Del)")
                enabled: action ? action.enabled : interactionLayer.lane.selectedKeys.length > 0 && interactionLayer.lane.view.take.role === "vocal"
                onTriggered: if (!action) interactionLayer.lane.controller.resetPitchNotes([], false)
            }
            UiMenuItem {
                text: interactionLayer.lane.t("保留原音（锁定）")
                enabled: interactionLayer.lane.selectedKeys.length > 0 && interactionLayer.lane.view.take.role === "vocal"
                onTriggered: interactionLayer.lane.controller.resetPitchNotes([], true)
            }
            UiMenuSeparator { visible: interactionLayer.lane.manualPitchRange }
            UiMenuItem {
                visible: interactionLayer.lane.manualPitchRange
                text: interactionLayer.lane.t("自动适配纵轴音域")
                onTriggered: interactionLayer.lane.resetPitchRange()
            }
        }
    }
}
