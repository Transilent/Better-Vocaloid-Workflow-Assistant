import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Controls as Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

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
        return visible && !VwaTheme.hasActiveOverlay && !(keyboard && keyboard.shortcutRecording) && (!focus || focus.cursorPosition === undefined || focus.selectedText === undefined)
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
    property bool exportWhole: true
    property bool exportIncludeMix: false
    property bool exportBalanceVocals: false
    property bool lyricShared: false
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
        lyricShared = !(view.phrase.local || {}).text && !!(view.phrase.shared || {}).text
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
        inspectorOpen = true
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
    readonly property alias deleteAction: deleteAction
    readonly property alias exportOptions: exportOptions
    readonly property alias gainEdit: gainEdit
    readonly property alias mergeAction: mergeAction
    readonly property alias playAction: playAction
    readonly property alias preparedImportLoader: preparedImportLoader
    readonly property alias projectOpen: projectOpen
    readonly property alias projectSave: projectSave
    readonly property alias redoAction: redoAction
    readonly property alias scorePicker: scorePicker
    readonly property alias splitAction: splitAction
    readonly property alias splitContextAction: splitContextAction
    readonly property alias trackSettings: trackSettings
    readonly property alias undoAction: undoAction
    property alias inspectorOpen: daw.inspectorOpen
    readonly property alias pitch: lanes.pitchLane
    readonly property alias dynamics: lanes.gainLane
    readonly property alias viewportStrip: lanes.strip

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
    Shortcut { sequences: page.shortcut("chorus_export", ["Ctrl+E"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.canProcess; onActivated: exportOptions.open() }
    Shortcut { sequences: page.shortcut("chorus_save", ["Ctrl+S"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.ready; onActivated: page.view.path ? page.controller.saveProject() : projectSave.open() }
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

    DawWorkspaceScaffold {
        id: daw
        readonly property Item host: page
        theme: page.theme
        anchors.fill: parent
        toolbarContent: ChorusToolbar { page: daw.host }
        bannerContent: UiDivider { theme: page.theme; Layout.fillWidth: true }
        dockBottomMargin: 8
        dockWidth: width - 24
        dockVisible: page.ready
        dockContent: ChorusTransportDock { page: daw.host }
        inspectorVisible: page.ready
        inspectorWidth: page.width < 760 ? 220 : 276
        rightInspectorContent: ChorusInspectorPane { page: daw.host }
        canvasContent: ChorusCanvas {
            id: lanes
            page: daw.host
            visible: page.ready
        }
        emptyOverlayVisible: !page.ready
        emptyOverlayContent: Item {
            UiG2Rect {
                anchors.centerIn: parent
                width: Math.min(480, parent.width - 32)
                height: chorusEmptyState.implicitHeight + 36
                radius: page.theme.radiusLg
                fillColor: emptyDrop.containsDrag ? page.theme.glassSelected
                    : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgSurface)
                borderWidth: emptyDrop.containsDrag ? 1.5 : 1
                borderColor: emptyDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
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
                enabled: !VwaTheme.hasActiveModal
                onDropped: drop => { if (drop.hasUrls) page.controller.importAudio("vocal", drop.urls) }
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
            DawControls.Small { text: page.t("轨道设置"); font.weight: Font.DemiBold }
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
            DawControls.Small { text: page.t("起始偏移（ms）") }
            UiSpinBox {
                objectName: "chorusTrackOffsetField"
                theme: page.theme; Layout.fillWidth: true; editable: true; from: -60000; to: 60000; stepSize: 10
                enabled: !page.view.busy && !!page.settingsTrack
                value: Math.round((page.editedTrack.offset || 0) * 1000)
                onValueModified: if (page.settingsTrack) page.controller.offsetTrack(page.settingsTrack, value / 1000.0)
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 4
                DawControls.Tool { Layout.fillWidth: true; text: "-50ms"; enabled: !page.view.busy && !!page.settingsTrack; onClicked: if (page.settingsTrack) page.controller.offsetTrack(page.settingsTrack, ((page.editedTrack.offset || 0) * 1000 - 50) / 1000.0) }
                DawControls.Tool { Layout.fillWidth: true; text: page.t("归零"); enabled: !page.view.busy && !!page.settingsTrack && Math.round((page.editedTrack.offset || 0) * 1000) !== 0; onClicked: if (page.settingsTrack) page.controller.offsetTrack(page.settingsTrack, 0) }
                DawControls.Tool { Layout.fillWidth: true; text: "+50ms"; enabled: !page.view.busy && !!page.settingsTrack; onClicked: if (page.settingsTrack) page.controller.offsetTrack(page.settingsTrack, ((page.editedTrack.offset || 0) * 1000 + 50) / 1000.0) }
            }
            DawControls.Small {
                Layout.fillWidth: true
                visible: !!page.editedTrack.wetWarning
                wrapMode: Text.Wrap; elide: Text.ElideNone; color: page.theme.warning
                text: page.t("这条录音混响较重，建议换用干声。")
            }
            DawControls.Button {
                Layout.alignment: Qt.AlignRight
                quiet: true; leadingGlyph: "trash"
                text: page.t("移除此轨")
                enabled: !page.view.busy
                onClicked: { page.controller.removeTrack(page.settingsTrack); trackSettings.close() }
            }
        }
    }
    UiPopover {
        id: exportOptions
        objectName: "chorusExportOptions"
        theme: page.theme
        width: 340
        title: page.t("导出修后分轨 WAV")
        secondaryText: page.t("取消")
        primaryText: page.t("导出")
        onSecondaryTriggered: exportOptions.reject()
        onPrimaryTriggered: exportOptions.accept()
        contentItem: ColumnLayout {
            spacing: 8
            UiSegmentedControl {
                theme: page.theme
                Layout.fillWidth: true
                labels: [page.t("本轨"), page.t("全部人声轨")]
                currentIndex: page.exportAll ? 1 : 0
                onActivated: index => page.exportAll = index === 1
            }
            DawControls.Small { text: page.t("导出范围") }
            UiSegmentedControl {
                objectName: "chorusExportWhole"
                theme: page.theme; Layout.fillWidth: true
                labels: [page.t("整曲"), page.t("仅当前选区")]
                currentIndex: (page.exportWhole || !page.selectedRange) ? 0 : 1
                onActivated: index => { if (index === 0 || page.selectedRange) page.exportWhole = index === 0 }
            }
            UiCheckBox { objectName: "chorusExportIncludeMix"; theme: page.theme; text: page.t("附带合唱干声合轨"); checked: page.exportIncludeMix; onToggled: page.exportIncludeMix = checked }
            UiCheckBox { objectName: "chorusExportBalanceVocals"; theme: page.theme; text: page.t("导出前自动平衡人声响度"); checked: page.exportBalanceVocals; onToggled: page.exportBalanceVocals = checked }
        }
        onAccepted: exportOptions.openAfterClosed(() => exportFolder.open())
    }
    UiPopover {
        id: lyricDialog
        objectName: "chorusLyricsDialog"
        theme: page.theme; width: 430
        title: page.t("核对选区歌词")
        contentItem: ColumnLayout {
            spacing: 8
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
            UiCheckBox { objectName: "chorusSharedLyricsCheck"; theme: page.theme; text: page.t("同步为全组共享歌词"); checked: page.lyricShared; onToggled: page.lyricShared = checked }
            RowLayout {
                Layout.fillWidth: true
                DawControls.Button { text: page.t("按此语言识别"); enabled: !page.view.busy && page.selectedRange && !page.activeLyric.confirmed; onClicked: { lyricDialog.close(); page.controller.recognizeLyrics(page.lyricLanguage, false) } }
                DawControls.Button { objectName: "chorusDialogRecognizeWholeBtn"; text: page.t("识别整轨"); enabled: !page.view.busy && page.view.take.role === "vocal"; onClicked: { lyricDialog.close(); page.controller.recognizeLyrics(page.lyricLanguage, true) } }
                Item { Layout.fillWidth: true }
                DawControls.Button { text: page.t("取消"); quiet: true; onClicked: lyricDialog.close() }
                DawControls.Button { text: page.t("确认歌词"); primary: true; enabled: !page.view.busy && page.selectedRange && !!lyricText.text.trim(); onClicked: { page.controller.setLyrics(page.lyricShared ? "shared" : "track", lyricText.text, page.lyricLanguage, true); lyricDialog.close() } }
            }
        }
    }
    UiPopover {
        id: gainEdit
        theme: page.theme
        width: 320
        title: page.t("调整选区增益")
        secondaryText: page.t("取消")
        primaryText: page.t("完成")
        primaryEnabled: gainNumber.acceptableInput
        onSecondaryTriggered: gainEdit.reject()
        onPrimaryTriggered: gainEdit.accept()
        onOpened: {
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
            onAccepted: if (acceptableInput) gainEdit.accept()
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
        nameFilters: [page.t("参考谱") + " (*.mid *.midi *.svp *.ustx *.vpr *.vprx *.vsqx *.acep *.ufdata)"]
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
        contentItem: DawControls.Small { text: page.t("当前工程还有未保存的改动。") }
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
        onAccepted: {
            const d = selectedFolder, all = page.exportAll
            const whole = page.exportWhole || !page.selectedRange
            const includeMix = page.exportIncludeMix
            const balance = page.exportBalanceVocals
            Qt.callLater(() => page.controller.exportStudioStems(d, all, whole, includeMix, balance))
        }
    }
}
