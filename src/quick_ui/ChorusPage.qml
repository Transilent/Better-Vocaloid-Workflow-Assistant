import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Controls as Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"
import Vwa.AudioGraphs 1.0

Rectangle {
    id: page
    objectName: "chorusPage"
    required property QtObject theme
    required property QtObject controller
    property QtObject keyboard: null
    property bool pageActive: true
    function shortcut(action, fallback) { return keyboard?.shortcutKeys[action] || fallback }
    readonly property var view: controller.view
    readonly property var studio: controller.studio
    readonly property var syllables: view.syllableGain || ({})
    readonly property var activeLyric: (view.phrase.local || {}).text ? view.phrase.local : view.phrase.shared || ({})
    readonly property var takes: controller.tracks.filter(row => row.role === "take")
    readonly property bool selectedRange: canProcess && view.take.role === "vocal" && view.rangeLast > view.rangeFirst
    property string lyricLanguage: "zh"
    property string pitchReferenceMode: "contour"
    readonly property bool ready: view.count > 0
    readonly property bool canProcess: view.vocals > 0 && !view.busy
    readonly property var layers: ["pitch", "timing", "gain"]
    readonly property var actions: [t("自动修正音高"), t("自动对齐节奏"), t("自动平衡音量")]
    readonly property var issues: (view.issues || []).filter(row => row.kind === layers[currentLayer])
    readonly property int processTrackCount: inspectAll ? (view.vocals || 0) : (view.take.role === "vocal" ? 1 : 0)
    readonly property var editedTrack: controller.tracks.find(row => row.id === settingsTrack) || ({})
    readonly property bool shortcutReady: {
        const focus = Window.activeFocusItem
        return visible && !(keyboard && keyboard.shortcutRecording) && (!focus || focus.cursorPosition === undefined || focus.selectedText === undefined)
    }
    property int currentLayer: 0
    property int timingTool: 0
    property int gainTool: 0
    property int snapDivision: 16
    property bool applyTiming: true
    property bool applyPitch: true
    property bool applyGain: false
    property bool applyAll: true
    property bool inspectAll: false
    property bool collapsed: false
    property real trackHeight: 175
    property string settingsTrack: ""
    property string importRole: "vocal"
    property bool exportAll: true
    property int pendingIssue: -1
    color: theme.pageBackground ?? theme.bgBase
    clip: true

    function t(text) { return quickTranslation.text(text) }
    function withKey(label, action, fallback) {
        const keys = shortcut(action, fallback)
        return keys.length ? t(label) + " (" + keys.join(" / ") + ")" : t(label)
    }
    function preciseClock(seconds) {
        const ms = Math.max(0, Math.round(seconds * 1000))
        return Math.floor(ms / 60000) + ":" + String(Math.floor(ms / 1000) % 60).padStart(2, "0")
            + "." + String(ms % 1000).padStart(3, "0")
    }
    function openLyrics() {
        lyricText.text = activeLyric.text || ""
        lyricLanguage = activeLyric.language || view.ensembleLanguage || "zh"
        lyricDialog.open()
    }
    function clock(seconds) {
        const t = Math.max(0, seconds)
        return Math.floor(t / 60) + ":" + (t % 60).toFixed(1).padStart(4, "0")
    }
    function pick(role) { importRole = role; audioPicker.open() }
    function setLayer(index) { currentLayer = index; controller.setMode(index === 0 ? "pitch" : "phrase") }
    function runSuite() {
        controller.processStudio([applyTiming ? "timing" : "", applyPitch ? "pitch" : "", applyGain ? "gain" : ""]
            .filter(Boolean), applyAll ? "all" : "track")
    }
    function chooseTool(index) {
        if (currentLayer === 0) controller.setPitchTool(["note", "split", "draw"][index])
        else if (currentLayer === 1) timingTool = index
        else gainTool = index
    }
    function nextIssue() {
        if (!issues.length) {
            if (currentLayer === 0) controller.focusNextReviewNote()
            return
        }
        const found = issues.findIndex(row => row.id === pendingIssue)
        const row = issues[(found + 1) % issues.length]
        pendingIssue = row.id
        controller.focusStudioIssue(row.id)
    }
    function scoreOptions() {
        return [{label: t("不绑定"), value: ""}].concat((view.scoreLanes || []).map(row => ({label: row.name, value: row.id})))
    }

    onReadyChanged: if (ready) Qt.callLater(() => setLayer(currentLayer))
    Component.onCompleted: if (ready) setLayer(currentLayer)

    component Action: UiButton { theme: page.theme; font.pixelSize: 13; explainTruncation: true }
    component Tool: Action { quiet: true; implicitHeight: 30; topPadding: 0; bottomPadding: 0 }
    component Small: Label {
        color: page.theme.muted; font.pixelSize: 12; textFormat: Text.PlainText
        elide: Text.ElideRight
    }
    component Section: UiInspectorSection { theme: page.theme; Layout.fillWidth: true }
    component Amount: UiSlider {
        required property string key
        theme: page.theme; Layout.fillWidth: true; compact: true
        value: page.studio[key]
        helpText: page.t(({pitch:"控制音高向目标音靠近多少。", smooth:"控制长音内缓慢偏移的修正量，0% 保留原漂移。",
            timing:"控制录音向参考拍点靠近多少。", gainTarget:"选择希望人声靠近的响度。",
            gainSmooth:"让响度改变自然衔接。"})[key] || fieldLabel)
        onMoved: page.controller.setStudioAmount(key, value)
    }

    // Keep multi-sequence bindings in Shortcut and share commands with the lanes.
    Controls.Action {
        id: undoAction
        text: page.t("撤销")
        enabled: !!page.view.undo && !page.view.busy
        onTriggered: page.controller.undo()
    }
    Controls.Action {
        id: redoAction
        text: page.t("重做")
        enabled: !!page.view.redo && !page.view.busy
        onTriggered: page.controller.redo()
    }
    Controls.Action {
        id: playAction
        text: page.t("播放 / 暂停")
        enabled: page.ready
        onTriggered: page.controller.togglePlay()
    }
    Controls.Action {
        id: deleteAction
        text: page.t("还原所选音符 (Del)")
        enabled: page.view.selectedNoteCount > 0 && page.view.take.role === "vocal" && !page.view.busy
        onTriggered: page.controller.resetPitchNotes([], false)
    }
    Controls.Action {
        id: splitAction
        text: page.t("播放头拆分")
        enabled: page.canProcess && page.controller.canSplitAtPlayhead
        onTriggered: page.controller.splitSelectedNoteAtPlayhead()
    }
    Controls.Action {
        id: splitContextAction
        text: page.t("在此处拆分音符")
        enabled: !!pitch.contextNote && page.view.take.role === "vocal" && !page.view.busy
        onTriggered: page.controller.splitPitchNote(pitch.contextNote.takeStart, pitch.contextNote.takeEnd, pitch.contextTime)
    }
    Controls.Action {
        id: mergeAction
        text: page.t("合并所选音符 (M)")
        enabled: !!page.view.canMergeNotes && page.view.take.role === "vocal" && !page.view.busy
        onTriggered: page.controller.mergePitchNotes([])
    }

    Shortcut { sequences: page.shortcut("chorus_pitch", ["Alt+Q"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady; onActivated: page.setLayer(0) }
    Shortcut { sequences: page.shortcut("chorus_timing", ["Alt+W"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady; onActivated: page.setLayer(1) }
    Shortcut { sequences: page.shortcut("chorus_gain", ["Alt+E"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady; onActivated: page.setLayer(2) }
    Shortcut { sequences: page.shortcut("chorus_export", ["Ctrl+E"]); enabled: !VwaTheme.hasActiveModal && page.visible && page.canProcess; onActivated: exportOptions.open() }
    Shortcut { sequences: page.shortcut("chorus_save", ["Ctrl+S"]); enabled: !VwaTheme.hasActiveModal && page.visible && page.ready; onActivated: page.view.path ? page.controller.saveProject() : projectSave.open() }
    Shortcut { sequences: page.shortcut("chorus_tool_1", ["1"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready; onActivated: page.chooseTool(0) }
    Shortcut { sequences: page.shortcut("chorus_tool_2", ["2"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready; onActivated: page.chooseTool(1) }
    Shortcut { sequences: page.shortcut("chorus_tool_3", ["3"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready; onActivated: page.chooseTool(2) }
    Shortcut { sequences: page.shortcut("chorus_review", ["N"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready; onActivated: page.nextIssue() }
    Shortcut { sequences: page.shortcut("chorus_loop", ["L"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready; onActivated: page.controller.setLoop(!page.view.loop) }
    Shortcut { sequences: page.shortcut("chorus_follow", ["F"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready; onActivated: page.controller.setFollowPlayhead(!page.view.followPlayhead) }
    Shortcut { sequences: page.shortcut("chorus_play", ["Space"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && playAction.enabled && (!pitch.visible || !pitch.activeFocus) && (!dynamics.visible || !dynamics.activeFocus); onActivated: playAction.trigger() }
    Shortcut {
        sequence: "Home"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready && !viewportStrip.activeFocus
        onActivated: page.controller.seek(page.view.first)
    }
    Shortcut { sequences: page.shortcut("chorus_undo", ["Ctrl+Z"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && undoAction.enabled && !pitch.activeFocus; onActivated: undoAction.trigger() }
    Shortcut { sequences: page.shortcut("chorus_redo", ["Ctrl+Y", "Ctrl+Shift+Z"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && redoAction.enabled && !pitch.activeFocus; onActivated: redoAction.trigger() }
    Shortcut {
        sequence: "Ctrl+A"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready && page.currentLayer === 0 && page.view.take.role === "vocal"
        onActivated: pitch.selectAllVocalNotes()
    }
    Shortcut {
        sequence: "Up"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready && page.currentLayer === 0 && page.view.selectedNoteCount > 0 && page.view.take.role === "vocal"
        onActivated: pitch.nudgeSelectedPitch(100)
    }
    Shortcut {
        sequence: "Down"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready && page.currentLayer === 0 && page.view.selectedNoteCount > 0 && page.view.take.role === "vocal"
        onActivated: pitch.nudgeSelectedPitch(-100)
    }
    Shortcut {
        sequence: "Ctrl+Up"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready && page.currentLayer === 0 && page.view.selectedNoteCount > 0 && page.view.take.role === "vocal"
        onActivated: pitch.nudgeSelectedPitch(1200)
    }
    Shortcut {
        sequence: "Ctrl+Down"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready && page.currentLayer === 0 && page.view.selectedNoteCount > 0 && page.view.take.role === "vocal"
        onActivated: pitch.nudgeSelectedPitch(-1200)
    }
    Shortcut {
        sequence: "Alt+Up"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready && page.currentLayer === 0 && page.view.selectedNoteCount > 0 && page.view.take.role === "vocal"
        onActivated: pitch.nudgeSelectedPitch(10)
    }
    Shortcut {
        sequence: "Alt+Down"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.ready && page.currentLayer === 0 && page.view.selectedNoteCount > 0 && page.view.take.role === "vocal"
        onActivated: pitch.nudgeSelectedPitch(-10)
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Rectangle {
            Layout.fillWidth: true; Layout.preferredHeight: 46
            color: page.theme.glassChrome
            Rectangle {
                visible: page.theme.glassEnabled
                anchors.fill: parent
                gradient: Gradient {
                    GradientStop { position: 0.0; color: page.theme.glassSheenTop }
                    GradientStop { position: 1.0; color: "transparent" }
                }
            }
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10
                spacing: 7
                UiSegmentedControl {
                    objectName: "chorusLayerTabs"
                    theme: page.theme
                    labels: [page.t("音高"), page.t("节奏"), page.t("力度")]
                    currentIndex: page.currentLayer
                    onActivated: index => page.setLayer(index)
                }
                Action {
                    leadingGlyph: "plus"; trailingGlyph: "chevron_down"
                    text: page.t("导入")
                    enabled: !page.view.busy
                    onClicked: imports.open()
                    UiMenu {
                        id: imports
                        theme: page.theme; y: parent.height + 4
                        UiMenuItem { text: page.t("导入人声干声 WAV…"); onTriggered: page.pick("vocal") }
                        UiMenuItem { text: page.t("导入备选录音…"); onTriggered: page.pick("take") }
                        UiMenuItem { text: page.t("导入伴奏参考…"); onTriggered: page.pick("backing") }
                        UiMenuItem { text: page.t("导入参考 MIDI / 虚拟歌手工程…"); onTriggered: scorePicker.open() }
                        UiMenuItem { text: page.t("从当前歌曲准备产物带入"); onTriggered: preparedImportLoader.ensure().showPlan(page.controller.previewPreparedSong()) }
                        UiMenuSeparator {}
                        UiMenuItem { text: page.t("打开修音工程…"); onTriggered: projectOpen.open() }
                        UiMenuItem { text: page.t("保存修音工程…"); enabled: page.ready; onTriggered: projectSave.open() }
                    }
                }
                RowLayout {
                    spacing: 2
                    Action {
                        leadingGlyph: "sparkles"
                        text: page.t("一键全套处理")
                        enabled: page.canProcess && (page.applyTiming || page.applyPitch || page.applyGain)
                        onClicked: page.runSuite()
                    }
                    Tool {
                        glyph: "chevron_down"; text: page.t("选择处理项目和范围")
                        enabled: page.canProcess
                        onClicked: scope.visible ? scope.close() : scope.open()
                        Popup {
                            id: scope
                            y: parent.height + 4; width: 264; padding: 12
                            focus: true
                            closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
                            background: UiCard { theme: page.theme }
                            contentItem: ColumnLayout {
                                spacing: 6
                                UiCheckBox { theme: page.theme; text: page.actions[1]; checked: page.applyTiming; onToggled: page.applyTiming = checked }
                                UiCheckBox { theme: page.theme; text: page.actions[0]; checked: page.applyPitch; onToggled: page.applyPitch = checked }
                                UiCheckBox { theme: page.theme; text: page.actions[2]; checked: page.applyGain; onToggled: page.applyGain = checked }
                                UiDivider { theme: page.theme; Layout.fillWidth: true }
                                UiSegmentedControl {
                                    theme: page.theme; Layout.fillWidth: true
                                    labels: [page.t("仅当前轨"), page.t("全部人声轨")]
                                    currentIndex: page.applyAll ? 1 : 0
                                    onActivated: index => page.applyAll = index === 1
                                }
                            }
                        }
                    }
                }
                Item { Layout.fillWidth: true }
                Tool {
                    objectName: "chorusOpenExport"
                    visible: !!page.view.export
                    glyph: "folder"
                    text: page.t("打开导出目录")
                    onClicked: page.controller.openExport()
                }
                Action {
                    objectName: "chorusSendMixdown"
                    text: page.t("送入混音"); trailingGlyph: "arrow_right"
                    enabled: page.studio.enabledVocals > 0 && !page.view.busy
                    onClicked: page.controller.sendStudioMix()
                }
                Action {
                    objectName: "chorusExport"
                    leadingGlyph: "export_file"
                    text: page.t("导出修后分轨 WAV"); primary: true
                    enabled: page.canProcess
                    helpText: page.withKey("导出修后分轨 WAV", "chorus_export", ["Ctrl+E"])
                    onClicked: exportOptions.open()
                }
            }
        }
        UiDivider { theme: page.theme; Layout.fillWidth: true }
        Item {
            Layout.fillWidth: true; Layout.fillHeight: true
            visible: !page.ready
            Rectangle {
                anchors.centerIn: parent
                width: Math.min(480, parent.width - 32)
                height: chorusEmptyState.implicitHeight + 36
                radius: page.theme.radiusLg
                color: emptyDrop.containsDrag ? page.theme.glassSelected
                    : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgSurface)
                border.width: emptyDrop.containsDrag ? 1.5 : 1
                border.color: emptyDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
                Rectangle {
                    visible: page.theme.glassEnabled
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                    height: 1; color: page.theme.glassSpecular
                }
                UiEmptyState {
                    id: chorusEmptyState
                    anchors.centerIn: parent
                    width: parent.width - 28
                    theme: page.theme; glyph: "nav_chorus"
                    title: page.t("先放入一条真人人声干声")
                    detail: page.t("可一次放入多条干声 WAV，或从当前歌曲带入分离好的分轨。若要编辑 SynthV / VOCALOID 工程，请前往左侧「校对与快速调教」。")
                    actionText: page.t("导入人声干声 WAV…")
                    onTriggered: page.pick("vocal")
                }
            }
            DropArea {
                id: emptyDrop
                anchors.fill: parent
                onDropped: drop => { if (drop.hasUrls) page.controller.importAudio("vocal", drop.urls) }
            }
        }

        RowLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; spacing: 0
            visible: page.ready
            ColumnLayout {
                id: workspace
                Layout.fillWidth: true; Layout.fillHeight: true; spacing: 0
                readonly property int gutter: width < 690 ? 154 : 192
                ChorusTimeline {
                    id: overview
                    theme: page.theme; controller: page.controller; view: page.view
                    customHeaderWidth: workspace.gutter
                    Layout.fillWidth: true; Layout.preferredHeight: page.trackHeight
                    visible: !page.collapsed
                    onTrackSettingsRequested: (id, target) => {
                        page.settingsTrack = id
                        trackSettings.x = Math.min(page.width - trackSettings.width - 8, target.mapToItem(page, 0, 0).x)
                        trackSettings.y = target.mapToItem(page, 0, target.height + 3).y
                        trackSettings.open()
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
                            delegate: Tool {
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
                        width: 42; height: 2; radius: 1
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
                        Tool {
                            glyph: "undo"; action: undoAction
                            helpText: page.withKey("撤销", "chorus_undo", ["Ctrl+Z"])
                        }
                        Tool {
                            glyph: "redo"; action: redoAction
                            helpText: page.withKey("重做", "chorus_redo", ["Ctrl+Y"])
                        }
                        Repeater {
                            model: page.currentLayer === 0 ? ["音符", "拆分", "画线"]
                                : page.currentLayer === 1 ? ["移锚点", "加锚点", "局部拉伸"]
                                : ["选区增益", "画力度线", "还原"]
                            delegate: Tool {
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
                        Tool {
                            objectName: "chorusSplitAtPlayhead"
                            visible: page.currentLayer === 0
                            action: splitAction
                            helpText: page.t("在当前播放头位置将所选人声音符一分为二。")
                        }
                        UiDivider { theme: page.theme; vertical: true; Layout.preferredHeight: 18; Layout.leftMargin: 4; Layout.rightMargin: 4 }
                        Tool {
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
                        Tool {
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
                                UiMenuItem { text: page.t("打开参考谱…"); onTriggered: scorePicker.open() }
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
                        Tool {
                            leadingGlyph: "headphones"
                            text: page.t("听 MIDI")
                            selected: page.view.midiAudition
                            enabled: !!page.view.score
                            onClicked: page.controller.setMidiAudition(!page.view.midiAudition)
                        }
                        Item { Layout.fillWidth: true }
                        Tool {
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
                    editActions: ({split: splitContextAction, merge: mergeAction, deleteNotes: deleteAction})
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
                    undoEnabled: page.shortcutReady && activeFocus && undoAction.enabled
                    redoEnabled: page.shortcutReady && activeFocus && redoAction.enabled
                    deleteEnabled: page.shortcutReady && deleteAction.enabled
                    escapeEnabled: deleteEnabled
                    findEnabled: page.shortcutReady && visible
                    onUndoRequested: undoAction.trigger()
                    onRedoRequested: redoAction.trigger()
                    onDeleteRequested: deleteAction.trigger()
                    onTransportRequested: playAction.trigger()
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
                    onTransportRequested: playAction.trigger()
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
                                gainEdit.open()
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
                                else gainEdit.open()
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

            UiDivider { theme: page.theme; vertical: true; Layout.fillHeight: true }
            ColumnLayout {
                objectName: "chorusInspector"
                Layout.preferredWidth: page.width < 760 ? 220 : 276
                Layout.minimumWidth: Layout.preferredWidth; Layout.maximumWidth: Layout.preferredWidth
                Layout.fillHeight: true; spacing: 0
                ScrollView {
                    id: sidebar
                    Layout.fillWidth: true; Layout.fillHeight: true
                    contentWidth: availableWidth
                    clip: true
                    background: Rectangle { color: page.theme.glassChrome }
                    ColumnLayout {
                        width: sidebar.availableWidth
                        spacing: 5
                        Section {
                            title: [page.t("音高修正"), page.t("节奏对齐"), page.t("力度均衡")][page.currentLayer]
                            UiSegmentedControl {
                                theme: page.theme; Layout.fillWidth: true
                                labels: [page.t("本轨"), page.t("全组")]
                                currentIndex: page.inspectAll ? 1 : 0
                                onActivated: index => page.inspectAll = index === 1
                            }
                            Amount {
                                visible: page.currentLayer === 0
                                key: "pitch"; fieldLabel: page.t("修正力度")
                                from: 0; to: 100; stepSize: 1; resetValue: 88
                                valueText: Math.round(value) + "%"
                            }
                            Amount {
                                visible: page.currentLayer === 0
                                key: "smooth"; fieldLabel: page.t("长音稳音")
                                from: 0; to: 100; stepSize: 1; resetValue: 50
                                valueText: Math.round(value) + "%"
                            }
                            Amount {
                                visible: page.currentLayer === 1
                                key: "timing"; fieldLabel: page.t("对齐紧度")
                                from: 0; to: 100; stepSize: 1; resetValue: 100
                                valueText: Math.round(value) + "%"
                            }
                            Amount {
                                visible: page.currentLayer === 2
                                key: "gainTarget"; fieldLabel: page.t("目标音量")
                                from: -30; to: -12; stepSize: 1; resetValue: -18
                                valueText: Math.round(value) + " dB"
                            }
                            Amount {
                                visible: page.currentLayer === 2
                                key: "gainSmooth"; fieldLabel: page.t("平滑过渡")
                                from: 10; to: 120; stepSize: 1; resetValue: 45
                                valueText: Math.round(value) + " ms"
                            }
                            Action {
                                Layout.fillWidth: true
                                visible: page.currentLayer < 2
                                leadingGlyph: "refresh"
                                text: page.t("还原选区")
                                enabled: page.selectedRange
                                onClicked: page.controller.clearSelectionEdits(page.layers[page.currentLayer])
                            }
                            Action {
                                objectName: "chorusApplyLayer"
                                Layout.fillWidth: true
                                primary: true
                                leadingGlyph: "sparkles"
                                text: page.actions[page.currentLayer]
                                enabled: page.canProcess && (page.inspectAll || page.view.take.role === "vocal")
                                onClicked: page.controller.processStudio([page.layers[page.currentLayer]], page.inspectAll ? "all" : "track")
                            }
                            Small {
                                objectName: "chorusProcessScope"
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                visible: page.processTrackCount > 0
                                text: page.t("整曲 · {0} 条人声 · {1}–{2}").replace("{0}", page.processTrackCount)
                                    .replace("{1}", page.clock(0)).replace("{2}", page.clock(page.view.last - page.view.first))
                            }
                            Small {
                                objectName: "chorusProcessReference"
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                visible: page.processTrackCount > 0
                                text: page.currentLayer === 2 ? page.t("以当前人声电平和均衡目标为依据。")
                                    : page.currentLayer === 0 ? (page.view.score
                                        ? page.t("优先匹配参考谱 {0}；无匹配谱轨时根据实唱音高修正。").replace("{0}", page.view.score)
                                        : page.t("根据实唱音高修正。"))
                                    : page.view.timingRefMode === "midi" ? page.t("节奏参考 {0}").replace("{0}", page.view.score)
                                    : page.view.timingRefMode === "ensemble" ? page.t("以同组人声的中位时序对齐。")
                                    : page.inspectAll ? page.t("按各轨绑定的参考人声或主唱对齐。")
                                    : page.studio.timingReferenceName ? page.t("节奏参考 {0}").replace("{0}", page.studio.timingReferenceName)
                                    : page.t("此轨没有可用的节奏参考。可先选择参考人声或导入参考谱。")
                            }
                            Small {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                visible: page.issues.length > 0
                                text: page.issues.length ? page.t(page.issues[0].reason) : ""
                                color: page.theme.warning
                            }
                        }
                        Section {
                            objectName: "chorusScoreSection"
                            visible: !!page.view.score && page.currentLayer < 2
                            title: page.t("参考谱对齐与对谱修音")
                            Small {
                                Layout.fillWidth: true
                                text: page.view.score || ""
                            }
                            UiSlider {
                                objectName: "chorusScoreOffset"
                                theme: page.theme; Layout.fillWidth: true; compact: true
                                fieldLabel: page.t("参考谱偏移")
                                from: -2000; to: 2000; stepSize: 10; resetValue: 0
                                value: Math.round((page.view.scoreOffset || 0) * 1000)
                                valueText: (value >= 0 ? "+" : "") + Math.round(value) + " ms"
                                enabled: !page.view.busy
                                helpText: page.t("微调参考谱与人声的时间偏移。")
                                onMoved: page.controller.offsetScore(value / 1000.0)
                            }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 6
                                Action {
                                    objectName: "chorusAutoAlignScore"
                                    Layout.fillWidth: true
                                    leadingGlyph: "align_tracks"
                                    text: page.t("自动对齐")
                                    enabled: page.canProcess
                                    onClicked: page.controller.autoAlignScore()
                                }
                                Action {
                                    objectName: "chorusAutoTuneScore"
                                    Layout.fillWidth: true
                                    leadingGlyph: "pitch_curve"
                                    text: page.t("对谱修音")
                                    enabled: page.canProcess
                                    onClicked: page.controller.autoTuneToScore(page.inspectAll ? "all" : "track", page.currentLayer === 1 ? "timing" : "pitch")
                                }
                            }
                        }
                        Section {
                            visible: page.currentLayer === 0
                            title: page.t("借用参考音高")
                            UiComboBox {
                                theme: page.theme; Layout.fillWidth: true
                                fieldLabel: page.t("选区参考人声")
                                model: [{label: page.t("使用本轨默认参考"), value: ""}].concat(
                                    page.controller.tracks.filter(row => row.id !== page.view.selected
                                        && (row.role === "vocal" || row.role === "guide"))
                                        .map(row => ({label: row.name, value: row.id})))
                                currentIndex: Math.max(0, indexOfValue(page.view.phrase.ref || ""))
                                enabled: page.selectedRange
                                onActivated: page.controller.phraseReference(currentValue)
                            }
                            UiComboBox {
                                theme: page.theme; Layout.fillWidth: true
                                objectName: "chorusReferencePitchMode"
                                fieldLabel: page.t("借用方式")
                                model: [{label: page.t("保留本声部音区借起伏"), value: "contour"},
                                        {label: page.t("贴合参考绝对音高"), value: "absolute"}]
                                currentIndex: page.pitchReferenceMode === "absolute" ? 1 : 0
                                onActivated: page.pitchReferenceMode = currentValue
                                ToolTip.text: currentValue === "absolute"
                                    ? page.t("把音高贴向参考实际唱出的音，适合检查同声部录音。")
                                    : page.t("借用参考的起伏和转折，保留本声部原来的音区。")
                            }
                            Action {
                                Layout.fillWidth: true
                                leadingGlyph: "pitch_curve"
                                text: page.t("应用参考音高")
                                enabled: page.selectedRange && !!page.view.reference.id
                                    && page.view.reference.id !== page.view.selected
                                onClicked: page.controller.followReference(page.pitchReferenceMode, page.studio.pitch)
                            }
                        }
                        Section {
                            visible: page.currentLayer === 1
                            title: page.t("节奏对齐微调")
                            UiComboBox {
                                objectName: "chorusTimingRefMode"
                                theme: page.theme; Layout.fillWidth: true
                                fieldLabel: page.t("节奏对齐参考")
                                model: [
                                    {label: page.t("自动选择"), value: ""},
                                    {label: page.t("对照参考谱"), value: "midi"},
                                    {label: page.t("对照主唱"), value: "lead"},
                                    {label: page.t("合唱中位"), value: "ensemble"},
                                ]
                                currentIndex: Math.max(0, indexOfValue(page.studio.timingChoice || ""))
                                enabled: !page.view.busy
                                onActivated: page.controller.setTimingRefMode(currentValue)
                            }
                            Action {
                                Layout.fillWidth: true
                                leadingGlyph: "plus"
                                text: page.t("在播放头加锚点")
                                helpText: page.t("把播放头移到选区内再添加。在波形上拖动锚点可微调该处时间。")
                                enabled: page.selectedRange && page.controller.position > page.view.rangeFirst + .015
                                    && page.controller.position < page.view.rangeLast - .015
                                onClicked: page.controller.addTimeAnchor(page.controller.position)
                            }
                            Action {
                                Layout.fillWidth: true
                                leadingGlyph: "check"
                                text: page.t("接受这句对齐建议")
                                enabled: page.selectedRange && page.view.canApplyTiming
                                onClicked: page.controller.acceptPhraseTiming()
                            }
                        }
                        Section {
                            objectName: "chorusAudioCleanupSection"
                            title: page.t("干声去爆音与喷麦")
                            expanded: false
                            Small {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                visible: !page.selectedRange
                                text: page.t("在波形上拖选出现爆音或喷麦的片段后即可局部修复。")
                            }
                            UiComboBox {
                                objectName: "chorusSourceRepair"
                                theme: page.theme; Layout.fillWidth: true
                                fieldLabel: page.t("去爆音与喷麦")
                                model: [{label: page.t("选择处理方式"), value: ""},
                                        {label: page.t("修复爆音破音（去削波）"), value: "declip"},
                                        {label: page.t("消除喷麦噗声"), value: "depop"},
                                        {label: page.t("撤销此处修复"), value: "clear"}]
                                currentIndex: 0
                                enabled: page.selectedRange
                                onActivated: {
                                    var picked = currentValue;
                                    currentIndex = 0;
                                    if (picked) page.controller.repairSelection(picked);
                                }
                            }
                        }
                        Section {
                            objectName: "chorusTakeCompSection"
                            title: page.t("选区拼轨（备选录音）")
                            expanded: page.takes.length > 0 || !!page.view.comp
                            UiComboBox {
                                theme: page.theme; Layout.fillWidth: true
                                fieldLabel: page.t("替换选区录音")
                                model: [{label: page.t("使用原录音"), value: ""}].concat(
                                    page.takes.map(row => ({label: row.name, value: row.id})))
                                enabled: page.selectedRange && (!!page.takes.length || !!page.view.comp)
                                currentIndex: Math.max(0, indexOfValue(page.view.comp || ""))
                                onActivated: page.controller.chooseTake(currentValue)
                            }
                            Tool {
                                text: page.t("导入备选录音…"); leadingGlyph: "plus"
                                enabled: !page.view.busy
                                onClicked: page.pick("take")
                            }
                            Action {
                                objectName: "chorusFindTakes"
                                Layout.fillWidth: true
                                text: page.t("智能匹配备选录音")
                                enabled: page.selectedRange && page.takes.length > 0
                                onClicked: page.controller.findTakes()
                            }
                            Small {
                                visible: !!(page.view.takePlans || []).length
                                Layout.fillWidth: true
                                text: page.t("应用候选并重置该段音高")
                                wrapMode: Text.Wrap; elide: Text.ElideNone
                            }
                            UiComboBox {
                                objectName: "chorusTakePlans"
                                theme: page.theme; Layout.fillWidth: true
                                visible: !!(page.view.takePlans || []).length
                                fieldLabel: page.t("应用候选并重置该段音高")
                                model: [{label: page.t("选择候选录音"), value: -1}].concat(
                                    (page.view.takePlans || []).map((row, i) => ({
                                        label: row.name + " · " + Math.round(row.similarity * 100) + "%"
                                               + (row.review ? " · " + page.t("需复听") : ""),
                                        value: i
                                    })))
                                currentIndex: 0
                                enabled: page.selectedRange
                                onActivated: {
                                    var picked = currentValue;
                                    currentIndex = 0;
                                    if (picked >= 0) page.controller.applyTakePlan(picked);
                                }
                            }
                        }
                        Section {
                            visible: page.currentLayer !== 0
                            title: page.t("选区歌词")
                            UiComboBox {
                                objectName: "chorusEnsembleLanguage"
                                theme: page.theme; Layout.fillWidth: true
                                fieldLabel: page.t("合唱语言")
                                model: [
                                    {label: page.t("自动"), value: ""},
                                    {label: page.t("普通话"), value: "zh"},
                                    {label: page.t("日语"), value: "ja"},
                                    {label: page.t("英语"), value: "en"},
                                ]
                                currentIndex: Math.max(0, indexOfValue(page.view.ensembleLanguage || ""))
                                enabled: !page.view.busy
                                onActivated: page.controller.setEnsembleLanguage(currentValue)
                            }
                            Small {
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                text: page.activeLyric.text || page.t("先选一段人声，再识别或填写歌词。")
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                Tool {
                                    leadingGlyph: "sparkles"
                                    text: page.t("识别这句")
                                    enabled: page.selectedRange && !page.activeLyric.confirmed
                                    helpText: page.t("按歌词语言识别选区，识别完成后可核对文字。")
                                    onClicked: page.controller.recognizeLyrics(page.activeLyric.language || page.view.ensembleLanguage || "zh", false)
                                }
                                Tool {
                                    leadingGlyph: "lyrics"
                                    text: page.t("核对歌词")
                                    enabled: page.selectedRange
                                    onClicked: page.openLyrics()
                                }
                            }
                        }
                        Section {
                            objectName: "chorusSyllables"
                            visible: page.currentLayer === 2
                            title: page.t("逐字调音量")
                            Action {
                                Layout.fillWidth: true
                                leadingGlyph: "dynamics"
                                text: page.t("分析这句各字的音量")
                                enabled: page.selectedRange && !!page.syllables.ready
                                helpText: page.t("按已确认的歌词逐字测量并给出音量建议。")
                                onClicked: page.controller.analyzeGain()
                            }
                            Small {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                visible: !(page.selectedRange && !!page.syllables.ready)
                                text: !page.selectedRange
                                    ? page.t("请先在上方波形拖选一句人声。")
                                    : page.t("请先在上方「选区歌词」识别并确认这句歌词。")
                            }
                            Repeater {
                                model: (page.syllables.rows || []).length
                                delegate: RowLayout {
                                    id: syllable
                                    required property int index
                                    readonly property var entry: (page.syllables.rows || [])[index] || ({})
                                    Layout.fillWidth: true; spacing: 6
                                    Tool {
                                        Layout.preferredWidth: 53
                                        text: syllable.entry.label || ""
                                        helpText: page.t("实测") + " " + Number(syllable.entry.level).toFixed(1)
                                            + " dBFS · " + page.preciseClock(syllable.entry.time || 0)
                                        onClicked: {
                                            page.controller.seek(syllable.entry.time)
                                            if (!page.view.playing) page.controller.togglePlay()
                                        }
                                    }
                                    UiSlider {
                                        theme: page.theme; Layout.fillWidth: true; compact: true
                                        from: 0; to: Math.max(.01, syllable.entry.limit || 0)
                                        enabled: !page.view.busy && !!syllable.entry.limit
                                        stepSize: .1; resetValue: 0; value: syllable.entry.db || 0
                                        valueText: "+" + value.toFixed(1) + " dB"
                                        helpText: page.t("仅调节这个音节的增益。")
                                        onMoved: page.controller.setSyllableGain(syllable.index, value)
                                    }
                                }
                            }
                            Flow {
                                Layout.fillWidth: true; Layout.preferredHeight: implicitHeight
                                visible: !!(page.syllables.rows || []).length
                                spacing: 4
                                Tool { text: page.t("听当前"); selected: page.syllables.audition === "current"; onClicked: page.controller.auditionGain("current") }
                                Tool { text: page.t("听建议"); selected: page.syllables.audition === "suggested"; onClicked: page.controller.auditionGain("suggested") }
                                Tool {
                                    text: page.t("退出对比"); visible: !!page.syllables.audition
                                    onClicked: page.controller.stopGainAudition()
                                }
                                Tool { text: page.t("应用增益"); enabled: !page.view.busy; onClicked: page.controller.applySyllableGain() }
                            }
                            Tool {
                                visible: page.syllables.applied > 0
                                leadingGlyph: "eraser"
                                text: page.t("清除这句逐字增益")
                                enabled: !page.view.busy
                                onClicked: page.controller.clearSyllableGain()
                            }
                        }
                        Section {
                            title: page.t("待核对清单") + " (" + page.issues.length + ")"
                            Small {
                                Layout.fillWidth: true
                                visible: !page.issues.length
                                text: page.t("这层暂时没有待核对的片段。")
                            }
                            Repeater {
                                model: page.issues
                                delegate: UiCard {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    implicitHeight: issueContent.implicitHeight + 14
                                    theme: page.theme; highlighted: modelData.id === page.view.issue
                                    ColumnLayout {
                                        id: issueContent
                                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                        anchors.margins: 7; spacing: 4
                                        Small {
                                            Layout.fillWidth: true
                                            text: page.clock(modelData.time) + " · " + page.t(
                                                modelData.kind === "timing" ? "拍点偏离" : modelData.category === "transpose"
                                                || modelData.category === "large_shift" ? "偏调明显" : "音准待核对")
                                        }
                                        Small { Layout.fillWidth: true; text: modelData.shortTrack }
                                        Small {
                                            Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                            text: page.t(modelData.reason || "")
                                        }
                                        RowLayout {
                                            Layout.fillWidth: true
                                            Tool { text: page.t("定位"); onClicked: page.controller.focusStudioIssue(modelData.id) }
                                            Tool {
                                                text: page.t("修这句")
                                                enabled: modelData.canApply && !page.view.busy
                                                onClicked: page.controller.acceptIssueAt(modelData.id)
                                            }
                                            Tool {
                                                text: page.t("保留原样")
                                                enabled: !page.view.busy
                                                onClicked: page.controller.keepIssueAt(modelData.id)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        Section {
                            title: page.t("高级音质设置")
                            expanded: false
                            Small { text: page.t("修音算法") }
                            UiComboBox {
                                id: chorusPitchEngine
                                objectName: "chorusPitchEngine"
                                theme: page.theme; Layout.fillWidth: true
                                fieldLabel: page.t("修音算法")
                                model: [{label: page.t("自动推荐"), value: "auto"},
                                        {label: page.t("轻修原味 · 周期同步（实验）"), value: "cycle"},
                                        {label: page.t("高频清晰 · Signalsmith 8 kHz"), value: "signalsmith"},
                                        {label: page.t("经典人声 · VWA"), value: "vwa"}]
                                enabled: !page.view.busy
                                onActivated: page.controller.setPitchEngine(currentValue)
                                Binding {
                                    target: chorusPitchEngine
                                    property: "currentIndex"
                                    value: Math.max(0, chorusPitchEngine.indexOfValue(page.view.pitchEngine || "auto"))
                                }
                            }
                        }
                        Small {
                            Layout.fillWidth: true; Layout.margins: 10
                            visible: !!page.view.notice
                            text: page.t(page.view.notice || "")
                            wrapMode: Text.Wrap; elide: Text.ElideNone
                        }
                        Action {
                            Layout.leftMargin: 10
                            visible: page.view.busy
                            leadingGlyph: "close"
                            text: page.t("取消处理")
                            onClicked: page.controller.cancel()
                        }
                        Action {
                            Layout.leftMargin: 10
                            visible: !!page.view.export
                            text: page.t("打开分轨目录")
                            leadingGlyph: "folder"
                            onClicked: page.controller.openExport()
                        }
                    }
                }
            }
        }

        UiDivider { theme: page.theme; Layout.fillWidth: true }
        Rectangle {
            objectName: "chorusTransport"
            Layout.fillWidth: true; Layout.preferredHeight: 44
            color: page.theme.glassChrome
            Rectangle {
                visible: page.theme.glassEnabled
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                height: 1; color: page.theme.glassSpecular
            }
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10
                spacing: 6
                Tool {
                    objectName: "chorusPlay"
                    glyph: page.view.playing ? "pause" : "play"
                    selected: page.view.playing
                    action: playAction
                    helpText: page.withKey("播放 / 暂停", "chorus_play", ["Space"])
                    Accessible.name: page.view.playing ? page.t("暂停") : page.t("播放")
                }
                Small {
                    font.family: page.theme.monoFont
                    font.features: ({"tnum": 1})
                    text: page.clock(page.controller.position - page.view.first) + " / " + page.clock(page.view.last - page.view.first)
                }
                UiSlider {
                    id: seek
                    objectName: "chorusSeek"
                    hoverFormatter: seconds => page.preciseClock(seconds - page.view.first) + " · " + page.t("回开头") + " (Home)"
                    theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 45; compact: true
                    wheelStepEnabled: false
                    from: page.view.first; to: Math.max(from + .01, page.view.last)
                    enabled: page.ready
                    value: page.controller.position
                    Accessible.name: page.t("播放位置")
                    onMoved: page.controller.seek(value)
                }
                Tool {
                    glyph: "loop"
                    text: page.t("循环"); helpText: page.withKey("循环选区", "chorus_loop", ["L"])
                    selected: page.view.loop; enabled: page.ready
                    onClicked: page.controller.setLoop(!page.view.loop)
                }
                Tool {
                    leadingGlyph: "target"
                    text: page.t("跟随"); helpText: page.withKey("视野跟随播放头", "chorus_follow", ["F"])
                    selected: page.view.followPlayhead; enabled: page.ready
                    onClicked: page.controller.setFollowPlayhead(!page.view.followPlayhead)
                }
                Tool {
                    objectName: "chorusCompare"
                    leadingGlyph: "headphones"
                    text: page.view.variant === "original" ? page.t("正在听原声") : page.t("正在听修后")
                    helpText: page.t("点击切换试听「原声」或「修后效果」。")
                    selected: page.view.variant === "original"
                    enabled: page.ready
                    onClicked: page.controller.setVariant(selected ? "processed" : "original")
                }
                UiSlider {
                    theme: page.theme; compact: true; Layout.preferredWidth: 103
                    fieldLabel: page.t("音量")
                    from: 0; to: 100; resetValue: 85
                    value: page.studio.volume
                    helpText: page.t("调节当前试听音量。")
                    onMoved: page.controller.setStudioAmount("volume", value)
                }
                Tool {
                    text: page.t("缩小视野"); glyph: "zoom_out"; enabled: page.ready
                    Accessible.name: page.t("缩小视野")
                    onClicked: page.controller.zoomViewportAt(1.35, page.controller.position)
                }
                Tool {
                    text: page.t("放大视野"); glyph: "zoom_in"; enabled: page.ready
                    Accessible.name: page.t("放大视野")
                    onClicked: page.controller.zoomViewportAt(.74, page.controller.position)
                }
            }
        }
    }

    Popup {
        id: trackSettings
        parent: page; width: 264; padding: 10
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        background: UiCard { theme: page.theme }
        contentItem: ColumnLayout {
            spacing: 7
            Small { text: page.t("轨道设置"); font.weight: Font.DemiBold }
            UiTextField {
                theme: page.theme; Layout.fillWidth: true
                placeholderText: page.t("轨道名称")
                text: page.editedTrack.name || ""
                onEditingFinished: if (page.settingsTrack && text !== page.editedTrack.name)
                    page.controller.trackName(page.settingsTrack, text)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("声部类型")
                model: [{label: page.t("主唱"), value: "lead"}, {label: page.t("和声"), value: "harmony"},
                        {label: page.t("伴奏"), value: "backing"}]
                currentIndex: page.editedTrack.role === "backing" ? 2 : page.editedTrack.lead ? 0 : 1
                onActivated: page.controller.setStudioPart(page.settingsTrack, currentValue)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("人声角色")
                model: [{label: page.t("待修人声"), value: "vocal"}, {label: page.t("时间参照"), value: "guide"},
                        {label: page.t("备选录音"), value: "take"}]
                currentIndex: indexOfValue(page.editedTrack.role || "")
                enabled: page.editedTrack.role !== "backing"
                onActivated: page.controller.trackRole(page.settingsTrack, currentValue)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("参考人声")
                model: [{label: page.t("使用默认参考"), value: ""}].concat(
                    page.controller.tracks.filter(row => row.id !== page.settingsTrack
                        && (row.role === "vocal" || row.role === "guide"))
                        .map(row => ({label: row.name, value: row.id})))
                enabled: page.editedTrack.role === "vocal"
                currentIndex: Math.max(0, indexOfValue(page.editedTrack.timeRef || ""))
                onActivated: page.controller.bindTime(page.settingsTrack, currentValue)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("绑定参考谱轨")
                model: page.scoreOptions()
                currentIndex: Math.max(0, indexOfValue(page.editedTrack.scoreLane || ""))
                enabled: !!page.view.score
                onActivated: page.controller.bindScore(page.settingsTrack, currentValue)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("八度偏移")
                model: [{label: "-12", value: -12}, {label: "0", value: 0}, {label: "+12", value: 12}]
                currentIndex: Math.max(0, indexOfValue(page.editedTrack.scoreOctave || 0))
                enabled: !!page.view.score
                onActivated: page.controller.setTrackScoreOctave(page.settingsTrack, currentValue)
            }
            Small {
                Layout.fillWidth: true
                visible: !!page.editedTrack.wetWarning
                wrapMode: Text.Wrap; elide: Text.ElideNone; color: page.theme.warning
                text: page.t("这条录音混响较重，建议换用干声。")
            }
            Action {
                Layout.alignment: Qt.AlignRight
                quiet: true; leadingGlyph: "trash"
                text: page.t("移除此轨")
                enabled: !page.view.busy
                onClicked: { page.controller.removeTrack(page.settingsTrack); trackSettings.close() }
            }
        }
    }
    UiDialog {
        id: exportOptions
        objectName: "chorusExportOptions"
        theme: page.theme; modal: true
        title: page.t("导出修后分轨 WAV")
        standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: UiSegmentedControl {
            theme: page.theme
            labels: [page.t("本轨"), page.t("全部人声轨")]
            currentIndex: page.exportAll ? 1 : 0
            onActivated: index => page.exportAll = index === 1
        }
        onAccepted: exportOptions.openAfterClosed(() => exportFolder.open())
    }
    UiDialog {
        id: lyricDialog
        objectName: "chorusLyricsDialog"
        theme: page.theme; modal: true; width: 430
        title: page.t("核对选区歌词")
        standardButtons: Dialog.Cancel
        contentItem: ColumnLayout {
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("歌词语言")
                model: [{label: page.t("中文"), value: "zh"}, {label: page.t("英文"), value: "en"},
                        {label: page.t("日语"), value: "ja"}, {label: page.t("粤语"), value: "yue"}]
                currentIndex: Math.max(0, indexOfValue(page.lyricLanguage))
                onActivated: page.lyricLanguage = currentValue
            }
            UiTextField {
                id: lyricText
                theme: page.theme; Layout.fillWidth: true
                placeholderText: page.t("填写听到的歌词")
            }
            RowLayout {
                Layout.fillWidth: true
                Action {
                    text: page.t("按此语言识别")
                    enabled: !page.view.busy && page.selectedRange && !page.activeLyric.confirmed
                    onClicked: { lyricDialog.close(); page.controller.recognizeLyrics(page.lyricLanguage, false) }
                }
                Item { Layout.fillWidth: true }
                Action {
                    text: page.t("确认歌词"); primary: true
                    enabled: !page.view.busy && page.selectedRange && !!lyricText.text.trim()
                    onClicked: { page.controller.setLyrics("track", lyricText.text, page.lyricLanguage, true); lyricDialog.close() }
                }
            }
        }
    }
    UiDialog {
        id: gainEdit
        theme: page.theme; modal: true
        title: page.t("调整选区增益")
        standardButtons: Dialog.Ok | Dialog.Cancel
        onOpened: {
            const btn = standardButton(Dialog.Ok)
            if (btn) btn.enabled = gainNumber.acceptableInput
            gainNumber.forceActiveFocus()
            gainNumber.selectAll()
        }
        contentItem: UiTextField {
            id: gainNumber
            theme: page.theme
            selectByMouse: true
            text: Number(page.view.gain || 0).toFixed(1)
            validator: DoubleValidator { bottom: -30; top: 18 }
            placeholderText: page.t("增益（dB）")
            onTextChanged: {
                const btn = gainEdit.standardButton(Dialog.Ok)
                if (btn) btn.enabled = acceptableInput
            }
        }
        onAccepted: if (gainNumber.acceptableInput) page.controller.editSelection("gain", Number(gainNumber.text))
    }
    VwaFileDialog {
        id: audioPicker
        title: page.t("导入录音")
        nameFilters: [page.t("音频文件") + " (*.wav *.flac *.aiff *.aif *.mp3 *.ogg)"]
        fileMode: FileDialog.OpenFiles
        captureContext: () => page.importRole
        onChosenFiles: files => page.controller.importAudio(chosenContext, files)
    }
    VwaFileDialog {
        id: scorePicker
        title: page.t("导入参考 MIDI / 虚拟歌手工程")
        nameFilters: [page.t("参考谱") + " (*.mid *.midi *.svp *.ustx *.vpr *.vprx *.vsqx *.acep)"]
        onChosen: f => page.controller.importScore(f)
    }
    VwaFileDialog {
        id: projectOpen
        title: page.t("打开修音工程")
        nameFilters: ["VWA (*.vwachorus)"]
        onChosen: f => {
            if (page.controller.dirty) { replaceProject.file = f; replaceProject.open() }
            else page.controller.openProject(f, false)
        }
    }
    Loader {
        id: preparedImportLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: PreparedImportDialog {
            id: preparedImport
            theme: page.theme
            onAccepted: page.controller.importPreparedSong()
            onRejected: page.controller.discardPreparedSongPreview()
        }
    }
    UiDialog {
        id: replaceProject
        property url file
        theme: page.theme; modal: true
        title: page.t("打开新的修音工程？")
        standardButtons: Dialog.Yes | Dialog.Cancel
        contentItem: Small { text: page.t("当前工程还有未保存的改动。") }
        onAccepted: page.controller.openProject(file, true)
    }
    VwaFileDialog {
        id: projectSave
        fileMode: FileDialog.SaveFile
        title: page.t("保存修音工程")
        defaultSuffix: "vwachorus"
        nameFilters: ["VWA (*.vwachorus)"]
        onChosen: f => page.controller.saveProject(f)
    }
    FolderDialog {
        id: exportFolder
        title: page.t("选择修后分轨的保存目录")
        onAccepted: { const d = selectedFolder, all = page.exportAll; Qt.callLater(() => page.controller.exportStudioStems(d, all)) }
    }
}
