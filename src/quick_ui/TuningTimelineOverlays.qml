import QtQuick
import QtQuick.Controls
import VwaTheme
import "core"

Item {
    id: overlays
    required property var timeline
    readonly property alias lyricInput: lyricInput
    readonly property alias dragHud: tuningDragHud
    readonly property alias referencePlayhead: tuningReferencePlayhead

    anchors.fill: parent

    UiG2Rect {
        id: tuningPitchZoomBar
        visible: overlays.timeline.hasSource && overlays.timeline.plotLeft >= 36 && overlays.timeline.rulerHeight >= 18
        x: 1
        y: 1
        width: Math.max(0, overlays.timeline.plotLeft - 2)
        height: Math.max(0, overlays.timeline.rulerHeight - 2)
        z: 6
        radius: VwaTheme.radiusSm
        fillColor: overlays.timeline.theme.bgRaised
        borderColor: overlays.timeline.theme.lineSubtle
        borderWidth: 1
        Row {
            anchors.fill: parent
            anchors.margins: 1
            spacing: 0
            Repeater {
                model: [
                    { name: "tuningPitchZoomOut", glyph: "\u2212", tip: overlays.timeline.vwaTr("纵向缩小 (Alt+滚轮)"), action: "out" },
                    { name: "tuningPitchZoomReset", glyph: "\u2022", tip: overlays.timeline.vwaTr("重置纵向缩放 (双击琴键)"), action: "reset" },
                    { name: "tuningPitchZoomIn", glyph: "+", tip: overlays.timeline.vwaTr("纵向放大 (Alt+滚轮)"), action: "in" }
                ]
                Rectangle {
                    required property var modelData
                    objectName: modelData.name
                    width: Math.floor(parent.width / 3)
                    height: parent.height
                    radius: overlays.timeline.theme.radiusXs
                    color: zoomBtnMouse.pressed ? overlays.timeline.theme.selected
                        : zoomBtnMouse.containsMouse ? overlays.timeline.theme.hover : "transparent"
                    Accessible.role: Accessible.Button
                    Accessible.name: modelData.tip
                    Text {
                        anchors.centerIn: parent
                        text: modelData.glyph
                        color: overlays.timeline.theme.text
                        opacity: zoomBtnMouse.containsMouse || zoomBtnMouse.pressed ? 1.0 : 0.78
                        font.family: overlays.timeline.theme.uiFont
                        font.pixelSize: Math.max(12, Math.round(13 * overlays.timeline.scale))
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
                                overlays.timeline.zoomPitch(1 / 1.15)
                            else if (modelData.action === "in")
                                overlays.timeline.zoomPitch(1.15)
                            else
                                overlays.timeline.resetPitchZoom()
                        }
                    }
                }
            }
        }
    }

    UiG2Rect {
        id: tuningDragHud
        objectName: "tuningDragHud"
        visible: !!overlays.timeline.noteGesture && !!overlays.timeline.ghostRequest
            && !(overlays.timeline.noteGhost && overlays.timeline.noteGhost.reason)
        readonly property var primaryGhost: (overlays.timeline.noteGhost && overlays.timeline.noteGhost.notes
            && overlays.timeline.noteGhost.notes.length) ? overlays.timeline.noteGhost.notes[0] : null
        x: overlays.timeline.clamp(overlays.timeline.plotLeft + overlays.timeline.dragMouseX + 12,
            overlays.timeline.plotLeft + 6, overlays.timeline.plotRight - width - 6)
        y: overlays.timeline.clamp(overlays.timeline.plotTop + overlays.timeline.dragMouseY - height - 10,
            overlays.timeline.plotTop + 4, overlays.timeline.plotBottom - height - 4)
        z: 4
        radius: VwaTheme.radiusSm
        fillColor: overlays.timeline.theme.surface
        borderWidth: 1
        borderColor: overlays.timeline.theme.accent
        implicitWidth: dragHudText.implicitWidth + Math.round(14 * overlays.timeline.scale)
        implicitHeight: dragHudText.implicitHeight + Math.round(6 * overlays.timeline.scale)
        Text {
            id: dragHudText
            anchors.centerIn: parent
            color: overlays.timeline.theme.text
            font.pixelSize: Math.max(11, Math.round(11 * overlays.timeline.scale))
            font.weight: Font.DemiBold
            font.features: ({"tnum": 1})
            text: {
                const tl = overlays.timeline
                if (!tl.noteGesture || !tl.ghostRequest) return ""
                const orig = tl.noteGesture.note
                const req = tl.ghostRequest
                const semi = req.pitch - orig.pitch
                const g = tuningDragHud.primaryGhost
                const dur = g ? Math.max(0, g.end - g.start) : Math.max(0, orig.end - orig.start)
                let label = tl.pitchName(req.pitch)
                if (semi !== 0) label += " (" + (semi > 0 ? "+" : "") + semi + ")"
                label += " · " + dur.toFixed(2) + "s"
                return label
            }
        }
    }

    Item {
        id: tuningReferencePlayhead
        objectName: "tuningReferencePlayhead"
        visible: overlays.timeline.controller.referencePlaying && isFinite(overlays.timeline.controller.referencePlayhead)
            && px >= overlays.timeline.plotLeft && px <= overlays.timeline.plotRight
        readonly property real px: isFinite(overlays.timeline.controller.referencePlayhead)
            ? Math.round(overlays.timeline.xForTime(overlays.timeline.controller.referencePlayhead)) : -10
        x: px
        y: 0
        width: 1
        height: overlays.timeline.height
        z: 4
        Rectangle { anchors.fill: parent; color: overlays.timeline.theme.accent }
        Rectangle {
            x: -Math.floor(width / 2); y: 0
            width: Math.round(7 * overlays.timeline.scale); height: Math.round(5 * overlays.timeline.scale)
            radius: Math.min(overlays.timeline.theme.radiusXs, height / 2); color: overlays.timeline.theme.accent
        }
    }

    Rectangle {
        visible: !!overlays.timeline.noteGhost && !!overlays.timeline.noteGhost.reason
        x: overlays.timeline.plotLeft + Math.round(6 * overlays.timeline.scale)
        y: overlays.timeline.plotTop + Math.round(6 * overlays.timeline.scale)
        z: 2
        width: Math.max(0, Math.min(overlays.timeline.plotWidth - 12 * overlays.timeline.scale,
            editReason.implicitWidth + 18 * overlays.timeline.scale))
        height: editReason.implicitHeight + 8 * overlays.timeline.scale
        radius: overlays.timeline.theme.radiusXs
        color: overlays.timeline.theme.base
        border.color: overlays.timeline.theme.error
        Text {
            id: editReason
            anchors.centerIn: parent
            width: Math.max(0, parent.width - 12 * overlays.timeline.scale)
            text: (overlays.timeline.noteGhost || {}).reason || ""
            elide: Text.ElideRight
            color: overlays.timeline.theme.error
            font.pixelSize: Math.round(12 * overlays.timeline.scale)
        }
    }

    UiTextField {
        theme: overlays.timeline.theme
        id: lyricInput
        objectName: "tuningInlineLyric"
        visible: !!overlays.timeline.lyricNote
        z: 3
        width: Math.min(overlays.timeline.plotWidth, Math.round(212 * overlays.timeline.scale))
        height: Math.round(31 * overlays.timeline.scale)
        x: visible ? overlays.timeline.clamp(overlays.timeline.xForTime(overlays.timeline.lyricNote.start),
            overlays.timeline.plotLeft, overlays.timeline.plotRight - width) : 0
        y: visible ? overlays.timeline.clamp(overlays.timeline.yForPitch(overlays.timeline.lyricNote.pitch),
            overlays.timeline.plotTop, overlays.timeline.plotBottom - height) : 0
        font.pixelSize: Math.round(13 * overlays.timeline.scale)
        color: overlays.timeline.theme.text
        placeholderTextColor: overlays.timeline.theme.muted
        selectByMouse: true
        selectionColor: overlays.timeline.theme.accent
        selectedTextColor: overlays.timeline.theme.base
        placeholderText: overlays.timeline.vwaTr("音符歌词")
        Accessible.name: placeholderText
        Accessible.description: overlays.timeline.vwaTr("回车保存，Tab 下一字，Shift+Tab 上一字，Esc 取消。")
        background: UiG2Rect {
            radius: VwaTheme.radiusSm
            fillColor: overlays.timeline.theme.surface
            borderColor: overlays.timeline.theme.accent
            borderWidth: 1
        }
        onAccepted: overlays.timeline.finishLyric(1)
        onActiveFocusChanged: {
            const tl = overlays.timeline
            if (activeFocus || !tl.lyricNote)
                return
            const note = tl.lyricNote
            const draft = text
            tl.closeLyric()
            if (!inputMethodComposing && draft !== note.lyric && note.trackId === tl.activeTrack
                    && tl.scoreEditable)
                tl.controller.editNoteLyric(note.id, draft)
        }
        Keys.onPressed: function(event) {
            if (inputMethodComposing)
                return
            if ((event.key === Qt.Key_Tab && event.modifiers === Qt.NoModifier)
                    || event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                overlays.timeline.finishLyric(1)
                event.accepted = true
            } else if (event.key === Qt.Key_Backtab || (event.key === Qt.Key_Tab && event.modifiers === Qt.ShiftModifier)) {
                overlays.timeline.finishLyric(-1)
                event.accepted = true
            } else if (event.key === Qt.Key_Escape) {
                overlays.timeline.closeLyric()
                overlays.timeline.forceActiveFocus(Qt.OtherFocusReason)
                event.accepted = true
            }
        }
    }

    UiScrollBar {
        theme: overlays.timeline.theme
        objectName: "tuningPitchScrollBar"
        x: overlays.timeline.plotRight
        y: overlays.timeline.plotTop
        width: Math.max(1, overlays.timeline.width - x)
        height: overlays.timeline.plotHeight
        orientation: Qt.Vertical
        policy: ScrollBar.AlwaysOn
        size: overlays.timeline.rowsInView / 128
        position: overlays.timeline.pitchOffset / 128
        minimumSize: Math.min(1, Math.round(24 * overlays.timeline.scale) / height)
        enabled: overlays.timeline.hasSource
        Accessible.name: overlays.timeline.vwaTr("音高滚动")
        onPositionChanged: {
            if (pressed) {
                overlays.timeline.controller.deferInteractiveWork()
                overlays.timeline.topRow = overlays.timeline.clamp(position * 128, 0, 128 - overlays.timeline.rowsInView)
            }
        }
    }

    Text {
        x: overlays.timeline.plotLeft
        y: overlays.timeline.plotTop + (overlays.timeline.plotHeight - height) / 2
        width: overlays.timeline.plotWidth
        visible: text.length > 0
        horizontalAlignment: Text.AlignHCenter
        text: overlays.timeline.emptyMessage()
        color: overlays.timeline.theme.muted
        font.pixelSize: Math.round(12 * overlays.timeline.scale)
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
    }

    Rectangle {
        anchors.fill: parent
        color: "transparent"
        border.color: overlays.timeline.theme.accent
        border.width: overlays.timeline.activeFocus ? 1 : 0
    }
}
