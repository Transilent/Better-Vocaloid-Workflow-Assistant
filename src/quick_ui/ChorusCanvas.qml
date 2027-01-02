import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"
import Vwa.AudioGraphs 1.0

ColumnLayout {
    required property Item page
    property alias pitchLane: pitch
    property alias gainLane: dynamics
    property alias strip: viewportStrip

    id: workspace
    spacing: 0
    readonly property int gutter: width < 690 ? 154 : 192
    ChorusTimeline {
        id: overview
        theme: page.theme; controller: page.controller; view: page.view
        customHeaderWidth: workspace.gutter
        Layout.fillWidth: true; Layout.preferredHeight: page.trackHeight
        visible: !page.collapsed
        onTrackSettingsRequested: (id, target) => {
            page.settingsTrack = id
            page.trackSettings.x = Math.min(page.width - page.trackSettings.width - 8, target.mapToItem(page, 0, 0).x)
            page.trackSettings.y = target.mapToItem(page, 0, target.height + 3).y
            page.trackSettings.open()
        }
    }
    Flickable {
        visible: page.collapsed
        Layout.fillWidth: true; Layout.preferredHeight: 32
        contentWidth: trackTags.implicitWidth; clip: true
        Row {
            id: trackTags
            spacing: 4
            Repeater {
                model: page.controller.tracks
                delegate: DawControls.Tool {
                    required property var modelData
                    text: modelData.name; selected: modelData.id === page.view.selected
                    onClicked: page.controller.selectTrack(modelData.id)
                }
            }
        }
    }
    Item {
        objectName: "chorusDetailSplitter"
        Layout.fillWidth: true; Layout.preferredHeight: 6
        Rectangle {
            anchors.centerIn: parent
            width: 42; height: 2; radius: height / 2
            color: divider.hovered ? page.theme.accent : page.theme.line
        }
        HoverHandler { id: divider; cursorShape: Qt.SplitVCursor }
        ToolTip.visible: divider.hovered
        ToolTip.delay: 500
        ToolTip.text: page.t("拖动调整轨道区高度，双击折叠或展开。")
        TapHandler { onDoubleTapped: page.collapsed = !page.collapsed }
        DragHandler {
            id: stretch
            target: null; xAxis.enabled: false
            property real baseHeight: 0
            onActiveChanged: if (active) baseHeight = page.trackHeight
            onActiveTranslationChanged: if (active) {
                page.collapsed = false
                page.trackHeight = Math.max(92, Math.min(workspace.height * .54, baseHeight + activeTranslation.y))
            }
        }
    }

    Rectangle {
        Layout.fillWidth: true; Layout.preferredHeight: 38
        color: page.theme.glassChrome
        RowLayout {
            anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8; spacing: 3
            DawControls.Tool {
                glyph: "undo"; action: page.undoAction
                helpText: page.withKey("撤销", "chorus_undo", ["Ctrl+Z"])
            }
            DawControls.Tool {
                glyph: "redo"; action: page.redoAction
                helpText: page.withKey("重做", "chorus_redo", ["Ctrl+Y"])
            }
            Repeater {
                model: page.currentLayer === 0 ? ["音符", "拆分", "画线"]
                    : page.currentLayer === 1 ? ["移锚点", "加锚点", "局部拉伸"]
                    : ["选区增益", "画力度线", "还原"]
                delegate: DawControls.Tool {
                    required property int index
                    required property string modelData
                    text: page.t(modelData)
                    helpText: page.withKey(modelData, "chorus_tool_" + (index + 1), [String(index + 1)])
                    selected: page.currentLayer === 0 ? (page.view.pitchTool || "note") === ["note","split","draw"][index]
                        : (page.currentLayer === 1 ? page.timingTool : page.gainTool) === index
                    enabled: page.canProcess && page.view.take.role === "vocal"
                    onClicked: page.chooseTool(index)
                }
            }
            DawControls.Tool {
                objectName: "chorusSplitAtPlayhead"
                visible: page.currentLayer === 0
                action: page.splitAction
                helpText: page.t("在当前播放头位置将所选人声音符一分为二。")
            }
            UiDivider { theme: page.theme; vertical: true; Layout.preferredHeight: 18; Layout.leftMargin: 4; Layout.rightMargin: 4 }
            DawControls.Tool {
                leadingGlyph: "target"
                text: page.t("吸附"); trailingGlyph: "chevron_down"
                selected: page.snapDivision > 0
                onClicked: snap.visible ? snap.close() : snap.open()
                UiMenu {
                    id: snap
                    theme: page.theme; y: parent.height + 3
                    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
                    Repeater {
                        model: [4, 8, 16, 0]
                        delegate: UiMenuItem {
                            required property int modelData
                            text: modelData ? "1/" + modelData : page.t("关闭吸附")
                            checked: modelData === page.snapDivision; checkable: true
                            onTriggered: {
                                page.snapDivision = modelData
                                page.controller.setPitchSnap(modelData > 0)
                            }
                        }
                    }
                }
            }
            DawControls.Tool {
                leadingGlyph: "music_note"
                text: page.t("参考 MIDI"); trailingGlyph: "chevron_down"
                selected: page.view.showScoreBackground && !!page.view.score
                onClicked: scoreMenu.visible ? scoreMenu.close() : scoreMenu.open()
                UiMenu {
                    id: scoreMenu
                    theme: page.theme; y: parent.height + 3
                    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
                    UiMenuItem {
                        text: page.t("显示参考谱")
                        enabled: !!page.view.score
                        checkable: true; checked: page.view.showScoreBackground
                        onTriggered: page.controller.setShowScoreBackground(checked)
                    }
                    Repeater {
                        model: page.scoreOptions()
                        delegate: UiMenuItem {
                            required property var modelData
                            text: modelData.label
                            enabled: !!page.view.take.id && !!page.view.score
                            checkable: true; checked: modelData.value === page.view.take.scoreLane
                            onTriggered: page.controller.bindScore(page.view.take.id, modelData.value)
                        }
                    }
                    UiMenuItem { text: page.t("打开参考谱…"); onTriggered: page.scorePicker.open() }
                    UiMenuSeparator {}
                    UiMenuItem {
                        text: page.t("自动对齐参考谱")
                        enabled: !!page.view.score && page.canProcess
                        onTriggered: page.controller.autoAlignScore()
                    }
                    UiMenuItem {
                        text: page.t("按参考谱修音高")
                        enabled: !!page.view.score && page.canProcess
                        onTriggered: page.controller.autoTuneToScore(page.inspectAll ? "all" : "track", "pitch")
                    }
                    UiMenuItem {
                        text: page.t("按参考谱修音高与节奏")
                        enabled: !!page.view.score && page.canProcess
                        onTriggered: page.controller.autoTuneToScore(page.inspectAll ? "all" : "track", "both")
                    }
                }
            }
            DawControls.Tool {
                leadingGlyph: "headphones"
                text: page.t("听 MIDI")
                selected: page.view.midiAudition
                enabled: !!page.view.score
                onClicked: page.controller.setMidiAudition(!page.view.midiAudition)
            }
            Item { Layout.fillWidth: true }
            DawControls.Tool {
                leadingGlyph: "issues"
                font.features: ({"tnum": 1})
                text: page.t("待核对") + " (" + page.issues.length + ")"
                selected: page.issues.length > 0
                selectedTint: page.theme.warning
                helpText: page.withKey("跳到下一处待核对", "chorus_review", ["N"])
                enabled: page.issues.length > 0
                onClicked: page.nextIssue()
            }
        }
    }
    UiDivider { theme: page.theme; Layout.fillWidth: true }
    ChorusPitchLane {
        pageActive: page.pageActive
        id: pitch
        editActions: ({split: page.splitContextAction, merge: page.mergeAction, deleteNotes: page.deleteAction})
        visible: page.currentLayer === 0
        Layout.fillWidth: true; Layout.fillHeight: true
        theme: page.theme; controller: page.controller; view: page.view
        headerWidth: 58
        showPlayhead: true
        enableAudioTransport: true
        transportKeys: page.shortcut("chorus_play", ["Space"])
        externalSnap: page.snapDivision
        transportEnabled: page.shortcutReady && activeFocus
        undoKeys: page.shortcut("chorus_undo", ["Ctrl+Z"])
        redoKeys: page.shortcut("chorus_redo", ["Ctrl+Y"])
        findKeys: page.shortcut("chorus_find", ["Ctrl+F"])
        deleteKeys: page.shortcut("chorus_delete", ["Del", "Backspace"])
        undoEnabled: page.shortcutReady && activeFocus && page.undoAction.enabled
        redoEnabled: page.shortcutReady && activeFocus && page.redoAction.enabled
        deleteEnabled: page.shortcutReady && page.deleteAction.enabled
        escapeEnabled: deleteEnabled
        findEnabled: page.shortcutReady && visible
        onUndoRequested: page.undoAction.trigger()
        onRedoRequested: page.redoAction.trigger()
        onDeleteRequested: page.deleteAction.trigger()
        onTransportRequested: page.playAction.trigger()
        onEscapeRequested: cancelPitchSelection()
    }
    ChorusPairLane {
        visible: page.currentLayer === 1
        Layout.fillWidth: true; Layout.fillHeight: true
        theme: page.theme; controller: page.controller; view: page.view
        headerWidth: 110
        studioTool: page.timingTool
        studioGrid: page.snapDivision
    }
    CoreTimelineCanvas {
        id: dynamics
        objectName: "chorusGainCanvas"
        visible: page.currentLayer === 2
        Layout.fillWidth: true; Layout.fillHeight: true
        timelineTheme: page.theme
        showPlayhead: true; enableAudioTransport: true
        transportKeys: page.shortcut("chorus_play", ["Space"])
        transportEnabled: page.shortcutReady && activeFocus
        renderPianoGrid: false
        timeInset: 58
        timeStart: page.controller.viewFirst
        timeSpan: page.controller.viewSpan
        timeLimit: page.view.last; timeOrigin: page.view.first
        snapDivision: page.snapDivision
        bpm: page.studio.tempo
        playheadTime: page.controller.position
        onTimeViewportRequested: (start, span) => page.controller.viewport(start, span)
        onTransportRequested: page.playAction.trigger()
        readonly property var take: page.view.take
        readonly property var levels: take.id ? page.controller.peaks(take.id) : []
        readonly property var gainRows: page.studio.gainRows
        property var stroke: []
        property real first: 0
        property real last: 0

        function levelAt(y) { return Math.max(-18, Math.min(18, (1 - y / height * 2) * 22)) }
        function plotTime(x, mods) { return snapToGrid(timeAt(x), mods) }

        Item {
            id: gainGraph
            anchors.fill: parent
            Rectangle { anchors.fill: parent; color: page.theme.bgBase }
            PitchTimeGridItem {
                y: dynamics.timeRulerHeight
                width: parent.width; height: parent.height - y
                viewport: [dynamics.timeStart, dynamics.timeSpan, dynamics.timeInset,
                    dynamics.timeRight, dynamics.timeOrigin, dynamics.bpm, dynamics.snapDivision]
                style: [page.theme.gridSub, page.theme.gridBeat, page.theme.gridBar,
                    page.theme.bgRaised, page.theme.lineSubtle, page.theme.muted, page.theme.uiFont, false]
            }
            Rectangle {
                x: Math.max(dynamics.timeInset, dynamics.timePixel(page.view.rangeFirst))
                y: dynamics.timeRulerHeight
                width: Math.max(0, Math.min(gainGraph.width, dynamics.timePixel(page.view.rangeLast)) - x)
                height: Math.max(0, gainGraph.height - y)
                color: page.theme.accent; opacity: .12
            }
            ChorusGainWaveformItem {
                x: dynamics.timeInset
                width: Math.max(0, dynamics.timeRight - x); height: parent.height
                visible: page.pageActive && dynamics.visible
                viewport: [dynamics.timeStart, dynamics.timeSpan]
                ink: page.theme.muted; opacity: .58
                source: visible ? ({peaks: dynamics.levels, duration: dynamics.take.duration,
                    offset: dynamics.take.offset, timing: dynamics.take.timing || []}) : ({})
            }
            ChorusGainCurveItem {
                x: dynamics.timeInset
                width: Math.max(0, dynamics.timeRight - x); height: parent.height
                visible: page.pageActive && dynamics.visible
                viewport: [dynamics.timeStart, dynamics.timeSpan]
                ink: page.theme.accent; strokeInk: dynamics.drawnCurveColor
                source: visible ? ({rows: dynamics.gainRows, stroke: dynamics.stroke}) : ({})
            }
            Repeater {
                model: ["+18 dB", "0 dB", "-18 dB"]
                delegate: Text {
                    required property int index
                    required property string modelData
                    x: 6
                    y: gainGraph.height * [.13, .53, .93][index] - baselineOffset
                    text: modelData; color: page.theme.muted
                    font.family: page.theme.uiFont; font.pixelSize: 12
                }
            }
        }
        MouseArea {
            anchors.fill: parent
            anchors.leftMargin: dynamics.timeInset
            anchors.topMargin: dynamics.timeRulerHeight
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            enabled: page.view.take.role === "vocal" && !page.view.busy
            function sample(x, y, mods) {
                return {time: dynamics.plotTime(x + dynamics.timeInset, mods), db: dynamics.levelAt(y + dynamics.timeRulerHeight)}
            }
            onPressed: mouse => {
                const p = sample(mouse.x, mouse.y, mouse.modifiers)
                dynamics.first = p.time; dynamics.last = p.time
                if (mouse.button === Qt.RightButton) {
                    page.gainEdit.open()
                    return
                }
                if (page.gainTool === 1) dynamics.stroke = [p]
            }
            onPositionChanged: mouse => {
                if (!pressed || !(mouse.buttons & Qt.LeftButton)) return
                const p = sample(mouse.x, mouse.y, mouse.modifiers)
                dynamics.last = p.time
                if (page.gainTool === 1) dynamics.stroke = dynamics.stroke.concat([p])
            }
            onReleased: mouse => {
                if (mouse.button !== Qt.LeftButton) return
                if (page.gainTool === 1) page.controller.drawGain(dynamics.stroke)
                else if (Math.abs(dynamics.last - dynamics.first) > .025) {
                    page.controller.selectRange(Math.min(dynamics.first, dynamics.last), Math.max(dynamics.first, dynamics.last))
                    if (page.gainTool === 2) page.controller.clearStudioGain()
                    else page.gainEdit.open()
                } else page.controller.seek(dynamics.first)
                dynamics.stroke = []
            }
        }
    }
    TimelineViewportStrip {
        id: viewportStrip
        Layout.fillWidth: true
        theme: page.theme
        leadingInset: page.currentLayer === 1 ? 110 : 58
        timelineStart: page.view.first
        timelineDuration: page.view.last - page.view.first
        viewportStart: page.controller.viewFirst
        viewportSpan: page.controller.viewSpan
        playheadPosition: page.controller.position
        onViewportRequested: (start, span) => page.controller.viewport(start, span)
    }
}
