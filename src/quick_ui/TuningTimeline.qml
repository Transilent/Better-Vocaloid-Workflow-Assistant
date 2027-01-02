import QtQuick
import VwaTheme
import QtQuick.Controls
import Vwa.Tuning 1.0
import "core"

CoreTimelineCanvas {
    id: timeline
    timelineTheme: theme
    showPlayhead: false
    enableAudioTransport: false
    renderRuler: false
    renderPianoGrid: false
    interactionEnabled: false
    timeStart: visibleStart
    timeSpan: visibleSpan
    timeOrigin: origin
    timeLimit: fullEnd
    timeInset: plotLeft
    timeRight: plotRight
    barMarks: beatMarks
    onTimeViewportRequested: (first, span) => controller.setViewport(first, span)
    onPitchScrollRequested: delta => movePitch(delta > 0 ? -2 : 2)
    function vwaTr(message) {
        return typeof quickTranslation !== "undefined" && quickTranslation ? quickTranslation.text(message) : message
    }
    objectName: "tuningTimelineCanvas"
    required property QtObject theme
    required property QtObject controller
    required property var view
    required property var tracks
    required property var notes
    required property var regions
    property var phrase: null
    property real editCursor: -1
    function framePitch(low, high) {
        verticalZoom = Math.max(10, Math.min(36, plotHeight / (high - low + 9))) / ((compact ? 17 : 20) * scale)
        topRow = clamp(127 - (low + high) / 2 - (rowsInView - 1) / 2, 0, 128 - rowsInView)
        centerOnSource = false
        checkTargetPitch = false
    }
    property var editActions: null
    property var reviewMarkers: ({notes: ({}), gaps: []})
    property string reviewActiveId: ""
    property real reviewTimelineEnd: 0
    property bool compact: false
    property bool pageActive: true
    readonly property bool drawingActive: pageActive && visible
    property bool scoreDirty: true
    property bool curveDirty: true
    property bool inkDirty: true
    property int liveInkRevision: 0
    signal noteFocused()
    signal regionFocused()

    readonly property real scale: theme.scale || 1
    readonly property bool dark: theme.dark
    readonly property string sourceKey: String(view.source || "") + "|" + String(view.sha256 || "")
    readonly property bool hasSource: !!view.source
    readonly property bool multi: view.mode === "multi"
    readonly property bool scoreEditable: hasSource && !view.busy && view.scoreEditReason === ""
    readonly property bool noteTool: scoreEditable && !!view.noteTool
    readonly property bool styleTool: !view.busy && !!view.styleTool
    readonly property string pitchTool: !view.busy ? String(view.pitchTool || "") : ""
    readonly property var pitchPlot: drawingActive ? controller.studioPitch : ({})
    readonly property var referencePitch: drawingActive ? controller.studioReferencePitch : []
    readonly property color handColor: drawnCurveColor
    readonly property var manualCurves: controller.pitchCurves || []
    readonly property var beatMarks: controller.beatMarks || []
    property real inspectionTime: Number.NaN
    property bool inspectPointer: false
    readonly property real pointerSeconds: inspectPointer && scoreMouse.containsMouse
        ? timeForPlotX(scoreMouse.mouseX) : Number.NaN
    readonly property real cursorTime: isFinite(inspectionTime) ? inspectionTime : isFinite(pointerSeconds) ? pointerSeconds : editCursor
    readonly property string activeTrack: String(view.activeTrack || "")
    readonly property string selectedTrackKey: (view.selectedTracks || []).map(id => String(id)).join("\u001f")
    readonly property var targetTracks: resolveTracks()
    readonly property string targetKey: Object.keys(targetTracks).join("\u001f")
    readonly property var laneTracks: displayLanes()
    readonly property int hiddenLaneCount: Math.max(0, tracks.length - laneTracks.length)

    readonly property real origin: numberOr(view.timelineStart, 0)
    readonly property real fullSpan: Math.max(0.001, numberOr(view.duration, 1), reviewTimelineEnd - origin)
    readonly property real fullEnd: origin + fullSpan
    readonly property real visibleSpan: clamp(numberOr(controller && controller.viewportSpan !== undefined ? controller.viewportSpan : view.viewportSpan, fullSpan),
        Math.min(fullSpan, 0.5), fullSpan)
    readonly property real visibleStart: clamp(numberOr(controller && controller.viewportStart !== undefined ? controller.viewportStart : view.viewportStart, origin),
        origin, fullEnd - visibleSpan)
    readonly property real visibleEnd: visibleStart + visibleSpan
    readonly property real pixelsPerSecond: plotWidth / visibleSpan
    property var curveBuffer: ({start: 0, span: 0, viewportSpan: 0})
    property real curveTopRow: 0
    property int curveExtraRows: 0
    readonly property var selection: controller.selection
    readonly property real selectionStart: numberOr(selection.start, Number.NaN)
    readonly property real selectionEnd: numberOr(selection.end, Number.NaN)

    property real verticalZoom: 1.0
    readonly property int pitchRowHeight: Math.max(10, Math.round((compact ? 17 : 20) * scale * verticalZoom))
    readonly property real rulerHeight: Math.round(25 * scale)
    readonly property real laneRowHeight: Math.round((compact ? 37 : 43) * scale)
    readonly property real laneAreaHeight: multi ? laneTracks.length * laneRowHeight : 0
    readonly property real focusHeaderHeight: multi && hasSource ? Math.round(22 * scale) : 0
    readonly property real regionRowHeight: multi ? laneRowHeight : Math.round(19 * scale)
    readonly property real regionBandHeight: multi
        ? Math.round(14 * scale) : Math.max(0, regionRowHeight - 2)
    readonly property real plotLeft: Math.round((multi ? 108 : compact ? 48 : 60) * scale)
    readonly property real plotRight: Math.max(plotLeft + 1, width - Math.round(13 * scale))
    readonly property real plotTop: rulerHeight + regionRowCount * regionRowHeight + focusHeaderHeight
    readonly property real plotBottom: Math.max(plotTop + 1, height)
    readonly property real plotWidth: plotRight - plotLeft
    readonly property real plotHeight: plotBottom - plotTop
    readonly property real rowsInView: Math.min(128, plotHeight / pitchRowHeight)
    readonly property real pitchOffset: clamp(topRow, 0, 128 - rowsInView)
    readonly property int sceneRevision: controller.timeline.revision
    readonly property var viewportState: ({
        activeTrack: activeTrack, visibleStart: visibleStart, visibleSpan: visibleSpan,
        plotLeft: plotLeft, plotRight: plotRight, plotTop: plotTop, plotBottom: plotBottom,
        pitchRowHeight: pitchRowHeight, pitchOffset: pitchOffset, scale: scale,
        rulerHeight: rulerHeight, regionRowHeight: regionRowHeight, regionRowCount: regionRowCount,
        regionBandHeight: regionBandHeight, multi: multi,
        laneTrackIds: laneTracks.map(entry => String(entry.track.id)),
        accent: theme.accent, font: theme.uiFont, beatMarks: beatMarks
    })
    readonly property var visibleNotes: drawingActive
        ? controller.timeline.visibleNotes([activeTrack], viewportState, sceneRevision) : []
    readonly property var visibleLaneNotes: drawingActive
        ? laneTracks.map(entry => controller.timeline.visibleNotes([String(entry.track.id)], viewportState, sceneRevision)) : []
    readonly property var laneNotes: multi ? [].concat(...visibleLaneNotes).sort(compareNotes) : []
    readonly property bool hasPitchNotes: drawingActive && controller.timeline.hasPitchNotes(viewportState, sceneRevision)
    readonly property var styleSpans: drawingActive ? collectRegions() : ({})
    readonly property var styledTracks: multi ? laneTracks.map(entry => String(entry.track.id))
        : activeTrack.length > 0 ? [activeTrack] : []
    readonly property int regionRowCount: hasSource ? (multi ? laneTracks.length : 1) : 0
    readonly property var styleBlocks: drawingActive ? collectStyleBlocks() : []
    readonly property int visibleNoteCount: visibleNotes.length
    readonly property var focusedNote: visibleNotes.find(entry =>
        entry.trackId === focusedTrackId && entry.id === focusedNoteId)
    readonly property var selectedNotes: selection.noteIds
    readonly property var selectedNoteSet: new Set(selectedNotes)
    readonly property var hoveredBox: scoreMouse.containsMouse && !panGesture && !noteGesture && !pitchGesture
        ? noteBoxAt(scoreMouse.mouseX + plotLeft, scoreMouse.mouseY + plotTop) : null
    readonly property var hoveredNote: hoveredBox ? hoveredBox.note : null
    property int pressedKeyPitch: -1
    property int hoveredKeyPitch: -1
    property int lastAuditionPitch: -1
    property var contextNote: null
    property real contextTime: Number.NaN
    property real dragMouseX: 0
    property real dragMouseY: 0
    readonly property int activePitch: pressedKeyPitch >= 0 ? pressedKeyPitch
        : (noteGesture && ghostRequest ? ghostRequest.pitch : hoveredKeyPitch)
    readonly property string instructions: vwaTr("左右键切换音符，Delete 删除，Ctrl+A 全选，右键拖空白平移，Alt+滚轮纵缩，Ctrl+滚轮横缩。")

    property real topRow: 63
    property bool centerOnSource: true
    property bool checkTargetPitch: true
    property string focusedTrackId: ""
    property string focusedNoteId: ""
    property real pressX: -1
    property real pressY: -1
    property real pressTime: Number.NaN
    property real dragTime: Number.NaN
    property bool selectOnly: false
    property string gestureType: ""
    property var marqueeEnd: null
    property var panGesture: null
    property var hoveredLaneNote: null
    property var noteGesture: null
    property var noteGhost: null
    property var ghostRequest: null
    property var lyricNote: null
    property var pitchGesture: null

    activeFocusOnTab: hasSource
    Accessible.role: Accessible.Pane
    Accessible.name: multi ? timeline.vwaTr("多轨泳道与焦点钢琴卷帘") : timeline.vwaTr("单轨钢琴卷帘")
    Accessible.description: (multi ? timeline.vwaTr("上方泳道只切换焦点，勾选批量目标不会随焦点变化。") : "")
        + (focusedNote ? noteDescription(focusedNote) + "。" : "")
        + (scoreEditable ? vwaTr("双击音符或按 F2 改词。") + " " : "")
        + (noteTool ? vwaTr("拖音符改变位置或音高，拖右端改变时长。") + " " : "") + instructions

    function numberOr(value, fallback) {
        if (value === undefined || value === null || value === "")
            return fallback
        const parsed = Number(value)
        return isFinite(parsed) ? parsed : fallback
    }

    function clamp(value, low, high) {
        return Math.max(low, Math.min(Math.max(low, high), value))
    }

    function trackColor(index) {
        const colors = theme && theme.trackPalette ? theme.trackPalette : VwaTheme.trackPalette
        return index <= 0 ? theme.accent : colors[index % colors.length]
    }

    function resolveTracks() {
        const ids = multi ? (view.selectedTracks || []).map(id => String(id)) : [activeTrack]
        const result = Object.create(null)
        let order = 0
        for (let i = 0; i < tracks.length; ++i) {
            const track = tracks[i]
            if (ids.indexOf(String(track.id)) >= 0)
                result[String(track.id)] = { track: track, index: i, order: order++ }
        }
        return result
    }

    function displayLanes() {
        const all = tracks.map((track, index) => ({track: track, index: index, order: index}))
        if (all.length <= 3)
            return all
        const activeIndex = all.findIndex(entry => String(entry.track.id) === activeTrack)
        const start = activeIndex < 0 ? 0 : clamp(activeIndex - 1, 0, all.length - 3)
        return all.slice(start, start + 3)
    }

    function compareNotes(a, b) {
        return a.start - b.start || a.lane.order - b.lane.order
            || a.pitch - b.pitch || a.end - b.end || a.id.localeCompare(b.id)
    }




    function findTrack(trackId) {
        return tracks.find(entry => String(entry.id) === String(trackId)) || {id: trackId, name: ''}
    }

    function trackOrder(trackId) {
        const index = tracks.findIndex(entry => String(entry.id) === String(trackId))
        return Math.max(0, index)
    }

    function collectRegions() {
        const result = Object.create(null)
        const ids = new Set(laneTracks.map(entry => String(entry.track.id)))
        ids.add(activeTrack)
        for (const region of regions) {
            const id = String(region.trackId)
            if (ids.has(id)) {
                if (!result[id])
                    result[id] = []
                result[id].push(region)
            }
        }
        for (const id of Object.keys(result))
            result[id].sort((a, b) => Number(a.start) - Number(b.start))
        return result
    }

    function collectStyleBlocks() {
        const blocks = []
        for (let row = 0; row < styledTracks.length; ++row) {
            const track = styledTracks[row]
            for (const region of styleSpans[track] || [])
                blocks.push({region: region, row: row})
        }
        return blocks
    }




    function pitchName(pitch) {
        const names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        return names[pitch % 12] + String(Math.floor(pitch / 12) - 1)
    }

    function yForPitch(pitch) {
        return plotTop + (127 - pitch - pitchOffset) * pitchRowHeight
    }

    function xForTime(value) {
        return plotLeft + (value - visibleStart) * pixelsPerSecond
    }

    function timeForPlotX(value) {
        return visibleStart + clamp(value, 0, plotWidth) / plotWidth * visibleSpan
    }

    function laneY(row) {
        return rulerHeight + row * laneRowHeight
    }

    function laneAt(y) {
        if (!multi || y < rulerHeight || y >= rulerHeight + laneAreaHeight)
            return null
        const index = Math.floor((y - rulerHeight) / laneRowHeight)
        return laneTracks[index] || null
    }


    function laneDescription(lane) {
        if (!lane)
            return ""
        const values = laneNotes.filter(note => note.trackId === String(lane.track.id))
        const lyric = values.map(note => note.lyric).join("")
        return String(lane.track.name || lane.track.id) + " · "
            + (lyric || vwaTr("当前时间没有歌词")) + " · " + vwaTr("点击切换焦点");
    }

    function noteDescription(note) {
        const reason = pitchTool ? note.drawReason : noteTool ? note.timingReason || note.pitchReason : note.lyricReason
        return (note.lyric || vwaTr("空歌词")) + " · " + pitchName(note.pitch)
            + " · " + String(note.lane.track.name || note.trackId) + "\n"
            + formatTime(note.start, 3) + "–" + formatTime(note.end, 3)
            + (note.readOnlyReason || (scoreEditable && reason)
                ? "\n" + vwaTr(note.readOnlyReason || reason) : "")
    }

    function formatTime(value, decimals) {
        const factor = Math.pow(10, decimals)
        const units = Math.round(Math.abs(value) * factor)
        const seconds = Math.floor(units / factor)
        const fraction = decimals > 0
            ? "." + String(units % factor).padStart(decimals, "0") : ""
        return (value < 0 ? "−" : "") + String(Math.floor(seconds / 60)).padStart(2, "0")
            + ":" + String(seconds % 60).padStart(2, "0") + fraction
    }





    function noteBoxAt(x, y) {
        // Observe the revision when called from a hover binding.
        const revision = sceneRevision
        const hit = controller.timeline.hitTest(x, y, viewportState, noteGhost && !noteGhost.reason ? noteGhost.notes || [] : [])
        return hit.noteId ? hit : null
    }

    function resizeEdge(box, x) {
        return box ? box.edge : ""
    }

    function snapAt(seconds, modifiers, trackId, ignore) {
        return controller.timeline.snapTime(seconds, snapAllowed(modifiers), trackId || "", ignore || {}, viewportState)
    }

    function pitchNoteAt(x, y) {
        const note = controller.timeline.pitchNoteAt(x + plotLeft, y + plotTop, viewportState, view.pitchMaxCents || 1200)
        return note.id ? note : null
    }

    function laneNoteAt(x, y, trackId) {
        const note = controller.timeline.laneNoteAt(x, String(trackId), viewportState)
        return note.id ? note : null
    }

    function resizeHit(box, x) {
        return resizeEdge(box, x).length > 0
    }

    function dragRequest(gesture, x, y, modifiers) {
        const note = gesture.note
        const dx = x - pressX
        const horizontal = !note.timingReason && Math.abs(dx) >= 2 * scale
        const edge = gesture.action === "resize" ? note.end : note.start
        const seconds = horizontal ? snapAt(edge + dx * visibleSpan / plotWidth, modifiers, note.trackId, note) : edge
        const pitch = gesture.action === "move" && !note.pitchReason
            ? clamp(note.pitch - Math.round((y - pressY) / pitchRowHeight), 0, 127) : note.pitch
        return {seconds: seconds, pitch: pitch, horizontal: horizontal,
            pushNeighbors: false}
    }

    function pitchAtPlotY(y) {
        return clamp(Math.floor(127 - (pitchOffset + y / Math.max(1, pitchRowHeight))), 0, 127)
    }

    function pitchFloatAtPlotY(y) {
        return clamp(127.5 - (pitchOffset + y / Math.max(1, pitchRowHeight)), 0, 127)
    }

    function resetPitchZoom() {
        zoomPitch(1 / verticalZoom)
        verticalZoom = 1.0
    }

    function zoomPitch(factor, anchorY) {
        const prev = pitchRowHeight
        const nextZoom = clamp(verticalZoom * factor, 0.6, 2.6)
        const nextHeight = Math.max(10, Math.round((compact ? 17 : 20) * scale * nextZoom))
        if (nextHeight === prev)
            return false
        const relY = clamp((anchorY !== undefined ? anchorY : plotTop + plotHeight * 0.5) - plotTop, 0, plotHeight)
        const anchorRow = pitchOffset + relY / Math.max(1, prev)
        controller.deferInteractiveWork()
        verticalZoom = nextZoom
        topRow = clamp(anchorRow - relY / Math.max(1, nextHeight), 0, 128 - Math.min(128, plotHeight / nextHeight))
        return true
    }

    onPitchZoomRequested: (delta, anchorY) => zoomPitch(delta > 0 ? 1.15 : 1 / 1.15, anchorY)


    function pitchSample(x, y, modifiers, force) {
        const gesture = pitchGesture
        if (!gesture)
            return
        const seconds = clamp(timeForPlotX(x), origin, fullEnd)
        const rawMidi = pitchFloatAtPlotY(y)
        const snap = view.snapEnabled && !(modifiers & Qt.AltModifier) ? 0.1 : 0.01
        const midiVal = Math.round(rawMidi / snap) * snap
        const sample = [seconds, midiVal]
        const points = gesture.points
        const last = points.length ? points[points.length - 1] : null
        if (!force && last && Math.abs(xForTime(last[0]) - xForTime(seconds)) < 2 * scale
                && Math.abs(last[1] - sample[1]) < 0.04)
            return
        controller.deferInteractiveWork()
        if (points.length >= 2048)
            points[points.length - 1] = sample
        else
            points.push(sample)
        scheduleInkPaint()
    }

    function movePitch(rows) {
        const next = clamp(pitchOffset + rows, 0, 128 - rowsInView)
        if (next === pitchOffset)
            return false
        controller.deferInteractiveWork()
        topRow = next
        return true
    }

    function revealPitch(pitch, trackId, noteId) {
        const midi = numberOr(pitch, Number.NaN)
        if (!isFinite(midi) || midi < 0 || midi > 127)
            return
        const row = 127 - midi
        if (row < pitchOffset || row + 1 > pitchOffset + rowsInView)
            topRow = clamp(Math.round(row - (rowsInView - 1) / 2), 0, 128 - rowsInView)
        if (noteId !== undefined) {
            focusedTrackId = String(trackId)
            focusedNoteId = String(noteId)
        }
        centerOnSource = false
        checkTargetPitch = false
    }

    Timer {
        id: pitchSuggestion
        interval: 0
        onTriggered: timeline.suggestPitch()
    }

    function suggestPitch() {
        if (!drawingActive || !visibleNotes.length || (!centerOnSource && !checkTargetPitch))
            return
        if (centerOnSource || !hasPitchNotes) {
            const first = visibleNotes.find(note => note.trackId === activeTrack) || visibleNotes[0]
            topRow = clamp(Math.round(127 - first.pitch - (rowsInView - 1) / 2), 0, 128 - rowsInView)
        }
        centerOnSource = false
        checkTargetPitch = false
    }

    function moveNoteCursor(direction) {
        const anchor = selectedNotes.length ? selectedNotes[selectedNotes.length - 1] : focusedNoteId
        const next = controller.adjacentNote(anchor, direction > 0 ? visibleStart : visibleEnd, direction)
        if (!next.id)
            return false
        locateNote(next)
        return true
    }

    function pitchKey(direction, event) {
        if (gestureType)
            return true
        const modifiers = event.modifiers
        const validMod = modifiers === Qt.NoModifier || modifiers === Qt.ControlModifier || modifiers === Qt.ShiftModifier
        if (noteTool && selectedNotes.length > 0 && validMod) {
            const step = direction * ((modifiers & (Qt.ControlModifier | Qt.ShiftModifier)) ? 12 : 1)
            if (controller.transposeSelectedNotes(step)) {
                const updated = controller.currentSelectionNote()
                if (updated && updated.id)
                    revealPitch(updated.pitch, updated.trackId, updated.id)
            }
            return true
        }
        return movePitch(-direction)
    }

    function selectNote(note) {
        if (!note || view.busy === true)
            return
        revealPitch(note.pitch, note.trackId, note.id)
        controller.selectNote(note.id)
        if (!styleTool && !pitchTool)
            noteFocused()
    }

    function locateNote(note, preserveSelection) {
        if (note.start < visibleStart || note.start >= visibleEnd)
            controller.setViewport(note.start - visibleSpan * 0.15, visibleSpan)
        if (preserveSelection)
            revealPitch(note.pitch, note.trackId, note.id)
        else
            selectNote(note)
    }

    function selectNoteWithModifiers(note, modifiers) {
        if (noteTool && (modifiers & Qt.ControlModifier)) {
            const ids = selectedNotes.filter(identity => identity !== note.id)
            if (!selectedNoteSet.has(note.id)) ids.push(note.id)
            controller.selectNotes(ids)
            const current = controller.currentSelectionNote()
            if (current.id) revealPitch(current.pitch, current.trackId, current.id)
            else focusedNoteId = focusedTrackId = ""
            noteFocused()
        } else if (noteTool && (modifiers & Qt.ShiftModifier)) {
            controller.extendNoteSelection(note.id)
            revealPitch(note.pitch, note.trackId, note.id)
            noteFocused()
        } else {
            selectNote(note)
        }
    }

    function clearSelection(keepRange) {
        focusedNoteId = ""
        focusedTrackId = ""
        if (keepRange)
            controller.selectSpan(selection.start, selection.end)
        else
            controller.clearSelection()
    }

    function openLyric(note) {
        if (!scoreEditable || !note || note.trackId !== activeTrack || note.lyricReason)
            return false
        clearGesture()
        locateNote(note)
        lyricNote = note
        lyricInput.text = note.lyric
        lyricInput.forceActiveFocus(Qt.OtherFocusReason)
        lyricInput.selectAll()
        return true
    }

    function closeLyric() {
        if (lyricNote)
            lyricNote = null
    }

    function finishLyric(direction) {
        if (!lyricNote || lyricInput.inputMethodComposing)
            return
        const noteId = lyricNote.id
        if (!controller.editNoteLyric(noteId, lyricInput.text))
            return
        const next = direction ? controller.nextEditableLyric(noteId, direction) : null
        if (!next || !next.id || !openLyric(next)) {
            closeLyric()
            timeline.forceActiveFocus(Qt.OtherFocusReason)
        }
    }

    function zoomAt(factor, anchorTime) {
        zoomTime(factor, anchorTime)
    }

    function panBy(seconds) {
        requestViewport(visibleStart + seconds, visibleSpan)
    }

    function beginPan(x, y) {
        return { x: x, y: y, left: visibleStart, top: pitchOffset, span: visibleSpan }
    }

    function movePan(pan, x, y) {
        dragTimeViewport(pan.left, x - pan.x, pan.span)
        const row = clamp(pan.top - (y - pan.y) / pitchRowHeight, 0, 128 - rowsInView)
        if (row !== topRow) {
            controller.deferInteractiveWork()
            topRow = row
        }
    }

    function viewportWheel(wheel, plotX, plotY) {
        const dy = wheel.pixelDelta.y || wheel.angleDelta.y
        const dx = wheel.pixelDelta.x || wheel.angleDelta.x
        if (!dx && !dy) return false
        if (dy && (wheel.modifiers & Qt.AltModifier))
            zoomPitch(dy > 0 ? 1.15 : 1 / 1.15, plotY === undefined ? undefined : plotY + plotTop)
        else if (wheel.modifiers & Qt.ControlModifier)
            zoomAt(Math.pow(.82, dy / (wheel.pixelDelta.y ? 48 : 120)), timeForPlotX(plotX))
        else if (dy && (wheel.modifiers & Qt.ShiftModifier))
            movePitch(dy > 0 ? -2 : 2)
        else
            panBy(-(Math.abs(dx) > Math.abs(dy) ? dx : dy) * visibleSpan /
                  (wheel.pixelDelta.x || wheel.pixelDelta.y ? plotWidth : 1000))
        return true
    }

    function startRange(x, y, modifiers) {
        pressX = x
        pressY = y
        selectOnly = !!(modifiers & Qt.ShiftModifier)
        gestureType = styleTool && !selectOnly ? "style" : "range"
        pressTime = snapAt(timeForPlotX(x), modifiers, "")
        dragTime = pressTime
    }

    function finishRange(x, modifiers) {
        const kind = gestureType
        const moved = Math.abs(x - pressX) >= 3 * scale
        const end = snapAt(timeForPlotX(x), modifiers, "")
        const first = Math.min(pressTime, end)
        const last = Math.max(pressTime, end)
        clearGesture()
        if (view.busy || !moved)
            return false
        if (last > first && kind === "style")
            controller.finishTimelineSelection(first, last)
        else if (last > first)
            controller.selectSpan(first, last)
        return true
    }

    function finishMarquee(x, y, modifiers) {
        const left = Math.min(x, pressX) + plotLeft
        const right = Math.max(x, pressX) + plotLeft
        const top = Math.min(y, pressY) + plotTop
        const bottom = Math.max(y, pressY) + plotTop
        const moved = right - left >= 3 * scale || bottom - top >= 3 * scale
        const additive = !!(modifiers & Qt.ShiftModifier)
        const toggle = !!(modifiers & Qt.ControlModifier)
        clearGesture()
        if (!moved) {
            if (!additive && !toggle)
                clearSelection()
            return
        }
        const hitIds = controller.timeline.marqueeNoteIds(left, top, right, bottom, viewportState)
        let nextIds = hitIds
        if (additive) {
            nextIds = Array.from(new Set(selectedNotes.concat(hitIds)))
        } else if (toggle) {
            const nextSet = new Set(selectedNotes)
            for (const id of hitIds) {
                if (nextSet.has(id)) nextSet.delete(id)
                else nextSet.add(id)
            }
            nextIds = Array.from(nextSet)
        }
        controller.selectNotes(nextIds)
        if (hitIds.length) {
            const note = visibleNotes.find(entry => entry.id === hitIds[hitIds.length - 1])
            revealPitch(note.pitch, note.trackId, note.id)
            noteFocused()
        }
    }

    function clearGesture() {
        if (controller && typeof controller.clearNoteGhost === "function") controller.clearNoteGhost()
        noteGesture = null
        noteGhost = null
        ghostRequest = null
        lastAuditionPitch = -1
        if (pitchGesture) {
            pitchGesture = null
            scheduleInkPaint()
        }
        pressX = -1
        pressY = -1
        pressTime = Number.NaN
        dragTime = Number.NaN
        selectOnly = false
        gestureType = ""
        marqueeEnd = null
        panGesture = null
    }

    property bool _scorePaintQueued: false
    function scheduleScorePaint() {
        scoreDirty = true
        if (!drawingActive || _scorePaintQueued)
            return
        _scorePaintQueued = true
        Qt.callLater(() => {
            _scorePaintQueued = false
            if (drawingActive && scoreDirty) {
                scoreDirty = false
                controller.timeline.projectScene(score, viewportState, sceneInteraction)
            }
        })
    }

    function scheduleInkPaint() {
        inkDirty = !drawingActive
        if (drawingActive)
            liveInkRevision += 1
    }

    function schedulePitchSuggestion() {
        if (drawingActive)
            pitchSuggestion.restart()
    }

    function scheduleCurveBuffer(settle) {
        curveDirty = true
        if (!drawingActive)
            return
        Qt.callLater(updateCurveBuffer)
        if (settle)
            curveZoomSettle.restart()
    }

    onDrawingActiveChanged: {
        if (drawingActive) {
            if (curveDirty) {
                updateCurveBuffer(true)
                updateCurveRows()
            }
            if (inkDirty)
                scheduleInkPaint()
            schedulePitchSuggestion()
            if (scoreDirty)
                scheduleScorePaint()
        } else {
            pitchSuggestion.stop()
            curveZoomSettle.stop()
            curveDirty = true
        }
    }

    function updateCurveBuffer(exact) {
        if (!drawingActive)
            return
        curveDirty = false
        const ratio = visibleSpan / curveBuffer.viewportSpan
        const reusableScale = exact ? ratio === 1 : ratio >= .77 && ratio <= 1.30
        if (reusableScale && visibleStart >= curveBuffer.start - .000001
                && visibleEnd <= curveBuffer.start + curveBuffer.span + .000001)
            return
        const pad = .30 * visibleSpan
        curveBuffer = {start: visibleStart - pad, span: visibleSpan + 2 * pad, viewportSpan: visibleSpan}
    }

    Timer {
        id: curveZoomSettle
        interval: 110
        onTriggered: timeline.updateCurveBuffer(true)
    }

    function updateCurveRows() {
        if (!drawingActive) {
            curveDirty = true
            return
        }
        if (pitchOffset < curveTopRow || pitchOffset > curveTopRow + curveExtraRows) {
            curveExtraRows = 16
            curveTopRow = pitchOffset - 8
        }
    }

    function emptyMessage() {
        if (!hasSource) return ""
        if (!visibleNoteCount)
            return multi ? vwaTr("焦点轨在当前时间没有音符；点击泳道切换焦点，或勾选批量目标")
                : vwaTr("当前时间没有音符，可搜索歌词或平移")
        return ""
    }

    onSourceKeyChanged: { closeLyric(); clearGesture(); focusedTrackId = ""; focusedNoteId = ""; centerOnSource = true; schedulePitchSuggestion() }
    onTargetKeyChanged: scheduleScorePaint()
    onVisibleNotesChanged: { if (!panGesture) schedulePitchSuggestion(); scheduleScorePaint() }
    onLaneNotesChanged: scheduleScorePaint(); onLaneTracksChanged: scheduleScorePaint()
    onHasPitchNotesChanged: scheduleScorePaint(); onStyleSpansChanged: scheduleScorePaint()
    onReviewMarkersChanged: scheduleScorePaint()
    onReviewActiveIdChanged: scheduleScorePaint()
    onActiveTrackChanged: { closeLyric(); clearGesture(); scheduleScorePaint() }
    onScoreEditableChanged: if (!scoreEditable) closeLyric()
    onNoteToolChanged: { clearGesture(); scheduleScorePaint() }
    onPitchToolChanged: clearGesture(); onStyleToolChanged: clearGesture()
    onVisibleChanged: if (!visible) { closeLyric(); clearGesture() }
    onVisibleStartChanged: { scheduleCurveBuffer(false); scheduleScorePaint() }
    onVisibleSpanChanged: {
        scheduleCurveBuffer(true)
        scheduleScorePaint()
    }
    onPitchOffsetChanged: { updateCurveRows(); scheduleScorePaint() }
    onPitchRowHeightChanged: scheduleScorePaint()
    onSelectionStartChanged: scheduleScorePaint(); onSelectionEndChanged: scheduleScorePaint()
    onBeatMarksChanged: scheduleScorePaint(); onDragTimeChanged: scheduleScorePaint()
    onPressTimeChanged: scheduleScorePaint()
    onFocusedNoteChanged: scheduleScorePaint(); onSelectedNoteSetChanged: scheduleScorePaint()
    onHoveredNoteChanged: scheduleScorePaint()
    onHoveredLaneNoteChanged: scheduleScorePaint(); onActiveFocusChanged: scheduleScorePaint()
    onActivePitchChanged: scheduleScorePaint()
    onDarkChanged: scheduleScorePaint(); onWidthChanged: scheduleScorePaint(); onHeightChanged: scheduleScorePaint()
    Component.onCompleted: { updateCurveBuffer(); updateCurveRows(); schedulePitchSuggestion(); scheduleScorePaint() }

    Connections {
        target: timeline.controller
        function onNoteLocated(pitch, track, identity) { timeline.revealPitch(pitch, track, identity) }
    }

    Keys.onLeftPressed: event => {
        if (gestureType) { event.accepted = true; return }
        if ((event.modifiers & Qt.AltModifier) && noteTool && selectedNotes.length > 0) {
            event.accepted = controller.nudgeSelectedNotes(-1)
            return
        }
        event.accepted = moveNoteCursor(-1)
    }
    Keys.onRightPressed: event => {
        if (gestureType) { event.accepted = true; return }
        if ((event.modifiers & Qt.AltModifier) && noteTool && selectedNotes.length > 0) {
            event.accepted = controller.nudgeSelectedNotes(1)
            return
        }
        event.accepted = moveNoteCursor(1)
    }
    Keys.onUpPressed: event => event.accepted = pitchKey(1, event)
    Keys.onDownPressed: event => event.accepted = pitchKey(-1, event)
    Keys.onPressed: function(event) {
        if (gestureType) {
            if (event.key === Qt.Key_Escape)
                clearGesture()
            event.accepted = true
        } else if (event.key === Qt.Key_Escape) {
            if (selectedNotes.length > 0 || selection.regionId || selectionEnd > selectionStart) {
                clearSelection()
                event.accepted = true
            }
        } else if (event.key === Qt.Key_Delete || event.key === Qt.Key_Backspace) {
            if (selectedNotes.length > 0) {
                controller.deleteSelectedNotes()
                event.accepted = true
            } else if (selection.regionId) {
                controller.removeSelectedRegion()
                event.accepted = true
            }
        } else if (event.key === Qt.Key_F2 && scoreEditable) {
            event.accepted = openLyric(focusedNote)
        } else if (event.key === Qt.Key_PageUp || event.key === Qt.Key_PageDown) {
            event.accepted = movePitch((event.key === Qt.Key_PageUp ? -1 : 1)
                * Math.max(1, Math.floor(rowsInView) - 1))
        } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
            if (!focusedNote)
                moveNoteCursor(1)
            if (focusedNote) {
                event.accepted = openLyric(focusedNote)
            }
        }
    }


    readonly property var sceneInteraction: ({
        selectedNoteIds: selectedNotes, focusedNoteId: focusedNoteId, activeFocus: activeFocus,
        hoveredNoteId: hoveredNote ? hoveredNote.id : "",
        hoveredLaneNoteId: hoveredLaneNote ? hoveredLaneNote.id : "",
        noteTool: noteTool, activePitch: activePitch,
        selectionStart: selectionStart, selectionEnd: selectionEnd, pressTime: pressTime, dragTime: dragTime,
        previewNotes: noteGhost && !noteGhost.reason ? noteGhost.notes || [] : [],
        reviewMarkers: reviewMarkers, reviewActiveId: reviewActiveId,
        regionLabel: vwaTr("风格"), emptyRegionLabel: vwaTr("还未应用片段"), pitchLabel: qsTr("音高"),
        laneFooter: multi ? [vwaTr("当前时间没有歌词"),
            vwaTr("焦点钢琴卷帘") + " · " + String(findTrack(activeTrack).name || activeTrack || "—")
                + (hiddenLaneCount > 0 ? " · " + vwaTr("另有 {count} 轨，从焦点框选择").replace("{count}", hiddenLaneCount) : ""),
            laneY(laneTracks.length), focusHeaderHeight, laneRowHeight, regionBandHeight] : null
    })
    onViewportStateChanged: scheduleScorePaint()
    onSceneInteractionChanged: scheduleScorePaint()
    onSceneRevisionChanged: scheduleScorePaint()

    TuningScorePaintItem {
        id: score
        objectName: "tuningScorePaint"
        anchors.fill: parent
        paintColors: ({
            surface: theme.surface, raised: theme.raised, base: theme.base,
            pitchBlack: theme.pitchBlack, pitchWhite: theme.pitchWhite,
            pianoBlack: theme.pianoBlack, pianoWhite: theme.pianoWhite,
            gridSub: theme.gridSub, gridBeat: theme.gridBeat, gridBar: theme.gridBar,
            accent: theme.accent, text: theme.text, muted: theme.muted,
            line: theme.line, lineSubtle: theme.lineSubtle
        })
    }

    UiG2Rect {
        id: tuningPitchZoomBar
        visible: timeline.hasSource && timeline.plotLeft >= 36 && timeline.rulerHeight >= 18
        x: 1
        y: 1
        width: Math.max(0, timeline.plotLeft - 2)
        height: Math.max(0, timeline.rulerHeight - 2)
        z: 6
        radius: VwaTheme.radiusSm
        fillColor: timeline.theme.bgRaised
        borderColor: timeline.theme.lineSubtle
        borderWidth: 1
        Row {
            anchors.fill: parent
            anchors.margins: 1
            spacing: 0
            Repeater {
                model: [
                    { name: "tuningPitchZoomOut", glyph: "\u2212", tip: timeline.vwaTr("纵向缩小 (Alt+滚轮)"), action: "out" },
                    { name: "tuningPitchZoomReset", glyph: "\u2022", tip: timeline.vwaTr("重置纵向缩放 (双击琴键)"), action: "reset" },
                    { name: "tuningPitchZoomIn", glyph: "+", tip: timeline.vwaTr("纵向放大 (Alt+滚轮)"), action: "in" }
                ]
                Rectangle {
                    required property var modelData
                    objectName: modelData.name
                    width: Math.floor(parent.width / 3)
                    height: parent.height
                    radius: timeline.theme.radiusXs
                    color: zoomBtnMouse.pressed ? timeline.theme.selected
                        : zoomBtnMouse.containsMouse ? timeline.theme.hover : "transparent"
                    Accessible.role: Accessible.Button
                    Accessible.name: modelData.tip
                    Text {
                        anchors.centerIn: parent
                        text: modelData.glyph
                        color: timeline.theme.text
                        opacity: zoomBtnMouse.containsMouse || zoomBtnMouse.pressed ? 1.0 : 0.78
                        font.family: timeline.theme.uiFont
                        font.pixelSize: Math.max(12, Math.round(13 * timeline.scale))
                        font.weight: Font.DemiBold
                    }
                    MouseArea {
                        id: zoomBtnMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        ToolTip.visible: containsMouse && !pressed
                        ToolTip.delay: 500
                        ToolTip.text: modelData.tip
                        onClicked: {
                            if (modelData.action === "out")
                                timeline.zoomPitch(1 / 1.15)
                            else if (modelData.action === "in")
                                timeline.zoomPitch(1.15)
                            else
                                timeline.resetPitchZoom()
                        }
                    }
                }
            }
        }
    }

    Rectangle {
        x: visible ? timeline.xForTime(timeline.cursorTime) : 0; y: timeline.rulerHeight; width: 1
        height: Math.max(0, timeline.height - y); color: timeline.theme.accent; opacity: 0.75; z: 2
        visible: timeline.cursorTime >= timeline.visibleStart && timeline.cursorTime <= timeline.visibleEnd
    }

    Rectangle {
        id: tuningMarqueeOverlay
        visible: !!timeline.marqueeEnd
        x: visible ? timeline.plotLeft + Math.min(timeline.pressX, timeline.marqueeEnd.x) : 0
        y: visible ? timeline.plotTop + Math.min(timeline.pressY, timeline.marqueeEnd.y) : 0
        width: visible ? Math.abs(timeline.pressX - timeline.marqueeEnd.x) : 0
        height: visible ? Math.abs(timeline.pressY - timeline.marqueeEnd.y) : 0
        color: Qt.rgba(timeline.theme.accent.r, timeline.theme.accent.g, timeline.theme.accent.b, 0.18)
        border { color: timeline.theme.accent; width: 1 }
        z: 3
    }

    Repeater {
        id: laneInputs
        model: timeline.multi ? timeline.laneTracks : []
        Item {
            id: laneInput
            required property var modelData
            required property int index
            objectName: "tuningTrackLane_" + String(modelData.track.id)
            x: 0
            y: timeline.laneY(index)
            width: timeline.plotRight
            height: timeline.laneRowHeight
            Accessible.role: Accessible.Pane
            Accessible.name: String(modelData.track.name || modelData.track.id)
            Accessible.description: timeline.laneDescription(modelData)

            MouseArea {
                id: laneHit
                property bool headerPress: false
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton | Qt.MiddleButton
                hoverEnabled: true
                preventStealing: true
                cursorShape: Qt.PointingHandCursor
                onPressed: mouse => {
                    if (timeline.view.busy) {
                        mouse.accepted = false
                        return
                    }
                    headerPress = mouse.button === Qt.LeftButton && mouse.x < timeline.plotLeft
                    timeline.forceActiveFocus(Qt.MouseFocusReason)
                    if (mouse.button === Qt.MiddleButton) {
                        timeline.gestureType = "pan"
                        timeline.panGesture = timeline.beginPan(mouse.x, mouse.y)
                    } else if (mouse.x >= timeline.plotLeft) {
                        timeline.startRange(mouse.x - timeline.plotLeft, mouse.y, mouse.modifiers)
                    }
                }
                onPositionChanged: function(mouse) {
                    if (pressed && timeline.panGesture) {
                        timeline.movePan(timeline.panGesture, mouse.x, mouse.y)
                        return
                    }
                    if (pressed && isFinite(timeline.pressTime))
                        timeline.dragTime = timeline.snapAt(timeline.timeForPlotX(mouse.x - timeline.plotLeft), mouse.modifiers, "")
                    timeline.hoveredLaneNote = timeline.laneNoteAt(mouse.x,
                        mouse.y + laneInput.y, modelData.track.id)
                }
                onExited: {
                    if (timeline.hoveredLaneNote
                            && timeline.hoveredLaneNote.trackId === String(modelData.track.id))
                        timeline.hoveredLaneNote = null
                }
                onReleased: function(mouse) {
                    const header = headerPress
                    headerPress = false
                    if (timeline.view.busy || mouse.button !== Qt.LeftButton) {
                        timeline.clearGesture()
                        return
                    }
                    if (!header && !timeline.gestureType)
                        return
                    if (isFinite(timeline.pressTime) && timeline.finishRange(mouse.x - timeline.plotLeft, mouse.modifiers))
                        return
                    if (mouse.x < 0 || mouse.x > width || mouse.y < 0 || mouse.y > height)
                        return
                    const note = timeline.laneNoteAt(mouse.x, mouse.y + laneInput.y,
                        modelData.track.id)
                    if (note)
                        timeline.selectNote(note)
                    else
                        timeline.controller.focusTrack(String(modelData.track.id))
                }
                onCanceled: { headerPress = false; timeline.clearGesture() }
                onWheel: wheel => wheel.accepted = pressed || timeline.viewportWheel(wheel, wheel.x - timeline.plotLeft)
                ToolTip.visible: containsMouse
                ToolTip.delay: 500
                ToolTip.text: timeline.laneDescription(modelData)
            }
        }
    }

    Repeater {
        model: timeline.styleBlocks
        Item {
            id: styleBlock
            required property var modelData
            readonly property var region: modelData.region
            readonly property color tint: region.color || timeline.theme.accent
            readonly property real firstX: timeline.xForTime(Number(region.start))
            readonly property real lastX: timeline.xForTime(Number(region.end))
            x: Math.max(timeline.plotLeft, firstX)
            y: timeline.rulerHeight + modelData.row * timeline.regionRowHeight + 1
            width: Math.max(0, Math.min(timeline.plotRight, lastX) - x)
            height: timeline.regionBandHeight
            visible: width > 0

            function openRegion() {
                timeline.regionFocused()
                timeline.controller.editRegion(String(region.id))
            }

            UiButton {
                id: regionButton
                theme: timeline.theme
                objectName: "tuningStyleBand_" + String(styleBlock.region.id)
                anchors.fill: parent
                hoverEnabled: true
                padding: 0
                leftPadding: Math.round(5 * timeline.scale)
                rightPadding: leftPadding
                text: String(styleBlock.region.label)
                enabled: !timeline.view.busy
                Accessible.name: styleBlock.region.trackName + " · " + text
                ToolTip.visible: (styleDrag.containsMouse || visualFocus) && !styleDrag.pressed
                ToolTip.text: Accessible.name + " · " + timeline.formatTime(styleBlock.region.start, 3)
                    + " – " + timeline.formatTime(styleBlock.region.end, 3)
                ToolTip.delay: 500
                onClicked: styleBlock.openRegion()
                contentItem: Text {
                    text: regionButton.text
                    color: timeline.theme.regionInk
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Math.max(12, Math.round(10 * timeline.scale))
                    textFormat: Text.PlainText
                }
                background: Rectangle {
                    radius: timeline.theme.radiusXs
                    color: Qt.darker(styleBlock.tint, styleDrag.containsMouse ? 1 : 1.25)
                    border.color: regionButton.visualFocus || styleBlock.region.id === timeline.selection.regionId
                        ? timeline.theme.text : styleBlock.tint
                    Repeater {
                        model: styleDrag.containsMouse && parent.width >= 26 ? 2 : 0
                        Rectangle {
                            required property int index
                            x: index === 0 ? 2 : parent.width - 4
                            y: 3
                            width: 2
                            height: Math.max(0, parent.height - 6)
                            radius: width / 2
                            color: timeline.theme.regionInk
                            opacity: 0.65
                        }
                    }
                }
            }

            Rectangle {
                visible: styleDrag.pressed && styleDrag.moved && timeline.gestureType === "clip"
                x: Math.max(timeline.plotLeft, timeline.xForTime(styleDrag.start)) - styleBlock.x
                width: Math.max(0, Math.min(timeline.plotRight, timeline.xForTime(styleDrag.end))
                    - styleBlock.x - x)
                height: parent.height
                border.color: timeline.theme.text
                color: Qt.rgba(styleBlock.tint.r, styleBlock.tint.g, styleBlock.tint.b, 0.55)
                radius: timeline.theme.radiusXs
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
                    const hit = Math.min(8 * timeline.scale, width / 3)
                    return x < hit && styleBlock.firstX >= timeline.plotLeft ? "left"
                        : x > width - hit && styleBlock.lastX <= timeline.plotRight ? "right" : "move"
                }
                cursorShape: (pressed ? mode : grip(mouseX)) !== "move" ? Qt.SizeHorCursor
                    : (pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor)
                onPressed: mouse => {
                    timeline.gestureType = "clip"
                    pressX = mouse.x
                    mode = grip(mouse.x)
                    start = Number(styleBlock.region.start)
                    end = Number(styleBlock.region.end)
                    moved = false
                    regionButton.forceActiveFocus(Qt.MouseFocusReason)
                }
                onPositionChanged: mouse => {
                    const delta = mouse.x - pressX
                    if (!pressed || timeline.gestureType !== "clip" || (!moved && Math.abs(delta) < 3))
                        return
                    moved = true
                    const first = Number(styleBlock.region.start)
                    const last = Number(styleBlock.region.end)
                    const shift = delta * timeline.visibleSpan / timeline.plotWidth
                    const track = String(styleBlock.region.trackId)
                    if (mode === "left") {
                        start = timeline.clamp(timeline.snapAt(first + shift, mouse.modifiers, track),
                                               timeline.origin, last - .025)
                    } else if (mode === "right") {
                        end = timeline.clamp(timeline.snapAt(last + shift, mouse.modifiers, track),
                                             first + .025, timeline.fullEnd)
                    } else {
                        const nearFirst = timeline.snapAt(first + shift, mouse.modifiers, track) - first
                        const nearLast = timeline.snapAt(last + shift, mouse.modifiers, track) - last
                        const snapped = nearFirst === shift ? nearLast : nearLast === shift ? nearFirst
                            : (Math.abs(nearFirst - shift) <= Math.abs(nearLast - shift) ? nearFirst : nearLast)
                        const bounded = timeline.clamp(snapped, timeline.origin - first, timeline.fullEnd - last)
                        start = first + bounded
                        end = last + bounded
                    }
                }
                onReleased: {
                    if (timeline.gestureType !== "clip")
                        return
                    timeline.clearGesture()
                    if (moved) {
                        const nextStart = start
                        const nextEnd = end
                        moved = false
                        timeline.regionFocused()
                        timeline.controller.moveRegion(String(styleBlock.region.id), nextStart, nextEnd)
                    } else {
                        styleBlock.openRegion()
                    }
                }
                onCanceled: { moved = false; timeline.clearGesture() }
            }
        }
    }

    MouseArea {
        id: tuningRulerMouse
        objectName: "tuningRulerMouse"
        x: timeline.plotLeft
        y: 0
        width: timeline.plotWidth
        height: timeline.rulerHeight
        acceptedButtons: Qt.LeftButton
        hoverEnabled: true
        enabled: timeline.hasSource
        cursorShape: Qt.PointingHandCursor
        ToolTip.visible: containsMouse
        ToolTip.delay: 600
        ToolTip.text: timeline.vwaTr("滚轮平移，Ctrl 横向缩放，Alt 纵向缩放，Shift 滚动音域。点击定位试听。")
        onClicked: mouse => {
            timeline.forceActiveFocus(Qt.MouseFocusReason)
            timeline.editCursor = timeline.timeForPlotX(mouse.x)
            timeline.controller.toggleReferenceTransport(timeline.editCursor)
        }
        onWheel: wheel => wheel.accepted = timeline.viewportWheel(wheel, wheel.x, wheel.y)
    }

    MouseArea {
        id: tuningPianoGutter
        objectName: "tuningPianoGutter"
        width: timeline.plotLeft
        y: timeline.plotTop
        height: timeline.plotHeight
        acceptedButtons: Qt.LeftButton
        hoverEnabled: true
        enabled: timeline.hasSource
        cursorShape: Qt.PointingHandCursor
        ToolTip.visible: containsMouse && !pressed
        ToolTip.delay: 600
        ToolTip.text: timeline.vwaTr("点按试听；滚轮滚动音域，Alt+滚轮纵向缩放，双击重置")
        onPressed: function(mouse) {
            timeline.forceActiveFocus(Qt.MouseFocusReason)
            const p = timeline.pitchAtPlotY(mouse.y)
            timeline.pressedKeyPitch = p
            timeline.controller.playPianoNote(p, false)
        }
        onPositionChanged: function(mouse) {
            const p = timeline.pitchAtPlotY(mouse.y)
            if (pressed) {
                if (p !== timeline.pressedKeyPitch) {
                    timeline.pressedKeyPitch = p
                    timeline.controller.playPianoNote(p, false)
                }
            } else {
                timeline.hoveredKeyPitch = p
            }
        }
        onReleased: timeline.pressedKeyPitch = -1
        onCanceled: timeline.pressedKeyPitch = -1
        onExited: { timeline.hoveredKeyPitch = -1; if (!pressed) timeline.pressedKeyPitch = -1 }
        onDoubleClicked: timeline.resetPitchZoom()
        onWheel: wheel => {
            const dy = wheel.pixelDelta.y || wheel.angleDelta.y
            if (!dy) return
            if (wheel.modifiers & Qt.AltModifier)
                timeline.zoomPitch(dy > 0 ? 1.15 : 1 / 1.15, wheel.y + timeline.plotTop)
            else
                timeline.movePitch(dy > 0 ? -2 : 2)
            wheel.accepted = true
        }
    }

    MouseArea {
        id: scoreMouse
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
                ? (timeline.noteGesture.action === "locked" ? Qt.ForbiddenCursor
                    : (timeline.noteGesture.action === "resize" || timeline.noteGesture.action === "resize_left"
                        ? Qt.SizeHorCursor : Qt.ClosedHandCursor))
            : timeline.styleTool ? Qt.CrossCursor
            : timeline.noteTool && timeline.resizeHit(timeline.hoveredBox, mouseX + x) ? Qt.SizeHorCursor
            : timeline.noteTool && timeline.hoveredNote && (!timeline.hoveredNote.timingReason || !timeline.hoveredNote.pitchReason)
                ? Qt.OpenHandCursor : timeline.hoveredNote ? Qt.PointingHandCursor : Qt.CrossCursor
        ToolTip.visible: !!timeline.hoveredNote && !pressed
        ToolTip.delay: 500
        ToolTip.text: timeline.hoveredNote ? timeline.noteDescription(timeline.hoveredNote) : ""
        property bool rightPanned: false
        onPressed: function(mouse) {
            timeline.forceActiveFocus(Qt.MouseFocusReason)
            if (timeline.view.busy === true) {
                mouse.accepted = false
                return
            }
            if (mouse.button === Qt.MiddleButton) {
                timeline.gestureType = "pan"
                timeline.panGesture = timeline.beginPan(mouse.x, mouse.y)
                return
            }
            if (mouse.button === Qt.RightButton) {
                timeline.pressX = mouse.x
                timeline.pressY = mouse.y
                rightPanned = false
                const hitBox = timeline.noteBoxAt(mouse.x + x, mouse.y + y)
                timeline.contextNote = hitBox ? hitBox.note : null
                timeline.contextTime = timeline.snapAt(timeline.timeForPlotX(mouse.x), mouse.modifiers, timeline.activeTrack)
                timeline.gestureType = "right_pan"
                if (!hitBox)
                    timeline.panGesture = timeline.beginPan(mouse.x, mouse.y)
                return
            }
            timeline.pressX = mouse.x
            timeline.pressY = mouse.y
            timeline.dragMouseX = mouse.x
            timeline.dragMouseY = mouse.y
            timeline.editCursor = timeline.timeForPlotX(mouse.x)
            timeline.selectOnly = !!(mouse.modifiers & Qt.ShiftModifier)
            if (!timeline.selectOnly && timeline.pitchTool) {
                timeline.gestureType = "pitch"
                timeline.controller.deferInteractiveWork()
                const note = timeline.pitchNoteAt(mouse.x, mouse.y)
                if (note && !note.drawReason)
                    timeline.selectNote(note)
                timeline.pitchGesture = {note: note, kind: timeline.pitchTool, points: []}
                timeline.pitchSample(mouse.x, mouse.y, mouse.modifiers, true)
                return
            }
            const box = timeline.noteBoxAt(mouse.x + x, mouse.y + y)
            if (timeline.noteTool && box) {
                if (mouse.modifiers & Qt.ShiftModifier) {
                    timeline.selectNoteWithModifiers(box.note, mouse.modifiers)
                    return
                }
                if (mouse.modifiers & Qt.ControlModifier) {
                    timeline.gestureType = "toggle"
                    timeline.noteGesture = {note: box.note}
                    return
                }
                timeline.gestureType = "note"
                const edge = timeline.resizeEdge(box, mouse.x + x)
                const action = edge ? edge
                    : (box.note.timingReason && box.note.pitchReason ? "locked" : "move")
                timeline.noteGesture = {note: box.note, action: action}
                timeline.lastAuditionPitch = box.note.pitch
                if (!timeline.selectedNoteSet.has(box.note.id)) timeline.selectNote(box.note)
                return
            }
            if (timeline.noteTool) {
                timeline.gestureType = "marquee"
                return
            }
            timeline.startRange(mouse.x, mouse.y, mouse.modifiers)
        }
        onPositionChanged: function(mouse) {
            if (!pressed)
                return
            if (timeline.gestureType === "right_pan") {
                if (!rightPanned && Math.hypot(mouse.x - timeline.pressX, mouse.y - timeline.pressY) >= 4 * timeline.scale) {
                    rightPanned = true
                    if (!timeline.panGesture)
                        timeline.panGesture = timeline.beginPan(timeline.pressX, timeline.pressY)
                }
                if (rightPanned && timeline.panGesture)
                    timeline.movePan(timeline.panGesture, mouse.x, mouse.y)
                return
            }
            if (timeline.panGesture) {
                timeline.movePan(timeline.panGesture, mouse.x, mouse.y)
            } else if (timeline.gestureType === "marquee") {
                timeline.marqueeEnd = {x: mouse.x, y: mouse.y}
            } else if (timeline.pitchGesture) {
                timeline.pitchSample(mouse.x, mouse.y, mouse.modifiers, false)
            } else if (timeline.noteGesture && timeline.noteGesture.action) {
                const gesture = timeline.noteGesture
                timeline.dragMouseX = mouse.x
                timeline.dragMouseY = mouse.y
                if (gesture.action === "locked") {
                    if (Math.hypot(mouse.x - timeline.pressX, mouse.y - timeline.pressY) >= 4 * timeline.scale)
                        timeline.noteGhost = {reason: gesture.note.timingReason || gesture.note.pitchReason}
                    return
                }
                const request = timeline.dragRequest(gesture, mouse.x, mouse.y, mouse.modifiers)
                if (gesture.note.timingReason && !request.horizontal && request.pitch === gesture.note.pitch
                        && Math.abs(mouse.x - timeline.pressX) >= 6 * timeline.scale) {
                    timeline.noteGhost = {reason: gesture.note.timingReason}
                    return
                }
                const last = timeline.ghostRequest
                if (last && last.pitch === request.pitch && last.seconds === request.seconds
                        && last.horizontal === request.horizontal && last.pushNeighbors === request.pushNeighbors)
                    return
                timeline.ghostRequest = request
                if (gesture.action === "move" && request.pitch !== timeline.lastAuditionPitch) {
                    timeline.lastAuditionPitch = request.pitch
                    timeline.controller.playPianoNote(request.pitch, true)
                }
                timeline.noteGhost = request.horizontal || request.pitch !== gesture.note.pitch
                    ? timeline.controller.previewNoteGeometry(gesture.note.id, gesture.action,
                        request.seconds, request.pitch, request.horizontal, request.pushNeighbors) : null
            } else if (isFinite(timeline.pressTime))
                timeline.dragTime = timeline.snapAt(timeline.timeForPlotX(mouse.x), mouse.modifiers, "")
        }
        onReleased: function(mouse) {
            const kind = timeline.gestureType
            if (!kind)
                return
            if (kind === "right_pan") {
                const wasPan = rightPanned
                rightPanned = false
                if (wasPan && timeline.panGesture)
                    timeline.movePan(timeline.panGesture, mouse.x, mouse.y)
                timeline.clearGesture()
                if (!wasPan) {
                    if (timeline.contextNote && !timeline.selectedNoteSet.has(timeline.contextNote.id))
                        timeline.selectNote(timeline.contextNote)
                    tuningNoteContextMenu.popup(mouse.x, mouse.y)
                }
                return
            }
            if (kind === "pan") {
                timeline.movePan(timeline.panGesture, mouse.x, mouse.y)
                timeline.clearGesture()
                return
            }
            if (kind === "marquee") {
                timeline.finishMarquee(mouse.x, mouse.y, mouse.modifiers)
                return
            }
            if (kind === "toggle") {
                const note = timeline.noteGesture.note
                const clicked = Math.hypot(mouse.x - timeline.pressX, mouse.y - timeline.pressY) < 4 * timeline.scale
                timeline.clearGesture()
                if (clicked) timeline.selectNoteWithModifiers(note, Qt.ControlModifier)
                return
            }
            if (kind === "pitch") {
                const gesture = timeline.pitchGesture
                if (gesture) {
                    timeline.pitchSample(mouse.x, mouse.y, mouse.modifiers, true)
                    timeline.clearGesture()
                    const times = gesture.points.map(point => point[0])
                    if (gesture.kind === "erase" || Math.max(...times) > Math.min(...times))
                        timeline.controller.brushPitchAbsolute(timeline.activeTrack, gesture.kind, gesture.points)
                } else {
                    timeline.clearGesture()
                }
                return
            }
            if (kind === "note") {
                const gesture = timeline.noteGesture
                const request = gesture.action && gesture.action !== "locked"
                    ? (timeline.ghostRequest || timeline.dragRequest(gesture, mouse.x, mouse.y, mouse.modifiers)) : null
                timeline.clearGesture()
                if (request && (request.horizontal || request.pitch !== gesture.note.pitch)) {
                    if (timeline.controller.editNoteGeometry(gesture.note.id, gesture.action,
                            request.seconds, request.pitch, request.horizontal, request.pushNeighbors))
                        timeline.revealPitch(request.pitch, gesture.note.trackId, gesture.note.id)
                } else timeline.selectNote(gesture.note)
                return
            }
            const dx = Math.abs(mouse.x - timeline.pressX)
            const dy = Math.abs(mouse.y - timeline.pressY)
            const click = dx < 3 * timeline.scale && dy < 3 * timeline.scale
            const modifiers = timeline.selectOnly ? mouse.modifiers | Qt.ShiftModifier : mouse.modifiers
            if (timeline.finishRange(mouse.x, mouse.modifiers) || !click || timeline.view.busy)
                return
            const box = timeline.noteBoxAt(mouse.x + x, mouse.y + y)
            if (box) timeline.selectNoteWithModifiers(box.note, modifiers)
            else timeline.clearSelection()
        }
        onCanceled: { rightPanned = false; timeline.clearGesture() }
        onDoubleClicked: function(mouse) {
            if (timeline.pitchTool || mouse.button !== Qt.LeftButton || mouse.modifiers & (Qt.ShiftModifier | Qt.ControlModifier))
                return
            const box = timeline.noteBoxAt(mouse.x + x, mouse.y + y)
            if (box) {
                timeline.openLyric(box.note)
            } else if (timeline.noteTool && timeline.scoreEditable && !timeline.view.busy) {
                const start = timeline.snapAt(timeline.timeForPlotX(mouse.x), mouse.modifiers, timeline.activeTrack)
                const bpmVal = Number(timeline.view.bpm || 120)
                const div = Number(timeline.view.beatDivision || 8)
                const dur = timeline.view.snapEnabled && bpmVal > 0 && div > 0
                    ? Math.max(0.12, Math.min(1.0, (60 / bpmVal) * (4 / div)))
                    : 0.25
                const pitch = timeline.pitchAtPlotY(mouse.y)
                if (timeline.controller.insertNoteAt(start, start + dur, pitch))
                    timeline.openLyric(timeline.controller.currentSelectionNote())
            }
        }
        onWheel: wheel => wheel.accepted = pressed || !!timeline.lyricNote || timeline.viewportWheel(wheel, wheel.x, wheel.y)

        UiMenu {
            id: tuningNoteContextMenu
            objectName: "tuningNoteContextMenu"
            theme: timeline.theme
            UiMenuItem {
                text: timeline.vwaTr("修改歌词 (F2)")
                visible: !!(timeline.contextNote && timeline.scoreEditable)
                enabled: !!(timeline.contextNote && !timeline.contextNote.lyricReason)
                onTriggered: if (timeline.contextNote) timeline.openLyric(timeline.contextNote)
            }
            UiMenuItem {
                text: timeline.vwaTr("吸附原唱音高 (A)")
                visible: !!timeline.contextNote && timeline.scoreEditable
                onTriggered: timeline.controller.phrases.action("snap")
            }
            UiMenuItem {
                objectName: "tuningContextSplit"
                action: timeline.editActions ? timeline.editActions.split : null
                text: action ? action.text : timeline.vwaTr("在此处拆分音符 (S)")
                visible: !!(timeline.contextNote && timeline.scoreEditable)
                enabled: action ? action.enabled : !!(timeline.contextNote && !timeline.view.busy)
                onTriggered: if (!action && timeline.contextNote) timeline.controller.splitNoteAt(timeline.contextNote.id, timeline.contextTime)
            }
            UiMenuItem {
                action: timeline.editActions ? timeline.editActions.merge : null
                text: action ? action.text : timeline.vwaTr("合并所选音符 (M)")
                visible: timeline.selectedNotes.length > 0 && timeline.scoreEditable
                enabled: action ? action.enabled : !timeline.view.busy
                onTriggered: if (!action) timeline.controller.mergeSelectedNotes()
            }
            UiMenuItem {
                text: timeline.vwaTr("升高八度 (Ctrl+↑)")
                visible: timeline.selectedNotes.length > 0 && timeline.scoreEditable
                enabled: !timeline.view.busy
                onTriggered: timeline.controller.phrases.action("12")
            }
            UiMenuItem {
                text: timeline.vwaTr("降低八度 (Ctrl+↓)")
                visible: timeline.selectedNotes.length > 0 && timeline.scoreEditable
                enabled: !timeline.view.busy
                onTriggered: timeline.controller.phrases.action("-12")
            }
            UiMenuItem {
                objectName: "tuningContextQuantizeQuick"
                readonly property int quickDivision: Number(timeline.view.beatDivision || 0) > 0
                    ? Number(timeline.view.beatDivision) : 16
                text: timeline.vwaTr("按 1/{0} 网格量化").replace("{0}", quickDivision)
                visible: timeline.selectedNotes.length > 0 && timeline.scoreEditable
                enabled: !timeline.view.busy
                onTriggered: timeline.controller.quantizeNotes(quickDivision, 1.0, "onset", false)
            }
            UiMenuItem {
                objectName: "tuningContextQuantizePanel"
                text: timeline.vwaTr("打开音符量化面板… (Q)")
                visible: timeline.scoreEditable
                enabled: !timeline.view.busy
                onTriggered: if (timeline.editActions && timeline.editActions.openQuantize) timeline.editActions.openQuantize()
            }
            UiMenuItem {
                text: timeline.vwaTr("恢复原始音高曲线")
                visible: timeline.selectedNotes.length > 0
                enabled: !timeline.view.busy && Number(timeline.controller.editStatus.pitchStrokeCount || 0) > 0
                onTriggered: timeline.controller.restoreSelectedNotesCurve()
            }
            UiMenuSeparator {
                visible: timeline.scoreEditable
            }
            UiMenuItem {
                objectName: "tuningContextCopyNotes"
                text: timeline.vwaTr("复制音符 (Ctrl+C)")
                visible: timeline.selectedNotes.length > 0 && timeline.scoreEditable
                enabled: !timeline.view.busy
                onTriggered: timeline.controller.copyNotesAsCommonNote()
            }
            UiMenuItem {
                objectName: "tuningContextDuplicateNotes"
                text: timeline.vwaTr("复制副本 (Ctrl+D)")
                visible: timeline.selectedNotes.length > 0 && timeline.scoreEditable
                enabled: !timeline.view.busy
                onTriggered: timeline.controller.duplicateSelectedNotes()
            }
            UiMenuItem {
                objectName: "tuningContextPasteNotes"
                text: timeline.vwaTr("粘贴音符 (Ctrl+V)")
                visible: timeline.scoreEditable
                enabled: !timeline.view.busy
                onTriggered: isFinite(timeline.contextTime) && timeline.contextTime >= 0
                    ? timeline.controller.pasteNotesFromCommonNoteAt(timeline.contextTime)
                    : timeline.controller.pasteNotesFromCommonNote()
            }
            UiMenuItem {
                objectName: "tuningContextToggleLock"
                text: timeline.vwaTr("锁定/解锁音符")
                visible: timeline.selectedNotes.length > 0 && timeline.scoreEditable
                    && (timeline.view.format === "svp" || timeline.view.format === "ustx" || timeline.view.format === "acep")
                enabled: !timeline.view.busy
                onTriggered: timeline.controller.toggleLockSelectedNotes()
            }
            UiMenuSeparator {
                visible: timeline.selectedNotes.length > 0 && timeline.scoreEditable
            }
            UiMenuItem {
                action: timeline.editActions ? timeline.editActions.deleteNotes : null
                text: action ? action.text : timeline.vwaTr("删除所选音符 (Del)")
                visible: timeline.selectedNotes.length > 0 && timeline.scoreEditable
                enabled: action ? action.enabled : !timeline.view.busy
                onTriggered: if (!action) timeline.controller.deleteSelectedNotes()
            }
            UiMenuItem {
                text: timeline.vwaTr("在此处新建音符")
                visible: !timeline.contextNote && timeline.scoreEditable
                enabled: !timeline.view.busy
                onTriggered: {
                    const start = isFinite(timeline.contextTime) ? timeline.contextTime : timeline.visibleStart
                    const pitch = timeline.pitchAtPlotY(timeline.pressY)
                    timeline.controller.insertNoteAt(start, start + 0.25, pitch)
                }
            }
            UiMenuItem {
                text: timeline.vwaTr("全选本轨音符 (Ctrl+A)")
                visible: !timeline.contextNote
                enabled: timeline.hasSource
                onTriggered: timeline.controller.selectAllNotes()
            }
            UiMenuItem {
                text: timeline.vwaTr("适配全曲视野 (Ctrl+0)")
                visible: !timeline.contextNote
                enabled: timeline.hasSource
                onTriggered: timeline.controller.setViewport(timeline.origin, timeline.fullSpan)
            }
        }
    }

    function pitchLayer(rows, color, width, dash, halo) {
        return {
            rows: rows, color: color, width: width * scale, dash: dash,
            halo: halo, haloWidth: 4.6 * scale
        }
    }

    Item {
        id: pitchViewport
        x: timeline.plotLeft
        y: timeline.plotTop
        width: timeline.plotWidth
        height: timeline.plotHeight
        clip: true

        PitchTexture {
            objectName: "tuningBasePitchInk"
            visible: timeline.drawingActive
            curveSource: timeline.controller
            curveChannel: "roll_base"
            curveRevision: timeline.controller.gpuCurveRevision
            layerStyle: ({
                scale: timeline.scale,
                referenceColor: String(timeline.referenceCurveColor),
                referenceDash: timeline.referenceCurveDash,
                originalColor: String(timeline.originalCurveColor),
                currentColor: String(timeline.currentCurveColor)
            })
        }
        PitchTexture {
            objectName: "tuningHandPitchInk"
            visible: timeline.drawingActive && timeline.manualCurves.length > 0
            curveSource: timeline.controller
            curveChannel: "roll_manual"
            curveRevision: timeline.controller.gpuCurveRevision
            layerStyle: ({
                scale: timeline.scale,
                handColor: String(timeline.handColor),
                haloColor: timeline.theme.pitchHalo
            })
        }
    }

    component PitchTexture: TuningCurvePaintItem {
        anchors.fill: parent
        projection: [timeline.visibleStart, timeline.visibleSpan, 0, width,
            (127.5 - timeline.pitchOffset) * timeline.pitchRowHeight, -timeline.pitchRowHeight]
    }

    Item {
        id: liveInk
        objectName: "tuningLivePitchInk"
        anchors.fill: pitchViewport
        clip: true
        readonly property var activeGesture: {
            const _rev = timeline.liveInkRevision
            const g = timeline.pitchGesture
            return (timeline.drawingActive && g && g.points && g.points.length) ? g : null
        }
        readonly property var eraseBounds: {
            const g = activeGesture
            if (!g || g.kind === "draw")
                return null
            let first = Infinity
            let last = -Infinity
            for (const point of g.points) {
                if (point[0] < first) first = point[0]
                if (point[0] > last) last = point[0]
            }
            return isFinite(first) && isFinite(last) ? {first: first, last: last} : null
        }

        PitchTexture {
            visible: !!(liveInk.activeGesture && liveInk.activeGesture.kind === "draw"
                        && liveInk.activeGesture.points.length >= 2)
            layers: visible ? [{
                rows: [{points: liveInk.activeGesture.points}],
                color: String(timeline.handColor),
                width: 2.2 * timeline.scale,
                dash: [],
                halo: timeline.theme.pitchHalo,
                haloWidth: 4.6 * timeline.scale
            }] : []
        }

        Rectangle {
            visible: !!liveInk.eraseBounds
            x: visible ? timeline.xForTime(liveInk.eraseBounds.first) - timeline.plotLeft : 0
            y: 0
            width: visible ? Math.max(2, timeline.xForTime(liveInk.eraseBounds.last) - timeline.plotLeft - x) : 0
            height: parent.height
            color: Qt.rgba(0.96, 0.43, 0.55, 0.24)
        }
    }

    UiG2Rect {
        id: tuningDragHud
        objectName: "tuningDragHud"
        visible: !!timeline.noteGesture && !!timeline.ghostRequest && !(timeline.noteGhost && timeline.noteGhost.reason)
        readonly property var primaryGhost: (timeline.noteGhost && timeline.noteGhost.notes && timeline.noteGhost.notes.length)
            ? timeline.noteGhost.notes[0] : null
        x: timeline.clamp(timeline.plotLeft + timeline.dragMouseX + 12, timeline.plotLeft + 6, timeline.plotRight - width - 6)
        y: timeline.clamp(timeline.plotTop + timeline.dragMouseY - height - 10, timeline.plotTop + 4, timeline.plotBottom - height - 4)
        z: 4
        radius: VwaTheme.radiusSm
        fillColor: timeline.theme.surface
        borderWidth: 1
        borderColor: timeline.theme.accent
        implicitWidth: dragHudText.implicitWidth + Math.round(14 * timeline.scale)
        implicitHeight: dragHudText.implicitHeight + Math.round(6 * timeline.scale)
        Text {
            id: dragHudText
            anchors.centerIn: parent
            color: timeline.theme.text
            font.pixelSize: Math.max(11, Math.round(11 * timeline.scale))
            font.weight: Font.DemiBold
            font.features: ({"tnum": 1})
            text: {
                if (!timeline.noteGesture || !timeline.ghostRequest) return ""
                const orig = timeline.noteGesture.note
                const req = timeline.ghostRequest
                const semi = req.pitch - orig.pitch
                const g = tuningDragHud.primaryGhost
                const dur = g ? Math.max(0, g.end - g.start) : Math.max(0, orig.end - orig.start)
                let label = timeline.pitchName(req.pitch)
                if (semi !== 0) label += " (" + (semi > 0 ? "+" : "") + semi + ")"
                label += " · " + dur.toFixed(2) + "s"
                return label
            }
        }
    }

    Item {
        id: tuningReferencePlayhead
        objectName: "tuningReferencePlayhead"
        visible: timeline.controller.referencePlaying && isFinite(timeline.controller.referencePlayhead)
            && px >= timeline.plotLeft && px <= timeline.plotRight
        readonly property real px: isFinite(timeline.controller.referencePlayhead)
            ? Math.round(timeline.xForTime(timeline.controller.referencePlayhead)) : -10
        x: px
        y: 0
        width: 1
        height: timeline.height
        z: 4
        Rectangle { anchors.fill: parent; color: timeline.theme.accent }
        Rectangle {
            x: -Math.floor(width / 2); y: 0
            width: Math.round(7 * timeline.scale); height: Math.round(5 * timeline.scale)
            radius: Math.min(timeline.theme.radiusXs, height / 2); color: timeline.theme.accent
        }
    }

    Rectangle {
        visible: !!timeline.noteGhost && !!timeline.noteGhost.reason
        x: timeline.plotLeft + Math.round(6 * timeline.scale)
        y: timeline.plotTop + Math.round(6 * timeline.scale)
        z: 2
        width: Math.max(0, Math.min(timeline.plotWidth - 12 * timeline.scale, editReason.implicitWidth + 18 * timeline.scale))
        height: editReason.implicitHeight + 8 * timeline.scale
        radius: timeline.theme.radiusXs
        color: timeline.theme.base
        border.color: timeline.theme.error
        Text {
            id: editReason
            anchors.centerIn: parent
            width: Math.max(0, parent.width - 12 * timeline.scale)
            text: (timeline.noteGhost || {}).reason || ""
            elide: Text.ElideRight
            color: timeline.theme.error
            font.pixelSize: Math.round(12 * timeline.scale)
        }
    }

    UiTextField {
        theme: timeline.theme
        id: lyricInput
        objectName: "tuningInlineLyric"
        visible: !!timeline.lyricNote
        z: 3
        width: Math.min(timeline.plotWidth, Math.round(212 * timeline.scale))
        height: Math.round(31 * timeline.scale)
        x: visible ? timeline.clamp(timeline.xForTime(timeline.lyricNote.start),
            timeline.plotLeft, timeline.plotRight - width) : 0
        y: visible ? timeline.clamp(timeline.yForPitch(timeline.lyricNote.pitch),
            timeline.plotTop, timeline.plotBottom - height) : 0
        font.pixelSize: Math.round(13 * timeline.scale)
        color: timeline.theme.text
        placeholderTextColor: timeline.theme.muted
        selectByMouse: true
        selectionColor: timeline.theme.accent
        selectedTextColor: timeline.theme.base
        placeholderText: timeline.vwaTr("音符歌词")
        Accessible.name: placeholderText
        Accessible.description: timeline.vwaTr("回车保存，Tab 下一字，Shift+Tab 上一字，Esc 取消。")
        background: UiG2Rect {
            radius: VwaTheme.radiusSm
            fillColor: timeline.theme.surface
            borderColor: timeline.theme.accent
            borderWidth: 1
        }
        onAccepted: timeline.finishLyric(1)
        onActiveFocusChanged: {
            if (activeFocus || !timeline.lyricNote)
                return
            const note = timeline.lyricNote
            const draft = text
            timeline.closeLyric()
            if (!inputMethodComposing && draft !== note.lyric && note.trackId === timeline.activeTrack
                    && timeline.scoreEditable)
                timeline.controller.editNoteLyric(note.id, draft)
        }
        Keys.onPressed: function(event) {
            if (inputMethodComposing)
                return
            if ((event.key === Qt.Key_Tab && event.modifiers === Qt.NoModifier)
                    || event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                timeline.finishLyric(1)
                event.accepted = true
            } else if (event.key === Qt.Key_Backtab || (event.key === Qt.Key_Tab && event.modifiers === Qt.ShiftModifier)) {
                timeline.finishLyric(-1)
                event.accepted = true
            } else if (event.key === Qt.Key_Escape) {
                timeline.closeLyric()
                timeline.forceActiveFocus(Qt.OtherFocusReason)
                event.accepted = true
            }
        }
    }

    Repeater {
        model: timeline.phrase ? 2 : 0
        Rectangle {
            required property int index
            readonly property real edge: timeline.clamp(timeline.xForTime(index ? timeline.phrase?.end ?? 0 : timeline.phrase?.start ?? 0),
                                                       timeline.plotLeft, timeline.plotRight)
            x: index ? edge : timeline.plotLeft
            y: timeline.plotTop
            width: index ? timeline.plotRight - edge : edge - timeline.plotLeft
            height: timeline.plotHeight
            color: timeline.theme.bgBase
            opacity: .44
        }
    }

    UiScrollBar {
        theme: timeline.theme
        objectName: "tuningPitchScrollBar"
        x: timeline.plotRight
        y: timeline.plotTop
        width: Math.max(1, timeline.width - x)
        height: timeline.plotHeight
        orientation: Qt.Vertical
        policy: ScrollBar.AlwaysOn
        size: timeline.rowsInView / 128
        position: timeline.pitchOffset / 128
        minimumSize: Math.min(1, Math.round(24 * timeline.scale) / height)
        enabled: timeline.hasSource
        Accessible.name: timeline.vwaTr("音高滚动")
        onPositionChanged: {
            if (pressed) {
                timeline.controller.deferInteractiveWork()
                timeline.topRow = timeline.clamp(position * 128, 0, 128 - timeline.rowsInView)
            }
        }
    }

    Text {
        x: timeline.plotLeft
        y: timeline.plotTop + (timeline.plotHeight - height) / 2
        width: timeline.plotWidth
        visible: text.length > 0
        horizontalAlignment: Text.AlignHCenter
        text: timeline.emptyMessage()
        color: timeline.theme.muted
        font.pixelSize: Math.round(12 * timeline.scale)
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
    }

    Rectangle {
        anchors.fill: parent
        color: "transparent"
        border.color: timeline.theme.accent
        border.width: timeline.activeFocus ? 1 : 0
    }
}
