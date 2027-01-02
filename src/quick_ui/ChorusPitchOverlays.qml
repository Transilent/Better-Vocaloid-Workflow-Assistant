import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

Item {
    id: overlays
    required property var lane
    anchors.fill: parent

    function openSearch() {
        noteSearch.visible = true
        noteSearch.forceActiveFocus(Qt.ShortcutFocusReason)
        noteSearch.selectAll()
    }

    function closeSearch() {
        noteSearch.visible = false
        lane.forceActiveFocus(Qt.OtherFocusReason)
    }

    function openPreciseEditor() {
        cents.text = "0"
        startMs.text = "0"
        endMs.text = "0"
        precise.open()
    }

    UiG2Rect {
        id: chorusPitchZoomBar
        visible: overlays.lane.timeInset >= 36 && overlays.lane.timeRulerHeight >= 18
        x: 1
        y: 1
        width: Math.max(0, overlays.lane.timeInset - 2)
        height: Math.max(0, overlays.lane.timeRulerHeight - 2)
        z: 6
        radius: VwaTheme.radiusSm
        fillColor: overlays.lane.theme.bgRaised
        borderColor: overlays.lane.theme.lineSubtle
        borderWidth: 1
        Row {
            anchors.fill: parent
            anchors.margins: 1
            spacing: 0
            Repeater {
                model: [
                    { name: "chorusPitchZoomOut", glyph: "\u2212", tip: overlays.lane.t("纵向缩小 (Alt+滚轮)"), action: "out" },
                    { name: "chorusPitchZoomReset", glyph: "\u2022", tip: overlays.lane.t("重置纵向缩放 (双击琴键)"), action: "reset" },
                    { name: "chorusPitchZoomIn", glyph: "+", tip: overlays.lane.t("纵向放大 (Alt+滚轮)"), action: "in" }
                ]
                Rectangle {
                    required property var modelData
                    objectName: modelData.name
                    width: Math.floor(parent.width / 3)
                    height: parent.height
                    radius: overlays.lane.theme.radiusXs
                    color: chorusZoomMouse.pressed ? overlays.lane.theme.selected
                        : chorusZoomMouse.containsMouse ? overlays.lane.theme.hover : "transparent"
                    Accessible.role: Accessible.Button
                    Accessible.name: modelData.tip
                    Text {
                        anchors.centerIn: parent
                        text: modelData.glyph
                        color: overlays.lane.theme.text
                        opacity: chorusZoomMouse.containsMouse || chorusZoomMouse.pressed ? 1.0 : 0.78
                        font.family: overlays.lane.theme.uiFont
                        font.pixelSize: Math.max(12, Math.round(13 * overlays.lane.theme.scale))
                        font.weight: Font.DemiBold
                    }
                    MouseArea {
                        id: chorusZoomMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        ToolTip.visible: containsMouse && !pressed
                        ToolTip.delay: 500
                        ToolTip.text: modelData.tip
                        onClicked: {
                            const ln = overlays.lane
                            const mid = (ln.lowNote + ln.highNote) / 2
                            if (modelData.action === "out")
                                ln.zoomPitch(1.18, mid)
                            else if (modelData.action === "in")
                                ln.zoomPitch(0.85, mid)
                            else
                                ln.resetPitchRange()
                        }
                    }
                }
            }
        }
    }

    UiTextField {
        theme: overlays.lane.theme
        id: noteSearch
        z: 5
        visible: false
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.margins: 8
        width: Math.min(232, parent.width - 16)
        height: 32
        font.pixelSize: Math.max(12, overlays.lane.theme.fontBody)
        placeholderText: overlays.lane.t("搜索歌词…")
        Keys.onEscapePressed: overlays.lane.closePitchSearch()
        onAccepted: {
            const ln = overlays.lane
            const query = text.trim().toLocaleLowerCase()
            if (!query)
                return
            const matches = (ln.curve.notes || []).filter(note =>
                String(note.lyric || note.text || "").toLocaleLowerCase().includes(query))
            const note = matches.find(item => item.start > ln.controller.position + .001) || matches[0]
            if (note) {
                ln.controller.seek(note.start)
                ln.controller.viewport(note.start - ln.timeSpan * .25, ln.timeSpan)
            }
        }
    }

    UiPopover {
        id: precise
        theme: overlays.lane.theme
        width: Math.round(296 * overlays.lane.theme.scale)
        title: overlays.lane.t("精确调整音符")
        secondaryText: overlays.lane.t("取消")
        primaryText: overlays.lane.t("完成")
        primaryEnabled: cents.acceptableInput && startMs.acceptableInput && endMs.acceptableInput
        onSecondaryTriggered: precise.reject()
        onPrimaryTriggered: precise.accept()
        contentItem: ColumnLayout {
            spacing: 6
            UiTextField {
                id: cents
                Layout.fillWidth: true
                theme: overlays.lane.theme
                placeholderText: overlays.lane.t("音高偏移（音分）")
                Accessible.name: placeholderText
                validator: DoubleValidator { bottom: -1200; top: 1200 }
                onAccepted: if (precise.primaryEnabled) precise.accept()
            }
            UiTextField {
                id: startMs
                Layout.fillWidth: true
                theme: overlays.lane.theme
                placeholderText: overlays.lane.t("起点移动（毫秒）")
                Accessible.name: placeholderText
                validator: DoubleValidator { bottom: -1000; top: 1000 }
                onAccepted: if (precise.primaryEnabled) precise.accept()
            }
            UiTextField {
                id: endMs
                Layout.fillWidth: true
                theme: overlays.lane.theme
                placeholderText: overlays.lane.t("终点移动（毫秒）")
                Accessible.name: placeholderText
                validator: DoubleValidator { bottom: -1000; top: 1000 }
                onAccepted: if (precise.primaryEnabled) precise.accept()
            }
        }
        onAccepted: if (cents.acceptableInput && startMs.acceptableInput && endMs.acceptableInput && overlays.lane.contextNote) {
            const note = overlays.lane.contextNote
            overlays.lane.controller.editStudioNote(note.takeStart, note.takeEnd, note.start, note.end,
                Number(cents.text), Number(startMs.text), Number(endMs.text))
        }
    }

    UiButton {
        objectName: "chorusInspectPitch"
        anchors.centerIn: parent
        z: 6
        theme: overlays.lane.theme
        visible: overlays.lane.view.take?.role === "vocal" && !(overlays.lane.curve.midi || []).length
        enabled: !overlays.lane.view.busy
        text: overlays.lane.t("识别音高并开始修音")
        onClicked: overlays.lane.controller.inspectPitch()
    }

    Text {
        anchors.centerIn: parent
        visible: !overlays.lane.canDraw && !overlays.lane.hasScoreNotes && (overlays.lane.curve.midi || []).length > 0
        color: overlays.lane.theme.muted
        font.pixelSize: Math.round(13 * overlays.lane.theme.scale)
        text: overlays.lane.t("此处没有检测到有声音高。")
    }

    // Track-level wrong-key / transposition advisory banner right inside the piano roll
    UiG2Rect {
        id: trackReviewBanner
        objectName: "chorusTrackReviewBanner"
        readonly property var rev: overlays.lane.curve.trackReview || ({})
        visible: !!rev.reason && !overlays.lane.draggingNote
        x: overlays.lane.headerWidth + 8
        y: 6
        width: Math.min(Math.max(180, overlays.lane.width - overlays.lane.headerWidth - 16), Math.round(520 * overlays.lane.theme.scale))
        implicitHeight: trackReviewCol.implicitHeight + 12
        radius: VwaTheme.radiusSm
        fillColor: overlays.lane.theme.surface
        borderColor: overlays.lane.theme.error
        borderWidth: 1.5
        z: 6
        Column {
            id: trackReviewCol
            anchors.fill: parent
            anchors.margins: 6
            spacing: 4
            Text {
                width: parent.width
                color: overlays.lane.theme.error
                font.pixelSize: Math.max(12, Math.round(11 * overlays.lane.theme.scale))
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
                text: overlays.lane.t("整轨偏调待核对：") + (trackReviewBanner.rev.reason || "")
            }
            Text {
                width: parent.width
                visible: !!(trackReviewBanner.rev.actionHint)
                color: overlays.lane.theme.text
                font.pixelSize: Math.max(12, Math.round(10 * overlays.lane.theme.scale))
                wrapMode: Text.Wrap
                text: overlays.lane.t("建议：") + (trackReviewBanner.rev.actionHint || "")
            }
            Row {
                spacing: 6
                UiButton {
                    theme: overlays.lane.theme
                    implicitHeight: Math.round(24 * overlays.lane.theme.scale)
                    primary: true
                    visible: !!trackReviewBanner.rev.canApply
                    text: overlays.lane.t("一键移调修音")
                    onClicked: overlays.lane.controller.acceptIssueAt(trackReviewBanner.rev.id)
                }
                UiButton {
                    theme: overlays.lane.theme
                    implicitHeight: Math.round(24 * overlays.lane.theme.scale)
                    quiet: true
                    text: overlays.lane.t("忽略提示")
                    onClicked: overlays.lane.controller.keepIssueAt(trackReviewBanner.rev.id)
                }
            }
        }
    }

    // Enriched status pill for hovered vocal note (with review reason & action hint)
    UiG2Rect {
        id: hoverPill
        readonly property var n: overlays.lane.hoveredNote
        readonly property var observations: n && overlays.lane.view.selected
            ? overlays.lane.controller.pitchNoteObservations(overlays.lane.view.selected, n.takeStart, n.takeEnd) : ({})
        readonly property bool isHigh: !!n && (n.reviewSeverity === "high" || n.reviewCategory === "transpose" || !!n.largeShift)
        readonly property bool isMed: !!n && !isHigh && (n.reviewSeverity === "medium" || !!n.matchReview || n.matchIntent === "review")
        visible: !overlays.lane.draggingNote && !!n
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 6
        z: 5
        radius: VwaTheme.radiusSm
        fillColor: overlays.lane.theme.surface
        borderColor: isHigh ? overlays.lane.theme.error : isMed ? overlays.lane.theme.attention : overlays.lane.theme.line
        borderWidth: (isHigh || isMed) ? 1.5 : 1
        implicitWidth: Math.min(Math.max(140, overlays.lane.width - overlays.lane.headerWidth - 20), infoCol.implicitWidth + 16)
        implicitHeight: infoCol.implicitHeight + 10
        Column {
            id: infoCol
            anchors.fill: parent
            anchors.margins: 5
            spacing: 2
            Text {
                id: infoLabel
                width: Math.min(implicitWidth, hoverPill.implicitWidth - 10)
                color: overlays.lane.theme.text
                font.pixelSize: Math.max(12, Math.round(11 * overlays.lane.theme.scale))
                font.weight: (hoverPill.isHigh || hoverPill.isMed) ? Font.DemiBold : Font.Normal
                elide: Text.ElideRight
                text: {
                    const ln = overlays.lane
                    const n = ln.hoveredNote
                    if (!n) return ""
                    let msg = ln.noteName(n.targetMidi)
                    if (Math.abs(n.offsetCents) >= 0.5)
                        msg += "  (" + (n.offsetCents > 0 ? "+" : "") + Math.round(n.offsetCents) + "¢)"
                    if (n.scorePitch >= 0)
                        msg += " · " + ln.t("参考音符") + " " + ln.noteName(n.scorePitch) + (n.scoreLyric ? " " + n.scoreLyric : "")
                    else if (n.matchReason && !n.reviewReason)
                        msg += "  ·  " + ln.t(n.matchReason)
                    return msg
                }
            }
            Text {
                objectName: "chorusPitchEvidence"
                width: Math.min(implicitWidth, Math.round(360 * overlays.lane.theme.scale))
                visible: !!hoverPill.n
                color: overlays.lane.theme.muted
                font.pixelSize: Math.max(12, Math.round(10 * overlays.lane.theme.scale))
                wrapMode: Text.Wrap
                text: {
                    const ln = overlays.lane
                    const n = hoverPill.n
                    if (!n) return ""
                    const info = hoverPill.observations
                    const parts = [ln.t("原唱实唱 {0}").replace("{0}", ln.noteName(n.centerMidi))]
                    if (n.pitchSupport !== undefined && n.pitchSupport < 65)
                        parts.push(ln.t("信号偏弱"))
                    if (info.driftCents !== undefined && info.driftCents !== null && Math.abs(info.driftCents) >= 15)
                        parts.push(ln.t("尾音漂移 {0}¢").replace("{0}", info.driftCents))
                    if (info.vibrato && info.vibrato.rate)
                        parts.push(ln.t("含颤音"))
                    if (n.reattack)
                        parts.push(ln.t("重新起唱"))
                    let msg = parts.join(" · ")
                    if (n.scoreCandidates && n.scoreCandidates.length > 1)
                        msg += "\n" + ln.t("参考候选 {0}").replace("{0}", n.scoreCandidates.map(value => ln.noteName(value)).join(" / "))
                    return msg
                }
            }
            Text {
                width: Math.min(implicitWidth, Math.round(360 * overlays.lane.theme.scale))
                visible: !!(overlays.lane.hoveredNote && overlays.lane.hoveredNote.reviewReason)
                color: hoverPill.isHigh ? overlays.lane.theme.error : overlays.lane.theme.attention
                font.pixelSize: Math.max(12, Math.round(10 * overlays.lane.theme.scale))
                wrapMode: Text.Wrap
                text: overlays.lane.hoveredNote && overlays.lane.hoveredNote.reviewReason
                    ? (overlays.lane.t("原因：") + overlays.lane.t(overlays.lane.hoveredNote.reviewReason)) : ""
            }
            Text {
                width: Math.min(implicitWidth, Math.round(360 * overlays.lane.theme.scale))
                visible: !!(overlays.lane.hoveredNote && overlays.lane.hoveredNote.reviewHint)
                color: overlays.lane.theme.muted
                font.pixelSize: Math.max(12, Math.round(10 * overlays.lane.theme.scale))
                wrapMode: Text.Wrap
                text: overlays.lane.hoveredNote && overlays.lane.hoveredNote.reviewHint
                    ? (overlays.lane.t("建议：") + overlays.lane.t(overlays.lane.hoveredNote.reviewHint)) : ""
            }
        }
    }

    // Live vertical-drag pitch HUD badge
    UiG2Rect {
        visible: overlays.lane.draggingNote
        x: Math.max(overlays.lane.headerWidth + 8,
            Math.min(overlays.lane.width - width - 8, overlays.lane.headerWidth + overlays.lane.dragMouseX + 12))
        y: Math.max(6, Math.min(overlays.lane.height - height - 6, overlays.lane.dragMouseY - height - 8))
        z: 6
        radius: VwaTheme.radiusSm
        fillColor: overlays.lane.theme.surface
        borderWidth: 1
        borderColor: overlays.lane.theme.accent
        implicitWidth: dragLabel.implicitWidth + 16
        implicitHeight: dragLabel.implicitHeight + 8
        Text {
            id: dragLabel
            anchors.centerIn: parent
            color: overlays.lane.theme.text
            font.pixelSize: Math.max(12, Math.round(11 * overlays.lane.theme.scale))
            font.weight: Font.DemiBold
            text: {
                const ln = overlays.lane
                const targetM = ln.dragAnchorMidi + ln.dragDeltaSemitones
                const deltaCents = Math.round(ln.dragDeltaSemitones * 100)
                return ln.noteName(targetM) + "  (" + (deltaCents >= 0 ? "+" : "") + deltaCents + "¢)"
            }
        }
    }
}
