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
        overlays.lyricInput.text = note.lyric
        overlays.lyricInput.forceActiveFocus(Qt.OtherFocusReason)
        overlays.lyricInput.selectAll()
        return true
    }

    function closeLyric() {
        if (lyricNote)
            lyricNote = null
    }

    function finishLyric(direction) {
        if (!lyricNote || overlays.lyricInput.inputMethodComposing)
            return
        const noteId = lyricNote.id
        if (!controller.editNoteLyric(noteId, overlays.lyricInput.text))
            return
        const next = direction ? controller.nextEditableLyric(noteId, direction) : null
        if (!next || !next.id || !openLyric(next)) {
            closeLyric()
            timeline.forceActiveFocus(Qt.OtherFocusReason)
        }
    }

    function noteGestureCursor(action) {
        if (action === "locked")
            return Qt.ForbiddenCursor
        return (action === "resize" || action === "resize_left") ? Qt.SizeHorCursor : Qt.ClosedHandCursor
    }

    function commitPitchBrush(gesture) {
        if (!gesture || !gesture.points || !gesture.points.length)
            return
        const times = gesture.points.map(point => point[0])
        if (gesture.kind === "erase" || Math.max(...times) > Math.min(...times))
            controller.brushPitchAbsolute(activeTrack, gesture.kind, gesture.points)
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

    TuningTimelineLanes {
        id: lanesLayer
        timeline: timeline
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

    TuningTimelineScoreInput {
        id: scoreMouse
        timeline: timeline
    }
    readonly property var tuningNoteContextMenu: scoreMouse.contextMenu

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

    TuningTimelineOverlays {
        id: overlays
        timeline: timeline
        z: 4
    }
    readonly property Item tuningDragHud: overlays.dragHud
    readonly property Item tuningReferencePlayhead: overlays.referencePlayhead
}
