import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Rectangle {
    id: page
    objectName: "mixdownPage"
    required property QtObject theme
    required property QtObject controller
    property QtObject keyboard: null
    property bool pageActive: true
    function shortcut(action, fallback) { return keyboard?.shortcutKeys[action] || fallback }
    readonly property var view: controller.view
    readonly property var tracks: controller.tracks
    readonly property bool drawingActive: pageActive && visible
    readonly property var meters: drawingActive ? controller.meters : ({})
    readonly property var selected: tracks.find(row => row.id === selectedId) || ({})
    readonly property var fx: selected.fx || ({})
    readonly property var tabs: ["eq", "gr", "reverb", "align"]
    readonly property var quality: !view.resultStale ? view.exportQuality || ({}) : ({})
    readonly property var reading: {
        const live = meters.loudness || ({})
        return typeof live.true_peak_dbtp === "number" ? live : quality
    }
    readonly property bool hot: typeof reading.true_peak_dbtp === "number" && reading.true_peak_dbtp > -.3
    readonly property bool textFocus: {
        const focus = Window.activeFocusItem
        return !!focus && focus.cursorPosition !== undefined && focus.selectedText !== undefined
    }
    property string selectedId: "vocal-1"
    property string pickerTrack: ""
    property int tab: 0
    property int bits: 24
    property bool keepAudition: false
    property bool reaperCopyStems: false
    property var guards: ({})
    property bool alignmentMenu: false
    color: theme.pageBackground ?? theme.bgBase
    clip: true

    function t(value) { return quickTranslation.text(value) }
    function withKey(label, action, fallback) {
        const keys = shortcut(action, fallback)
        return keys.length ? t(label) + " (" + keys.join(" / ") + ")" : t(label)
    }
    function playTime(ms) { return clock(ms) + "." + String(Math.floor(Math.max(0, ms) % 1000)).padStart(3, "0") }
    function lane(id) { return (meters.lanes || []).find(row => row.id === id) || ({}) }
    function clock(ms) {
        const seconds = Math.floor(Math.max(0, ms) / 1000)
        return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0")
    }
    function title(row) { return row.name && row.name !== row.fileName ? row.name : page.t(row.label || "") }
    function tone(id) { return id === "instrumental" ? theme.accompaniment : id === "vocal-1" ? theme.leadVocal : theme.harmony }
    function valueText(value, digits) { return typeof value === "number" && isFinite(value) ? value.toFixed(digits) : "—" }
    function select(id) { selectedId = id; controller.selectStudioTrack(id) }
    function openFile(id) { pickerTrack = id; sourcePicker.open() }
    function setTab(index) {
        tab = index
        controller.setAnalysis(tabs[index])
    }
    function exportDialog() {
        guards = controller.exportGuardWarnings()
        keepAudition = false
        if (guards.has_solo_tracks || guards.global_bypass_active) guardDialogLoader.ensure().open()
        else exportSettingsLoader.ensure().open()
    }
    function add() {
        const id = controller.addTrack()
        if (id) {
            select(id)
            Qt.callLater(() => trackDeck.scrollToEnd())
        }
    }

    onTracksChanged: {
        if (!tracks.some(row => row.id === selectedId))
            select(tracks.find(row => row.id === "vocal-1")?.id || tracks[0]?.id || "")
    }
    Component.onCompleted: select(selectedId)
    readonly property alias monitorControlsLoader: monitorControlsLoader
    readonly property alias preparedImportLoader: preparedImportLoader
    readonly property alias presetImport: presetImport
    readonly property alias presetSaveLoader: presetSaveLoader
    readonly property alias acousticQaLoader: acousticQaLoader
    readonly property alias reaperExportLoader: reaperExportLoader
    readonly property var reaperPicker: ({ open: () => reaperExportLoader.ensure().open() })
    readonly property alias resetTrackLoader: resetTrackLoader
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

    Shortcut { sequences: page.shortcut("mix_eq", ["Ctrl+1"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible; onActivated: page.setTab(0) }
    Shortcut { sequences: page.shortcut("mix_dynamics", ["Ctrl+2"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible; onActivated: page.setTab(1) }
    Shortcut { sequences: page.shortcut("mix_reverb", ["Ctrl+3"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible; onActivated: page.setTab(2) }
    Shortcut { sequences: page.shortcut("mix_alignment", ["Ctrl+4"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible; onActivated: page.setTab(3) }
    Shortcut { sequences: page.shortcut("mix_play", ["Space"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && !page.textFocus && page.view.canPlay; onActivated: page.controller.togglePlay() }
    Shortcut { sequence: "Home"; enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && !page.textFocus && page.view.canPlay; onActivated: page.controller.commitSeek(0) }
    Shortcut { sequences: page.shortcut("mix_undo", ["Ctrl+Z"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && !page.textFocus && page.view.canUndoPreset && !page.view.busy; onActivated: page.controller.undoPreset() }
    Shortcut { sequences: page.shortcut("mix_export", ["Ctrl+E"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.view.canExport; onActivated: page.exportDialog() }

    DawWorkspaceScaffold {
        id: daw
        readonly property Item host: page
        theme: page.theme
        anchors.fill: parent
        toolbarContent: MixdownToolbar { page: daw.host }
        bannerContent: UiDivider { theme: page.theme; Layout.fillWidth: true }
        dockBottomMargin: 8
        dockWidth: width - 24
        dockContent: MixdownTransportDock { page: daw.host }
        railWidth: 382
        leftRailContent: Item {
            MixdownTrackDeck {
                id: trackDeck
                page: daw.host
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 6
            }
        }
        canvasContent: MixdownInspectorPane { page: daw.host }
        footerContent: Rectangle {
            objectName: "mixdownErrorBanner"
            visible: page.view.state === "error"
            Layout.fillWidth: true
            Layout.preferredHeight: Math.max(40, mixdownErrorRow.implicitHeight + 12)
            color: Qt.rgba(page.theme.error.r, page.theme.error.g, page.theme.error.b, 0.12)
            RowLayout {
                id: mixdownErrorRow
                anchors.fill: parent
                anchors.leftMargin: 14
                anchors.rightMargin: 14
                spacing: 8
                UiIcon { Layout.preferredWidth: 15; Layout.preferredHeight: 15; glyph: "issues"; tint: page.theme.error }
                Label {
                    Layout.fillWidth: true
                    color: page.theme.error
                    font.pixelSize: 12
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    text: page.t(page.view.message || "连续试听未能启动，请检查音频设备或重试。")
                }
                DawControls.Tool {
                    objectName: "mixdownErrorRetry"
                    leadingGlyph: "refresh"
                    text: page.t("重试播放")
                    enabled: page.view.canPlay
                    onClicked: page.controller.togglePlay()
                }
                DawControls.Tool {
                    objectName: "mixdownErrorAudioSettings"
                    leadingGlyph: "sliders"
                    text: page.t("音频设置")
                    onClicked: page.controller.openAudioSettings()
                }
                DawControls.Tool {
                    objectName: "mixdownErrorFeedback"
                    leadingGlyph: "feedback"
                    text: page.t("诊断与反馈")
                    onClicked: page.controller.openDiagnostics()
                }
            }
            UiDivider { theme: page.theme; anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top }
        }
    }

    Loader {
        id: monitorControlsLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: UiPopover {
            id: monitorControls
            objectName: "mixMonitorControls"
            theme: page.theme
            width: 440
            title: page.t("试听设置")
            secondaryText: page.t("关闭")
            onSecondaryTriggered: monitorControls.close()
            contentItem: ColumnLayout {
                spacing: 8
                UiSettingRow {
                    theme: page.theme; Layout.fillWidth: true
                    title: page.t("循环开始（秒）")
                    action: UiSpinBox {
                        theme: page.theme
                        from: 0; to: Math.min(86400, Math.max(1, Math.floor(page.view.duration / 1000)))
                        value: Math.round(page.view.previewStart || 0); editable: true
                        onValueModified: page.controller.setPreviewRange(value, page.view.previewDuration)
                    }
                }
                UiSettingRow {
                    theme: page.theme; Layout.fillWidth: true
                    title: page.t("循环时长（秒）")
                    action: UiSpinBox {
                        objectName: "mixdownLoopDuration"
                        theme: page.theme
                        from: 2; to: Math.max(30, Math.min(600, Math.ceil((page.view.duration || 600000) / 1000)))
                        value: Math.round(page.view.previewDuration || 12); editable: true
                        onValueModified: page.controller.setPreviewRange(page.view.previewStart, value)
                    }
                }
                DawControls.Button { text: page.t("重置为 0–12 秒"); onClicked: page.controller.setPreviewRange(0, 12) }
                UiSlider {
                    theme: page.theme; Layout.fillWidth: true
                    fieldLabel: page.t("试听总音量")
                    from: -60; to: 0; stepSize: 1; resetValue: 0
                    value: page.view.masterGain || 0; valueText: value.toFixed(0) + " dB"
                    helpText: page.t("调节耳机或扬声器上的试听音量。")
                    onMoved: page.controller.setOption("masterGain", value)
                }
                UiSettingRow {
                    theme: page.theme; Layout.fillWidth: true
                    title: page.t("目标响度")
                    helpText: page.t("以目标值对照已测响度，方便决定是否调整混音。")
                    action: UiSegmentedControl {
                        theme: page.theme; labels: ["-14 LUFS", "-16 LUFS"]
                        currentIndex: page.view.targetLufs === -16 ? 1 : 0
                        onActivated: index => page.controller.setTargetLoudness(index === 1 ? -16 : -14)
                    }
                }
            }
        }
    }

    Loader {
        id: guardDialogLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: UiDialog {
            id: guardDialog
            objectName: "mixdownExportGuard"
            theme: page.theme
            title: page.t("确认导出的声音")
            modal: true
            contentItem: ColumnLayout {
                spacing: 8
                DawControls.Small {
                    Layout.preferredWidth: 460
                    wrapMode: Text.Wrap; elide: Text.ElideNone
                    text: (page.guards.has_solo_tracks ? page.t("有轨道处于独奏，按当前试听导出会省去其他轨。") + "\n" : "")
                        + (page.guards.global_bypass_active ? page.t("当前正在对比原声，按当前试听导出会绕过效果。") : "")
                }
                RowLayout {
                    DawControls.Button {
                        text: page.t("取消")
                        onClicked: guardDialog.close()
                    }
                    DawControls.Button {
                        text: page.t("仍按当前试听导出")
                        onClicked: { page.keepAudition = true; guardDialog.openAfterClosed(() => exportSettingsLoader.ensure().open()) }
                    }
                    DawControls.Button {
                        primary: true
                        text: page.t("恢复完整效果并导出")
                        onClicked: { page.keepAudition = false; guardDialog.openAfterClosed(() => exportSettingsLoader.ensure().open()) }
                    }
                }
            }
        }
    }
    Loader {
        id: exportSettingsLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: UiPopover {
            id: exportSettings
            theme: page.theme
            width: 380
            title: page.t("导出混音 WAV")
            secondaryText: page.t("取消")
            primaryText: page.t("导出")
            onSecondaryTriggered: exportSettings.reject()
            onPrimaryTriggered: exportSettings.accept()
            contentItem: UiSegmentedControl {
                theme: page.theme; labels: [page.t("32-bit 浮点"), page.t("24-bit（推荐，无损）"), page.t("16-bit（体积较小）")]
                currentIndex: page.bits === 32 ? 0 : (page.bits === 24 ? 1 : 2)
                onActivated: index => page.bits = index === 0 ? 32 : (index === 1 ? 24 : 16)
            }
            onAccepted: exportSettings.openAfterClosed(() => {
                outputPicker.currentFolder = page.controller.suggestedStudioOutputFolder()
                outputPicker.selectedFile = page.controller.suggestedStudioOutput()
                outputPicker.open()
            })
        }
    }
    Loader {
        id: resetTrackLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: UiDialog {
            id: resetTrack
            theme: page.theme
            title: page.t("重置当前轨？")
            modal: true; standardButtons: Dialog.Ok | Dialog.Cancel
            contentItem: DawControls.Small { text: page.t("恢复这一轨的音量、声像和效果设置。") }
            onAccepted: page.controller.resetStudioTrack(page.selectedId)
        }
    }
    Loader {
        id: presetSaveLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: UiPopover {
            id: presetSave
            theme: page.theme
            width: 360
            title: page.t("保存混音预设")
            secondaryText: page.t("取消")
            primaryText: page.t("保存混音预设")
            primaryEnabled: !!presetName.text.trim()
            onSecondaryTriggered: presetSave.reject()
            onPrimaryTriggered: presetSave.accept()
            onOpened: {
                presetName.clear()
                presetName.forceActiveFocus()
            }
            contentItem: UiTextField {
                id: presetName; theme: page.theme; placeholderText: page.t("预设名称")
                onAccepted: if (text.trim()) presetSave.accept()
            }
            onAccepted: if (presetName.text.trim()) page.controller.savePreset(presetName.text.trim(), true)
        }
    }
    VwaFileDialog {
        id: presetImport
        title: page.t("导入混音预设")
        nameFilters: [page.t("混音预设") + " (*.vwapreset *.json)"]
        onChosen: f => page.controller.importPresets(f)
    }
    VwaFileDialog {
        id: sourcePicker
        title: page.t("选择音频")
        nameFilters: [page.t("音频") + " (*.wav *.flac *.aif *.aiff *.ogg *.mp3 *.m4a *.aac)"]
        captureContext: () => page.pickerTrack
        onChosen: f => page.controller.chooseSource(chosenContext, f)
    }
    Loader {
        id: acousticQaLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: UiPopover {
            id: acousticQaPopover
            objectName: "mixdownAcousticQaPopover"
            theme: page.theme
            width: 460
            title: page.t("导出声学体检")
            secondaryText: page.t("关闭")
            onSecondaryTriggered: acousticQaPopover.close()
            readonly property var m: page.view.exportMetrics || ({})
            readonly property var d: page.view.exportMetricsDiff || ({})
            contentItem: ColumnLayout {
                spacing: 8
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    DawControls.Small {
                        Layout.fillWidth: true
                        font.weight: Font.Medium; color: page.theme.text
                        text: page.t("核心声学指标")
                    }
                    Rectangle {
                        objectName: "mixdownAcousticQaRiskBadge"
                        radius: page.theme.radiusSm
                        color: acousticQaPopover.m.clipping_risk
                            ? Qt.rgba(page.theme.error.r, page.theme.error.g, page.theme.error.b, 0.18)
                            : Qt.rgba(page.theme.success.r, page.theme.success.g, page.theme.success.b, 0.18)
                        implicitWidth: riskLabel.implicitWidth + 14; implicitHeight: riskLabel.implicitHeight + 6
                        Label {
                            id: riskLabel; anchors.centerIn: parent
                            font.pixelSize: page.theme.fontSm; font.weight: Font.Medium
                            color: acousticQaPopover.m.clipping_risk ? page.theme.error : page.theme.success
                            text: acousticQaPopover.m.clipping_risk ? page.t("有削波风险") : page.t("无削波风险")
                        }
                    }
                }
                GridLayout {
                    Layout.fillWidth: true; columns: 2; columnSpacing: 16; rowSpacing: 4
                    DawControls.Small { font.features: ({"tnum": 1}); text: page.t("综合响度") + "  " + page.valueText(acousticQaPopover.m.integrated_lufs, 1) + " LUFS" }
                    DawControls.Small { font.features: ({"tnum": 1}); text: page.t("真峰值") + "  " + page.valueText(acousticQaPopover.m.true_peak_dbtp ?? acousticQaPopover.m.peak_dbfs, 2) + " dBTP" }
                    DawControls.Small { font.features: ({"tnum": 1}); text: page.t("峰值因数") + "  " + page.valueText(acousticQaPopover.m.crest_factor_db, 1) + " dB" }
                    DawControls.Small { font.features: ({"tnum": 1}); text: page.t("立体声宽度比") + "  " + page.valueText(acousticQaPopover.m.stereo_width_ratio, 2) }
                    DawControls.Small { font.features: ({"tnum": 1}); text: page.t("相位相关性") + "  " + page.valueText(acousticQaPopover.m.phase_correlation, 2) }
                    DawControls.Small {
                        visible: typeof acousticQaPopover.m.vocal_to_instrumental_db === "number"
                        font.features: ({"tnum": 1})
                        text: page.t("人声 / 伴奏比") + "  " + page.valueText(acousticQaPopover.m.vocal_to_instrumental_db, 1) + " dB"
                    }
                }
                UiDivider { theme: page.theme; Layout.fillWidth: true }
                DawControls.Small { font.weight: Font.Medium; color: page.theme.text; text: page.t("四频段能量分布") }
                GridLayout {
                    Layout.fillWidth: true; columns: 2; columnSpacing: 16; rowSpacing: 4
                    DawControls.Small { font.features: ({"tnum": 1}); text: page.t("低频 20-250Hz") + "  " + page.valueText(acousticQaPopover.m.low_20_250hz_db, 1) + " dB" }
                    DawControls.Small { font.features: ({"tnum": 1}); text: page.t("中频 250-3kHz") + "  " + page.valueText(acousticQaPopover.m.mid_250_3000hz_db, 1) + " dB" }
                    DawControls.Small { font.features: ({"tnum": 1}); text: page.t("临场齿音 3-8kHz") + "  " + page.valueText(acousticQaPopover.m.presence_3000_8000hz_db, 1) + " dB" }
                    DawControls.Small { font.features: ({"tnum": 1}); text: page.t("空气感 8-16kHz") + "  " + page.valueText(acousticQaPopover.m.air_8000_16000hz_db, 1) + " dB" }
                }
                UiDivider { visible: !!acousticQaPopover.d.summary_zh; theme: page.theme; Layout.fillWidth: true }
                DawControls.Small {
                    objectName: "mixdownAcousticQaDiffSummary"
                    visible: !!acousticQaPopover.d.summary_zh
                    Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone; color: page.theme.text
                    text: page.t("较上次导出对比：") + (acousticQaPopover.d.summary_zh || "")
                }
            }
        }
    }
    Loader {
        id: reaperExportLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: UiPopover {
            id: reaperExportPopover
            objectName: "mixdownReaperExportPopover"
            theme: page.theme
            width: 400
            title: page.t("导出 REAPER (.rpp)")
            secondaryText: page.t("取消")
            primaryText: page.t("选择保存位置…")
            onSecondaryTriggered: reaperExportPopover.reject()
            onPrimaryTriggered: reaperExportPopover.accept()
            contentItem: UiSettingRow {
                theme: page.theme; Layout.fillWidth: true
                title: page.t("打包拷贝干声分轨（便携交接）")
                helpText: page.t("勾选后会在 .rpp 同目录生成 *_stems 文件夹并复制干声 WAV；自动写入歌曲真实 BPM。")
                action: UiCheckBox {
                    objectName: "mixdownReaperCopyStems"
                    theme: page.theme
                    checked: page.reaperCopyStems
                    onToggled: page.reaperCopyStems = checked
                }
            }
            onAccepted: reaperExportPopover.openAfterClosed(() => reaperSavePicker.open())
        }
    }
    VwaFileDialog {
        id: reaperSavePicker
        title: page.t("导出 REAPER (.rpp)")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "rpp"
        nameFilters: ["REAPER (*.rpp)"]
        onChosen: f => page.controller.exportReaperProject(f, page.reaperCopyStems)
    }
    VwaFileDialog {
        id: outputPicker
        title: page.t("导出混音 WAV")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "wav"
        nameFilters: ["WAV (*.wav)"]
        captureContext: () => ({bits: page.bits, keepAudition: page.keepAudition})
        onChosen: f => page.controller.exportStudioMix(f, chosenContext.bits, chosenContext.keepAudition)
    }
}
