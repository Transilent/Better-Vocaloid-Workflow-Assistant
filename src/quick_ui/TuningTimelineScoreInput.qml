import QtQuick
import QtQuick.Controls
import "core"

MouseArea {
    id: scoreMouse
    required property var timeline
    readonly property alias contextMenu: tuningNoteContextMenu

    objectName: "tuningScoreMouse"
    x: timeline.plotLeft
    y: timeline.plotTop
    width: timeline.plotWidth
    height: timeline.plotHeight
    acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
    preventStealing: true
    hoverEnabled: true
    enabled: timeline.hasSource && timeline.activeTrack.length > 0
    cursorShape: timeline.panGesture ? Qt.ClosedHandCursor
        : timeline.pitchTool ? (timeline.hoveredNote && timeline.hoveredNote.drawReason
                ? Qt.ForbiddenCursor : Qt.CrossCursor)
        : timeline.noteGesture && timeline.noteGesture.action
            ? timeline.noteGestureCursor(timeline.noteGesture.action)
        : timeline.styleTool ? Qt.CrossCursor
        : timeline.noteTool && timeline.resizeHit(timeline.hoveredBox, mouseX + x) ? Qt.SizeHorCursor
        : timeline.noteTool && timeline.hoveredNote && (!timeline.hoveredNote.timingReason || !timeline.hoveredNote.pitchReason)
            ? Qt.OpenHandCursor : timeline.hoveredNote ? Qt.PointingHandCursor : Qt.CrossCursor
    ToolTip.visible: !!timeline.hoveredNote && !pressed
    ToolTip.delay: 500
    ToolTip.text: timeline.hoveredNote ? timeline.noteDescription(timeline.hoveredNote) : ""
    property bool rightPanned: false

    onPressed: function(mouse) {
        const tl = scoreMouse.timeline
        tl.forceActiveFocus(Qt.MouseFocusReason)
        if (tl.view.busy === true) {
            mouse.accepted = false
            return
        }
        if (mouse.button === Qt.MiddleButton) {
            tl.gestureType = "pan"
            tl.panGesture = tl.beginPan(mouse.x, mouse.y)
            return
        }
        if (mouse.button === Qt.RightButton) {
            tl.pressX = mouse.x
            tl.pressY = mouse.y
            rightPanned = false
            const hitBox = tl.noteBoxAt(mouse.x + x, mouse.y + y)
            tl.contextNote = hitBox ? hitBox.note : null
            tl.contextTime = tl.snapAt(tl.timeForPlotX(mouse.x), mouse.modifiers, tl.activeTrack)
            tl.gestureType = "right_pan"
            if (!hitBox)
                tl.panGesture = tl.beginPan(mouse.x, mouse.y)
            return
        }
        tl.pressX = mouse.x
        tl.pressY = mouse.y
        tl.dragMouseX = mouse.x
        tl.dragMouseY = mouse.y
        tl.editCursor = tl.timeForPlotX(mouse.x)
        tl.selectOnly = !!(mouse.modifiers & Qt.ShiftModifier)
        if (!tl.selectOnly && tl.pitchTool) {
            tl.gestureType = "pitch"
            tl.controller.deferInteractiveWork()
            const note = tl.pitchNoteAt(mouse.x, mouse.y)
            if (note && !note.drawReason)
                tl.selectNote(note)
            tl.pitchGesture = {note: note, kind: tl.pitchTool, points: []}
            tl.pitchSample(mouse.x, mouse.y, mouse.modifiers, true)
            return
        }
        const box = tl.noteBoxAt(mouse.x + x, mouse.y + y)
        if (tl.noteTool && box) {
            if (mouse.modifiers & Qt.ShiftModifier) {
                tl.selectNoteWithModifiers(box.note, mouse.modifiers)
                return
            }
            if (mouse.modifiers & Qt.ControlModifier) {
                tl.gestureType = "toggle"
                tl.noteGesture = {note: box.note}
                return
            }
            tl.gestureType = "note"
            const edge = tl.resizeEdge(box, mouse.x + x)
            const action = edge ? edge
                : (box.note.timingReason && box.note.pitchReason ? "locked" : "move")
            tl.noteGesture = {note: box.note, action: action}
            tl.lastAuditionPitch = box.note.pitch
            if (!tl.selectedNoteSet.has(box.note.id)) tl.selectNote(box.note)
            return
        }
        if (tl.noteTool) {
            tl.gestureType = "marquee"
            return
        }
        tl.startRange(mouse.x, mouse.y, mouse.modifiers)
    }

    onPositionChanged: function(mouse) {
        if (!pressed)
            return
        const tl = scoreMouse.timeline
        if (tl.gestureType === "right_pan") {
            if (!rightPanned && Math.hypot(mouse.x - tl.pressX, mouse.y - tl.pressY) >= 4 * tl.scale) {
                rightPanned = true
                if (!tl.panGesture)
                    tl.panGesture = tl.beginPan(tl.pressX, tl.pressY)
            }
            if (rightPanned && tl.panGesture)
                tl.movePan(tl.panGesture, mouse.x, mouse.y)
            return
        }
        if (tl.panGesture) {
            tl.movePan(tl.panGesture, mouse.x, mouse.y)
        } else if (tl.gestureType === "marquee") {
            tl.marqueeEnd = {x: mouse.x, y: mouse.y}
        } else if (tl.pitchGesture) {
            tl.pitchSample(mouse.x, mouse.y, mouse.modifiers, false)
        } else if (tl.noteGesture && tl.noteGesture.action) {
            const gesture = tl.noteGesture
            tl.dragMouseX = mouse.x
            tl.dragMouseY = mouse.y
            if (gesture.action === "locked") {
                if (Math.hypot(mouse.x - tl.pressX, mouse.y - tl.pressY) >= 4 * tl.scale)
                    tl.noteGhost = {reason: gesture.note.timingReason || gesture.note.pitchReason}
                return
            }
            const request = tl.dragRequest(gesture, mouse.x, mouse.y, mouse.modifiers)
            if (gesture.note.timingReason && !request.horizontal && request.pitch === gesture.note.pitch
                    && Math.abs(mouse.x - tl.pressX) >= 6 * tl.scale) {
                tl.noteGhost = {reason: gesture.note.timingReason}
                return
            }
            const last = tl.ghostRequest
            if (last && last.pitch === request.pitch && last.seconds === request.seconds
                    && last.horizontal === request.horizontal && last.pushNeighbors === request.pushNeighbors)
                return
            tl.ghostRequest = request
            if (gesture.action === "move" && request.pitch !== tl.lastAuditionPitch) {
                tl.lastAuditionPitch = request.pitch
                tl.controller.playPianoNote(request.pitch, true)
            }
            tl.noteGhost = request.horizontal || request.pitch !== gesture.note.pitch
                ? tl.controller.previewNoteGeometry(gesture.note.id, gesture.action,
                    request.seconds, request.pitch, request.horizontal, request.pushNeighbors) : null
        } else if (isFinite(tl.pressTime))
            tl.dragTime = tl.snapAt(tl.timeForPlotX(mouse.x), mouse.modifiers, "")
    }

    onReleased: function(mouse) {
        const tl = scoreMouse.timeline
        const kind = tl.gestureType
        if (!kind)
            return
        if (kind === "right_pan") {
            const wasPan = rightPanned
            rightPanned = false
            if (wasPan && tl.panGesture)
                tl.movePan(tl.panGesture, mouse.x, mouse.y)
            tl.clearGesture()
            if (!wasPan) {
                if (tl.contextNote && !tl.selectedNoteSet.has(tl.contextNote.id))
                    tl.selectNote(tl.contextNote)
                tuningNoteContextMenu.popup(mouse.x, mouse.y)
            }
            return
        }
        if (kind === "pan") {
            tl.movePan(tl.panGesture, mouse.x, mouse.y)
            tl.clearGesture()
            return
        }
        if (kind === "marquee") {
            tl.finishMarquee(mouse.x, mouse.y, mouse.modifiers)
            return
        }
        if (kind === "toggle") {
            const note = tl.noteGesture.note
            const clicked = Math.hypot(mouse.x - tl.pressX, mouse.y - tl.pressY) < 4 * tl.scale
            tl.clearGesture()
            if (clicked) tl.selectNoteWithModifiers(note, Qt.ControlModifier)
            return
        }
        if (kind === "pitch") {
            const gesture = tl.pitchGesture
            if (gesture) {
                tl.pitchSample(mouse.x, mouse.y, mouse.modifiers, true)
                tl.clearGesture()
                tl.commitPitchBrush(gesture)
            } else {
                tl.clearGesture()
            }
            return
        }
        if (kind === "note") {
            const gesture = tl.noteGesture
            const request = gesture.action && gesture.action !== "locked"
                ? (tl.ghostRequest || tl.dragRequest(gesture, mouse.x, mouse.y, mouse.modifiers)) : null
            tl.clearGesture()
            if (request && (request.horizontal || request.pitch !== gesture.note.pitch)) {
                if (tl.controller.editNoteGeometry(gesture.note.id, gesture.action,
                        request.seconds, request.pitch, request.horizontal, request.pushNeighbors))
                    tl.revealPitch(request.pitch, gesture.note.trackId, gesture.note.id)
            } else tl.selectNote(gesture.note)
            return
        }
        const dx = Math.abs(mouse.x - tl.pressX)
        const dy = Math.abs(mouse.y - tl.pressY)
        const click = dx < 3 * tl.scale && dy < 3 * tl.scale
        const modifiers = tl.selectOnly ? mouse.modifiers | Qt.ShiftModifier : mouse.modifiers
        if (tl.finishRange(mouse.x, mouse.modifiers) || !click || tl.view.busy)
            return
        const box = tl.noteBoxAt(mouse.x + x, mouse.y + y)
        if (box) tl.selectNoteWithModifiers(box.note, modifiers)
        else tl.clearSelection()
    }

    onCanceled: { rightPanned = false; scoreMouse.timeline.clearGesture() }

    onDoubleClicked: function(mouse) {
        const tl = scoreMouse.timeline
        if (tl.pitchTool || mouse.button !== Qt.LeftButton || mouse.modifiers & (Qt.ShiftModifier | Qt.ControlModifier))
            return
        const box = tl.noteBoxAt(mouse.x + x, mouse.y + y)
        if (box) {
            tl.openLyric(box.note)
        } else if (tl.noteTool && tl.scoreEditable && !tl.view.busy) {
            const start = tl.snapAt(tl.timeForPlotX(mouse.x), mouse.modifiers, tl.activeTrack)
            const bpmVal = Number(tl.view.bpm || 120)
            const div = Number(tl.view.beatDivision || 8)
            const dur = tl.view.snapEnabled && bpmVal > 0 && div > 0
                ? Math.max(0.12, Math.min(1.0, (60 / bpmVal) * (4 / div)))
                : 0.25
            const pitch = tl.pitchAtPlotY(mouse.y)
            if (tl.controller.insertNoteAt(start, start + dur, pitch))
                tl.openLyric(tl.controller.currentSelectionNote())
        }
    }

    onWheel: wheel => wheel.accepted = pressed || !!scoreMouse.timeline.lyricNote
        || scoreMouse.timeline.viewportWheel(wheel, wheel.x, wheel.y)

    UiMenu {
        id: tuningNoteContextMenu
        objectName: "tuningNoteContextMenu"
        theme: scoreMouse.timeline.theme
        UiMenuItem {
            text: scoreMouse.timeline.vwaTr("修改歌词 (F2)")
            visible: !!(scoreMouse.timeline.contextNote && scoreMouse.timeline.scoreEditable)
            enabled: !!(scoreMouse.timeline.contextNote && !scoreMouse.timeline.contextNote.lyricReason)
            onTriggered: if (scoreMouse.timeline.contextNote) scoreMouse.timeline.openLyric(scoreMouse.timeline.contextNote)
        }
        UiMenuItem {
            text: scoreMouse.timeline.vwaTr("吸附原唱音高 (A)")
            visible: !!scoreMouse.timeline.contextNote && scoreMouse.timeline.scoreEditable
            onTriggered: scoreMouse.timeline.controller.phrases.action("snap")
        }
        UiMenuItem {
            objectName: "tuningContextSplit"
            action: scoreMouse.timeline.editActions ? scoreMouse.timeline.editActions.split : null
            text: action ? action.text : scoreMouse.timeline.vwaTr("在此处拆分音符 (S)")
            visible: !!(scoreMouse.timeline.contextNote && scoreMouse.timeline.scoreEditable)
            enabled: action ? action.enabled : !!(scoreMouse.timeline.contextNote && !scoreMouse.timeline.view.busy)
            onTriggered: if (!action && scoreMouse.timeline.contextNote)
                scoreMouse.timeline.controller.splitNoteAt(scoreMouse.timeline.contextNote.id, scoreMouse.timeline.contextTime)
        }
        UiMenuItem {
            action: scoreMouse.timeline.editActions ? scoreMouse.timeline.editActions.merge : null
            text: action ? action.text : scoreMouse.timeline.vwaTr("合并所选音符 (M)")
            visible: scoreMouse.timeline.selectedNotes.length > 0 && scoreMouse.timeline.scoreEditable
            enabled: action ? action.enabled : !scoreMouse.timeline.view.busy
            onTriggered: if (!action) scoreMouse.timeline.controller.mergeSelectedNotes()
        }
        UiMenuItem {
            text: scoreMouse.timeline.vwaTr("升高八度 (Ctrl+↑)")
            visible: scoreMouse.timeline.selectedNotes.length > 0 && scoreMouse.timeline.scoreEditable
            enabled: !scoreMouse.timeline.view.busy
            onTriggered: scoreMouse.timeline.controller.phrases.action("12")
        }
        UiMenuItem {
            text: scoreMouse.timeline.vwaTr("降低八度 (Ctrl+↓)")
            visible: scoreMouse.timeline.selectedNotes.length > 0 && scoreMouse.timeline.scoreEditable
            enabled: !scoreMouse.timeline.view.busy
            onTriggered: scoreMouse.timeline.controller.phrases.action("-12")
        }
        UiMenuItem {
            objectName: "tuningContextQuantizeQuick"
            readonly property int quickDivision: Number(scoreMouse.timeline.view.beatDivision || 0) > 0
                ? Number(scoreMouse.timeline.view.beatDivision) : 16
            text: scoreMouse.timeline.vwaTr("按 1/{0} 网格量化").replace("{0}", quickDivision)
            visible: scoreMouse.timeline.selectedNotes.length > 0 && scoreMouse.timeline.scoreEditable
            enabled: !scoreMouse.timeline.view.busy
            onTriggered: scoreMouse.timeline.controller.quantizeNotes(quickDivision, 1.0, "onset", false)
        }
        UiMenuItem {
            objectName: "tuningContextQuantizePanel"
            text: scoreMouse.timeline.vwaTr("打开音符量化面板… (Q)")
            visible: scoreMouse.timeline.scoreEditable
            enabled: !scoreMouse.timeline.view.busy
            onTriggered: if (scoreMouse.timeline.editActions && scoreMouse.timeline.editActions.openQuantize)
                scoreMouse.timeline.editActions.openQuantize()
        }
        UiMenuItem {
            text: scoreMouse.timeline.vwaTr("恢复原始音高曲线")
            visible: scoreMouse.timeline.selectedNotes.length > 0
            enabled: !scoreMouse.timeline.view.busy && Number(scoreMouse.timeline.controller.editStatus.pitchStrokeCount || 0) > 0
            onTriggered: scoreMouse.timeline.controller.restoreSelectedNotesCurve()
        }
        UiMenuSeparator {
            visible: scoreMouse.timeline.scoreEditable
        }
        UiMenuItem {
            objectName: "tuningContextCopyNotes"
            text: scoreMouse.timeline.vwaTr("复制音符 (Ctrl+C)")
            visible: scoreMouse.timeline.selectedNotes.length > 0 && scoreMouse.timeline.scoreEditable
            enabled: !scoreMouse.timeline.view.busy
            onTriggered: scoreMouse.timeline.controller.copyNotesAsCommonNote()
        }
        UiMenuItem {
            objectName: "tuningContextDuplicateNotes"
            text: scoreMouse.timeline.vwaTr("复制副本 (Ctrl+D)")
            visible: scoreMouse.timeline.selectedNotes.length > 0 && scoreMouse.timeline.scoreEditable
            enabled: !scoreMouse.timeline.view.busy
            onTriggered: scoreMouse.timeline.controller.duplicateSelectedNotes()
        }
        UiMenuItem {
            objectName: "tuningContextPasteNotes"
            text: scoreMouse.timeline.vwaTr("粘贴音符 (Ctrl+V)")
            visible: scoreMouse.timeline.scoreEditable
            enabled: !scoreMouse.timeline.view.busy
            onTriggered: isFinite(scoreMouse.timeline.contextTime) && scoreMouse.timeline.contextTime >= 0
                ? scoreMouse.timeline.controller.pasteNotesFromCommonNoteAt(scoreMouse.timeline.contextTime)
                : scoreMouse.timeline.controller.pasteNotesFromCommonNote()
        }
        UiMenuItem {
            objectName: "tuningContextToggleLock"
            text: scoreMouse.timeline.vwaTr("锁定/解锁音符")
            visible: scoreMouse.timeline.selectedNotes.length > 0 && scoreMouse.timeline.scoreEditable
                && (scoreMouse.timeline.view.format === "svp" || scoreMouse.timeline.view.format === "ustx" || scoreMouse.timeline.view.format === "acep")
            enabled: !scoreMouse.timeline.view.busy
            onTriggered: scoreMouse.timeline.controller.toggleLockSelectedNotes()
        }
        UiMenuSeparator {
            visible: scoreMouse.timeline.selectedNotes.length > 0 && scoreMouse.timeline.scoreEditable
        }
        UiMenuItem {
            action: scoreMouse.timeline.editActions ? scoreMouse.timeline.editActions.deleteNotes : null
            text: action ? action.text : scoreMouse.timeline.vwaTr("删除所选音符 (Del)")
            visible: scoreMouse.timeline.selectedNotes.length > 0 && scoreMouse.timeline.scoreEditable
            enabled: action ? action.enabled : !scoreMouse.timeline.view.busy
            onTriggered: if (!action) scoreMouse.timeline.controller.deleteSelectedNotes()
        }
        UiMenuItem {
            text: scoreMouse.timeline.vwaTr("在此处新建音符")
            visible: !scoreMouse.timeline.contextNote && scoreMouse.timeline.scoreEditable
            enabled: !scoreMouse.timeline.view.busy
            onTriggered: {
                const tl = scoreMouse.timeline
                const start = isFinite(tl.contextTime) ? tl.contextTime : tl.visibleStart
                const pitch = tl.pitchAtPlotY(tl.pressY)
                tl.controller.insertNoteAt(start, start + 0.25, pitch)
            }
        }
        UiMenuItem {
            text: scoreMouse.timeline.vwaTr("全选本轨音符 (Ctrl+A)")
            visible: !scoreMouse.timeline.contextNote
            enabled: scoreMouse.timeline.hasSource
            onTriggered: scoreMouse.timeline.controller.selectAllNotes()
        }
        UiMenuItem {
            text: scoreMouse.timeline.vwaTr("适配全曲视野 (Ctrl+0)")
            visible: !scoreMouse.timeline.contextNote
            enabled: scoreMouse.timeline.hasSource
            onTriggered: scoreMouse.timeline.controller.setViewport(scoreMouse.timeline.origin, scoreMouse.timeline.fullSpan)
        }
    }
}
