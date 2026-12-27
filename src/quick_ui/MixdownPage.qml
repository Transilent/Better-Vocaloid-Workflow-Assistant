import QtQuick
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
            Qt.callLater(() => trackList.positionViewAtIndex(trackList.count - 1, ListView.End))
        }
    }

    onTracksChanged: {
        if (!tracks.some(row => row.id === selectedId))
            select(tracks.find(row => row.id === "vocal-1")?.id || tracks[0]?.id || "")
    }
    Component.onCompleted: select(selectedId)

    component Button: UiButton { theme: page.theme; font.pixelSize: 13; explainTruncation: true }
    component Tool: Button { quiet: true; implicitHeight: 29; topPadding: 0; bottomPadding: 0 }
    component AnalysisCanvas: Canvas {
        readonly property bool paintActive: page.drawingActive && visible
        property bool dirty: true
        function invalidate() {
            dirty = !paintActive || !available
            if (!dirty) requestPaint()
        }
        onPaintActiveChanged: if (paintActive && dirty) invalidate()
        onAvailableChanged: if (available && dirty) invalidate()
        onVisibleChanged: invalidate()
    }
    component Small: Label {
        color: page.theme.muted; font.pixelSize: 12; textFormat: Text.PlainText; elide: Text.ElideRight
    }
    component FxSlider: UiSlider {
        required property string key
        property string suffix: ""
        property real factor: 1
        theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.leftMargin: 8; Layout.rightMargin: 8
        helpText: page.t(({threshold:"超过这个音量才开始压缩。", ratio:"控制超过阈值的声音被压低多少。",
            attack:"声音超出阈值后，多快开始压缩。", release:"声音回落后，多快恢复原音量。",
            gate:"把低于门限的声音压低，减少底噪。", wet:"原声与混响的比例。",
            decay:"控制混响尾音的长度。", predelay:"原声之后多久能听见混响。",
            lowCut:"减少混响里的低频浑浊。", highCut:"让混响尾音更柔和。"})[key] || fieldLabel)
        value: typeof page.fx[key] === "number" ? page.fx[key] * factor : resetValue
        valueText: value.toFixed(stepSize < 1 ? 1 : 0) + suffix
        onMoved: page.controller.setStudioTrack(page.selectedId, key, value / factor)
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

    Shortcut { sequences: page.shortcut("mix_eq", ["Ctrl+1"]); enabled: page.visible; onActivated: page.setTab(0) }
    Shortcut { sequences: page.shortcut("mix_dynamics", ["Ctrl+2"]); enabled: page.visible; onActivated: page.setTab(1) }
    Shortcut { sequences: page.shortcut("mix_reverb", ["Ctrl+3"]); enabled: page.visible; onActivated: page.setTab(2) }
    Shortcut { sequences: page.shortcut("mix_alignment", ["Ctrl+4"]); enabled: page.visible; onActivated: page.setTab(3) }
    Shortcut { sequences: page.shortcut("mix_play", ["Space"]); enabled: page.visible && !page.textFocus && page.view.canPlay; onActivated: page.controller.togglePlay() }
    Shortcut { sequence: "Home"; enabled: page.visible && !page.textFocus && page.view.canPlay; onActivated: page.controller.commitSeek(0) }
    Shortcut { sequences: page.shortcut("mix_undo", ["Ctrl+Z"]); enabled: page.visible && !page.textFocus && page.view.canUndoPreset && !page.view.busy; onActivated: page.controller.undoPreset() }
    Shortcut { sequences: page.shortcut("mix_export", ["Ctrl+E"]); enabled: page.visible && page.view.canExport; onActivated: page.exportDialog() }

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
                anchors.fill: parent; anchors.leftMargin: 14; anchors.rightMargin: 14; spacing: 10
                Label { text: page.t("混音"); color: page.theme.text; font.pixelSize: 18; font.weight: Font.DemiBold }
                Button {
                    objectName: "mixdownAddVocal"
                    leadingGlyph: "plus"; text: page.t("添加人声轨")
                    enabled: !page.view.busy
                    onClicked: page.add()
                }
                Tool {
                    objectName: "mixdownImportSong"
                    leadingGlyph: "music_note"; text: page.t("带入当前歌曲分轨")
                    enabled: !page.view.busy
                    helpText: page.t("从当前歌曲的准备或修音产物带入伴奏与人声分轨。")
                    onClicked: preparedImportLoader.ensure().showPlan(page.controller.previewPreparedSong())
                }
                Button {
                    objectName: "mixdownPresetButton"
                    leadingGlyph: "layers"
                    readonly property string activePreset: String(page.view.presetName || "")
                    readonly property bool hasNamedPreset: !!activePreset && activePreset !== "自定义"
                    text: hasNamedPreset
                        ? page.t("预设：{0}").replace("{0}", page.t(activePreset))
                        : page.t("混音预设")
                    helpText: hasNamedPreset
                        ? page.t("当前预设：{0}（点击切换或保存）").replace("{0}", page.t(activePreset))
                        : page.t("一键套用、保存或导入整套混音预设。")
                    trailingGlyph: "chevron_down"
                    enabled: !page.view.busy
                    onClicked: presets.visible ? presets.close() : presets.open()
                    UiMenu {
                        id: presets
                        theme: page.theme; y: parent.height + 4
                        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
                        Repeater {
                            model: page.controller.presets.filter(row => row.key !== "custom")
                            delegate: UiMenuItem {
                                required property var modelData
                                text: modelData.name || modelData.label || ""
                                onTriggered: page.controller.applyStudioPreset(modelData.key)
                            }
                        }
                        UiMenuSeparator {}
                        UiMenuItem { text: page.t("保存当前整套混音为新预设…"); onTriggered: presetSaveLoader.ensure().open() }
                        UiMenuItem { text: page.t("导入混音预设…"); onTriggered: presetImport.open() }
                        UiMenuItem { text: page.t("打开混音预设目录"); onTriggered: page.controller.openStudioPresetFolder() }
                    }
                }
                Tool {
                    glyph: "undo"
                    text: page.t("撤销预设")
                    enabled: page.view.canUndoPreset && !page.view.busy
                    helpText: page.withKey("恢复到最近一次应用混音预设前的设置。", "mix_undo", ["Ctrl+Z"])
                    onClicked: page.controller.undoPreset()
                }
                Item { Layout.fillWidth: true }
                Small {
                    Layout.maximumWidth: 300
                    visible: !!page.view.busy
                    text: (page.view.exportProgress || {}).message || page.t(page.view.loading ? "正在准备实时试听…" : "正在处理混音…")
                }
                Tool { visible: !!page.view.busy; leadingGlyph: "close"; text: page.t("取消处理"); onClicked: page.controller.cancel() }
                Button {
                    objectName: "mixdownExportReaperButton"
                    text: page.t("导出 REAPER (.rpp)")
                    enabled: !!page.view.hasMedia && !page.view.busy
                    helpText: page.t("引用原始 WAV 分轨，保留音量、声像和偏移，不包含混音效果。")
                    onClicked: reaperPicker.open()
                }
                Button {
                    objectName: "mixdownExport"
                    primary: true; leadingGlyph: "export_file"; text: page.t("导出混音 WAV")
                    enabled: page.view.canExport
                    helpText: page.withKey("导出混音 WAV", "mix_export", ["Ctrl+E"])
                    onClicked: page.exportDialog()
                }
            }
        }
        UiDivider { theme: page.theme; Layout.fillWidth: true }

        RowLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            spacing: 0
            ColumnLayout {
                Layout.preferredWidth: 364; Layout.minimumWidth: 364; Layout.maximumWidth: 364
                Layout.fillHeight: true; Layout.leftMargin: 12; Layout.rightMargin: 6
                spacing: 6
                Small {
                    Layout.topMargin: 10
                    font.features: ({"tnum": 1})
                    text: page.t("轨道列表") + " (" + page.tracks.length + ")"
                }
                ListView {
                    id: trackList
                    objectName: "mixdownTrackDeck"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    model: page.controller.trackModel
                    orientation: ListView.Vertical
                    boundsBehavior: Flickable.StopAtBounds
                    topMargin: 2; bottomMargin: 8
                    spacing: 8; clip: true
                    ScrollBar.vertical: UiScrollBar { theme: page.theme }
                    delegate: Item {
                        id: strip
                        required property var rowData
                        readonly property string trackId: rowData.id || ""
                        objectName: "mixdownTrack_" + trackId
                        property bool renaming: false
                        readonly property var levels: page.lane(trackId)
                        readonly property color ink: page.tone(trackId)
                        readonly property bool vocal: trackId !== "instrumental"
                        readonly property bool active: trackId === page.selectedId
                        width: trackList.width - 8; height: 112
                        UiCard {
                            id: shell
                            anchors.fill: parent
                            theme: page.theme; highlighted: strip.active || trackDrop.containsDrag
                            TapHandler { onTapped: page.select(strip.trackId) }
                            Rectangle {
                                anchors.top: parent.top; anchors.left: parent.left; anchors.bottom: parent.bottom
                                anchors.margins: 4; width: 3; radius: 1.5; color: strip.ink
                            }
                            DropArea {
                                id: trackDrop
                                anchors.fill: parent
                                onDropped: drop => {
                                    if (drop.hasUrls) {
                                        page.select(strip.trackId)
                                        page.controller.chooseSource(strip.trackId, drop.urls[0])
                                    }
                                }
                            }
                            ColumnLayout {
                                anchors.fill: parent; anchors.margins: 8; anchors.leftMargin: 12
                                spacing: 3
                                RowLayout {
                                    Layout.fillWidth: true
                                    Label {
                                        id: displayName
                                        Layout.fillWidth: true; visible: !strip.renaming
                                        text: page.title(strip.rowData)
                                        textFormat: Text.PlainText
                                        color: page.theme.text
                                        font.pixelSize: 13; font.weight: Font.DemiBold; elide: Text.ElideRight
                                        TapHandler {
                                            onDoubleTapped: {
                                                strip.renaming = true
                                                rename.text = displayName.text
                                                rename.forceActiveFocus(); rename.selectAll()
                                            }
                                        }
                                    }
                                    UiTextField {
                                        id: rename
                                        Layout.fillWidth: true; visible: strip.renaming
                                        theme: page.theme
                                        onEditingFinished: {
                                            if (text.trim()) page.controller.setTrack(strip.trackId, "name", text.trim())
                                            strip.renaming = false
                                        }
                                        Keys.onEscapePressed: strip.renaming = false
                                    }
                                    Button {
                                        Layout.preferredWidth: strip.rowData.fileName ? 88 : implicitWidth
                                        Layout.minimumWidth: strip.rowData.fileName ? 58 : implicitWidth
                                        implicitHeight: 28; topPadding: 0; bottomPadding: 0
                                        leadingGlyph: strip.rowData.fileName ? "" : "folder"
                                        text: strip.rowData.fileName || page.t("选择音频")
                                        Accessible.name: strip.rowData.fileName || page.t("选择音频")
                                        ToolTip.visible: hovered || visualFocus
                                        ToolTip.text: strip.rowData.path || page.t("选择音频")
                                        enabled: !page.view.busy
                                        onClicked: { page.select(strip.trackId); page.openFile(strip.trackId) }
                                    }
                                    Tool {
                                        Layout.preferredWidth: 25; leftPadding: 1; rightPadding: 1
                                        text: "M"; Accessible.name: page.t("静音"); helpText: Accessible.name
                                        selected: !!strip.rowData.muted; selectedTint: page.theme.muteTone
                                        onClicked: page.controller.setTrack(strip.trackId, "muted", !selected)
                                    }
                                    Tool {
                                        Layout.preferredWidth: 25; leftPadding: 1; rightPadding: 1
                                        text: "S"; Accessible.name: page.t("独奏"); helpText: Accessible.name
                                        selected: !!strip.rowData.solo; selectedTint: page.theme.soloTone
                                        onClicked: page.controller.setTrack(strip.trackId, "solo", !selected)
                                    }
                                    UiStatusDot {
                                        theme: page.theme
                                        state: strip.rowData.bypass ? "idle" : "ready"
                                        Accessible.name: page.t(strip.rowData.bypass ? "效果关" : "效果开")
                                    }
                                    Tool {
                                        text: page.t("移除人声轨"); glyph: "close"
                                        visible: strip.vocal && page.tracks.length > 2
                                        enabled: !page.view.busy
                                        Accessible.name: page.t("移除人声轨")
                                        onClicked: page.controller.removeTrack(strip.trackId)
                                    }
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    Small { text: page.t("音量") }
                                    UiSlider {
                                        objectName: "mixdownGain_" + strip.trackId
                                        theme: page.theme; Layout.fillWidth: true; compact: true
                                        from: -60; to: 12; stepSize: .2; resetValue: 0
                                        value: typeof strip.rowData.gain === "number" ? strip.rowData.gain : 0
                                        valueText: Number(value).toFixed(1) + " dB"
                                        readoutMinWidth: 57
                                        Accessible.name: page.t("音量推子")
                                        helpText: page.t("调节这一轨音量，双击复位，按住 Alt 微调。")
                                        onMoved: page.controller.setTrack(strip.trackId, "gain", value)
                                    }
                                }
                                RowLayout {
                                    Layout.fillWidth: true; spacing: 6
                                    Small { text: page.t("电平") }
                                    MixdownMeter {
                                        theme: page.theme; Layout.preferredWidth: 132; Layout.minimumWidth: 120; clip: true
                                        peakLeft: strip.levels.left ?? NaN
                                        peakRight: strip.levels.right ?? NaN
                                        accentColor: strip.ink
                                        clipped: !!strip.levels.clipped
                                        accessibleLabel: page.t("双声道峰值")
                                        onResetRequested: page.controller.resetStudioClip(strip.trackId)
                                    }
                                    UiSlider {
                                        objectName: "mixdownPan_" + strip.trackId
                                        theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 102; compact: true
                                        fieldLabel: page.t("声像")
                                        readoutMinWidth: 38
                                        from: -1; to: 1; stepSize: .01; resetValue: 0
                                        value: typeof strip.rowData.pan === "number" ? strip.rowData.pan : 0
                                        valueText: Math.abs(value) < .01 ? page.t("中") : (value < 0 ? "L" : "R") + Math.round(Math.abs(value) * 100)
                                        inputScale: 100
                                        inputDecimals: 0
                                        inputParser: text => {
                                            const s = String(text || "").trim().toUpperCase()
                                            if (s === "C" || s === "中" || s === "CENTER") return 0
                                            const m = s.match(/^([LR])\s*(\d+(?:\.\d+)?)$/)
                                            if (m) return (m[1] === "L" ? -1 : 1) * Number(m[2]) / 100
                                            const n = Number(s.replace(/%$/, ""))
                                            return isFinite(n) ? n / 100 : NaN
                                        }
                                        onMoved: page.controller.setTrack(strip.trackId, "pan", value)
                                    }
                                }
                            }
                        }
                    }
                }
                Button {
                    Layout.fillWidth: true; Layout.rightMargin: 8; Layout.bottomMargin: 8
                    text: page.t("添加人声轨"); leadingGlyph: "plus"
                    enabled: !page.view.busy
                    onClicked: page.add()
                }
            }
            Rectangle { Layout.fillHeight: true; width: 1; color: page.theme.line }
            ColumnLayout {
                Layout.fillWidth: true; Layout.fillHeight: true; spacing: 0
                Rectangle {
                    Layout.fillWidth: true; Layout.preferredHeight: 76
                    color: page.theme.glassChrome
                    Rectangle {
                        visible: page.theme.glassEnabled
                        anchors.fill: parent
                        gradient: Gradient {
                            GradientStop { position: 0.0; color: page.theme.glassSheenTop }
                            GradientStop { position: 1.0; color: "transparent" }
                        }
                    }
                    ColumnLayout {
                        anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12; anchors.topMargin: 6; anchors.bottomMargin: 6; spacing: 6
                        RowLayout {
                            Layout.fillWidth: true; spacing: 6
                            Rectangle {
                                width: 8; height: 8; radius: 4
                                color: page.tone(page.selectedId)
                            }
                            Small {
                                Layout.preferredWidth: Math.min(185, implicitWidth)
                                color: page.theme.text
                                font.weight: Font.Medium
                                text: page.t("当前选中轨") + " · " + page.title(page.selected)
                            }
                            Tool {
                                objectName: "mixdownTrackFx"
                                leadingGlyph: "activity"
                                text: page.t("本轨效果开关")
                                selected: !!page.selected.id && !page.selected.bypass
                                onClicked: page.controller.setStudioTrack(page.selectedId, "bypass", selected)
                            }
                            Item { Layout.fillWidth: true }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            UiSegmentedControl {
                                theme: page.theme
                                Layout.preferredWidth: Math.min(implicitWidth,
                                    Math.max(0, parent.width - resetTrackButton.implicitWidth - parent.spacing * 2))
                                labels: [page.t("音色 EQ"), page.t("响度平衡与去齿音"), page.t("混响空间"), page.t("节拍对齐")]
                                currentIndex: page.tab
                                onActivated: index => page.setTab(index)
                                Accessible.name: page.t("切换音效")
                                ToolTip.visible: effectsHover.hovered
                                ToolTip.delay: 500
                                ToolTip.text: [page.withKey("音色 EQ", "mix_eq", ["Ctrl+1"]),
                                    page.withKey("响度平衡与去齿音", "mix_dynamics", ["Ctrl+2"]),
                                    page.withKey("混响空间", "mix_reverb", ["Ctrl+3"]),
                                    page.withKey("节拍对齐", "mix_alignment", ["Ctrl+4"])].join("\n")
                                HoverHandler { id: effectsHover }
                            }
                            Item { Layout.fillWidth: true }
                            Tool {
                                id: resetTrackButton
                                glyph: "refresh"
                                text: page.t("重置本轨")
                                helpText: page.t("恢复这一轨的音量、声像和效果设置。")
                                onClicked: resetTrackLoader.ensure().open()
                            }
                        }
                    }
                }
                UiDivider { theme: page.theme; Layout.fillWidth: true }
                Item {
                    Layout.fillWidth: true; Layout.fillHeight: true
                    clip: true
                    StackLayout {
                        anchors.fill: parent; anchors.margins: 12
                        currentIndex: page.tab
                        ColumnLayout {
                            spacing: 4
                            RowLayout {
                                visible: page.selectedId !== "instrumental"
                                Small { text: page.t("人声起点") }
                                Repeater {
                                    model: [
                                        {label: page.t("清澈"), tip: page.t("减少闷感，提亮人声细节")},
                                        {label: page.t("贴耳"), tip: page.t("突出人声存在感，更靠前")},
                                        {label: page.t("温暖"), tip: page.t("柔和顺滑，减少尖锐刺耳")}
                                    ]
                                    delegate: Tool {
                                        required property int index; required property var modelData
                                        text: modelData.label
                                        helpText: modelData.tip
                                        onClicked: page.controller.startStudioEq(page.selectedId, index)
                                    }
                                }
                                Item { Layout.fillWidth: true }
                            }
                            MixdownEq {
                                pageActive: page.pageActive
                                Layout.fillWidth: true; Layout.fillHeight: true
                                theme: page.theme; controller: page.controller; trackId: page.selectedId
                                selectedBand: page.view.activeEqBand !== undefined ? page.view.activeEqBand : 0
                                bands: page.controller.studioEq.bands
                                eqCurve: page.controller.studioEq.curve
                                spectrum: page.drawingActive ? page.controller.spectrum : ({})
                                spectrumWaitingText: !page.view.hasMedia ? page.t("添加音轨后可查看实测频谱。")
                                    : page.view.state === "error" ? page.t(page.view.message || "实时试听未能启动。")
                                    : page.view.supportVisible && page.view.supportMessage ? page.t(page.view.supportMessage)
                                    : page.view.loading || (page.view.canPlay && !page.view.canSeek) ? page.t("正在准备实时试听…")
                                    : page.view.playing ? page.t("正在等待音频信号…")
                                    : page.t("播放后显示实测频谱。")
                                maxHz: page.view.maxHz || 20000
                                minimumPlotHeight: 120
                                showPlotHeader: true
                                showSpectrumStatus: true
                                showBandDetails: true
                            }
                        }
                        Loader {
                            active: page.tab === 1 || visited
                            property bool visited: false
                            onLoaded: visited = true
                            sourceComponent: ScrollView {
                                id: dynamics
                                Layout.fillWidth: true; Layout.fillHeight: true
                                clip: true; contentWidth: availableWidth
                                RowLayout {
                                    width: Math.max(dynamics.availableWidth, dynamics.width)
                                    objectName: "mixDynamicsSplit"
                                    spacing: 12
                                    UiGroupedSection {
                                        objectName: "mixCompressionCard"
                                        clip: true
                                        theme: page.theme; Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.minimumWidth: 0
                                        Layout.alignment: Qt.AlignTop
                                        title: page.t("压缩")
                                        UiSettingRow {
                                            Layout.fillWidth: true; Layout.minimumWidth: 0
                                            theme: page.theme
                                            title: page.t("启用压缩")
                                            action: UiCheckBox {
                                                theme: page.theme; checked: !!page.fx.compression
                                                onToggled: page.controller.setStudioTrack(page.selectedId,"compression",checked)
                                            }
                                        }
                                        FxSlider { key: "threshold"; fieldLabel: page.t("阈值"); from: -60; to: 0; stepSize: 1; resetValue: -18; suffix: " dB" }
                                        FxSlider { key: "ratio"; fieldLabel: page.t("压缩比"); from: 1; to: 12; stepSize: .1; resetValue: 2; suffix: " : 1" }
                                        UiInspectorSection {
                                            objectName: "mixCompressionAdvanced"
                                            Layout.fillWidth: true
                                            theme: page.theme
                                            title: page.t("进阶时间参数（启动 / 释放）")
                                            expanded: false
                                            FxSlider { key: "attack"; fieldLabel: page.t("启动"); from: 1; to: 100; stepSize: 1; resetValue: 20; suffix: " ms" }
                                            FxSlider { key: "release"; fieldLabel: page.t("释放"); from: 30; to: 600; stepSize: 1; resetValue: 160; suffix: " ms" }
                                        }
                                        Small {
                                            Layout.margins: 8
                                            font.features: ({"tnum": 1})
                                            text: page.t("当前压低") + "  " + page.valueText(page.lane(page.selectedId).gr, 1) + " dB"
                                        }
                                        AnalysisCanvas {
                                            id: compressorHistory
                                            Layout.fillWidth: true
                                            Layout.margins: 8
                                            Layout.preferredHeight: 52
                                            readonly property var history: page.controller.grHistory || ({})
                                            readonly property var points: history.compressor || []
                                            onHistoryChanged: invalidate()
                                            onWidthChanged: invalidate()
                                            onHeightChanged: invalidate()
                                            Accessible.name: page.t("近 30 秒压缩衰减")
                                            onPaint: {
                                                if (!paintActive) { dirty = true; return }
                                                const ctx = getContext("2d")
                                                ctx.clearRect(0, 0, width, height)
                                                ctx.strokeStyle = page.theme.line
                                                ctx.strokeRect(0, 0, width, height)
                                                if (!points.length) return
                                                const start = history.positionMs - history.windowMs
                                                ctx.strokeStyle = page.theme.accent
                                                ctx.lineWidth = 2
                                                ctx.beginPath()
                                                points.forEach((point, index) => {
                                                    const x = (point.ms - start) / history.windowMs * width
                                                    const y = Math.min(1, point.db / 24) * (height - 4) + 2
                                                    if (index && point.ms - points[index - 1].ms <= 150) ctx.lineTo(x, y)
                                                    else ctx.moveTo(x, y)
                                                })
                                                ctx.stroke()
                                            }
                                        }
                                    }
                                    UiGroupedSection {
                                        objectName: "mixDeesserCard"
                                        clip: true
                                        theme: page.theme; Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.minimumWidth: 0
                                        Layout.alignment: Qt.AlignTop
                                        title: page.t("去齿音与门限")
                                        UiSettingRow {
                                            Layout.fillWidth: true; Layout.minimumWidth: 0
                                            theme: page.theme; title: page.t("柔化齿音")
                                            action: UiCheckBox {
                                                theme: page.theme; checked: !!page.selected.deess_enabled
                                                enabled: page.selectedId !== "instrumental"
                                                onToggled: page.controller.setTrack(page.selectedId,"deess_enabled",checked)
                                            }
                                        }
                                        UiSlider {
                                            theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.leftMargin: 8; Layout.rightMargin: 8
                                            fieldLabel: page.t("去齿音强度")
                                            from: 0; to: 1; stepSize: .01; resetValue: .4
                                            value: page.selected.deess_strength || 0
                                            valueText: Math.round(value * 100) + "%"
                                            enabled: page.selectedId !== "instrumental"
                                            onMoved: page.controller.setTrack(page.selectedId,"deess_strength",value)
                                        }
                                        UiSettingRow {
                                            Layout.fillWidth: true; Layout.minimumWidth: 0
                                            theme: page.theme
                                            helpText: page.t("单独检查被削掉的声音，确认没有伤到正常咬字。")
                                            title: page.t("只听削掉的齿音")
                                            action: UiCheckBox {
                                                theme: page.theme
                                                checked: page.view.listenReductionTrack === page.selectedId
                                                enabled: checked || (page.view.canPlay && page.selectedId !== "instrumental"
                                                    && !!page.selected.deess_enabled && page.selected.deess_strength > 0)
                                                onToggled: page.controller.setReductionListen(page.selectedId, checked)
                                            }
                                        }
                                        FxSlider { key: "gate"; fieldLabel: page.t("门限"); from: -80; to: -24; stepSize: 1; resetValue: -80; suffix: " dB" }
                                    }
                                }
                            }
                        }

                        Loader {
                            active: page.tab === 2 || visited
                            property bool visited: false
                            onLoaded: visited = true
                            sourceComponent: ScrollView {
                                id: ambience
                                Layout.fillWidth: true; Layout.fillHeight: true
                                contentWidth: availableWidth; clip: true
                                ColumnLayout {
                                    width: Math.max(ambience.availableWidth, ambience.width)
                                    spacing: 10
                                    UiGroupedSection {
                                        theme: page.theme; Layout.fillWidth: true
                                        title: page.t("混响空间")
                                        RowLayout {
                                            Layout.fillWidth: true; Layout.margins: 10
                                            UiSegmentedControl {
                                                theme: page.theme
                                                labels: [page.t("房间"), page.t("大厅"), page.t("板式")]
                                                currentIndex: Math.max(0, ["small","wide","plate"].indexOf(page.fx.room))
                                                onActivated: index => page.controller.setStudioTrack(page.selectedId,"room",["small","wide","plate"][index])
                                            }
                                            Item { Layout.fillWidth: true }
                                            Small { text: page.t("设置当前轨的空间和湿声比例") }
                                        }
                                        AnalysisCanvas {
                                            id: decayGraph
                                            objectName: "mixReverbCurve"
                                            Layout.fillWidth: true; Layout.margins: 12
                                            Layout.preferredHeight: 142
                                            readonly property var points: page.controller.reverbCurve
                                            readonly property color ink: page.theme.accent
                                            onPointsChanged: invalidate()
                                            onInkChanged: invalidate()
                                            onWidthChanged: invalidate()
                                            onHeightChanged: invalidate()
                                            Accessible.name: page.t("混响脉冲衰减")
                                            onPaint: {
                                                if (!paintActive) { dirty = true; return }
                                                const ctx = getContext("2d")
                                                const top = 8, bottom = height - 8
                                                ctx.clearRect(0, 0, width, height)
                                                ctx.strokeStyle = page.theme.line
                                                for (let i = 0; i <= 3; i++) {
                                                    const y = top + (bottom - top) * i / 3
                                                    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke()
                                                }
                                                if (!points.length) return
                                                ctx.strokeStyle = ink
                                                ctx.lineWidth = 2
                                                ctx.beginPath()
                                                points.forEach((point, i) => {
                                                    const x = point.x * width
                                                    const y = top + Math.max(0, Math.min(1, -point.db / 60)) * (bottom - top)
                                                    if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y)
                                                })
                                                ctx.stroke()
                                            }
                                        }
                                        Small {
                                            Layout.fillWidth: true; Layout.leftMargin: 12; Layout.rightMargin: 12
                                            font.features: ({"tnum": 1})
                                            text: decayGraph.points.length
                                                ? page.t("混响尾音 · 0 至 −60 dB") + " · " + decayGraph.points[decayGraph.points.length - 1].seconds.toFixed(2) + " s"
                                                : page.t("提高干湿比后，这里会显示当前轨混响的实测衰减。")
                                        }
                                        FxSlider { key: "wet"; fieldLabel: page.t("干湿比"); factor: 100; from: 0; to: 100; stepSize: 1; resetValue: 0; suffix: "%" }
                                        FxSlider { key: "decay"; fieldLabel: page.t("衰减"); factor: 100; from: 0; to: 100; stepSize: 1; resetValue: 58; suffix: "%" }
                                        UiInspectorSection {
                                            objectName: "mixReverbAdvanced"
                                            Layout.fillWidth: true
                                            theme: page.theme
                                            title: page.t("进阶空间微调（预延迟 / 低切 / 高切）")
                                            expanded: false
                                            FxSlider { key: "predelay"; fieldLabel: page.t("预延迟"); from: 0; to: 120; stepSize: 1; resetValue: 0; suffix: " ms" }
                                            FxSlider { key: "lowCut"; fieldLabel: page.t("低切"); from: 20; to: 500; stepSize: 5; resetValue: 20; suffix: " Hz" }
                                            FxSlider { key: "highCut"; fieldLabel: page.t("高切"); from: 1500; to: 20000; stepSize: 100; resetValue: 20000; suffix: " Hz" }
                                        }
                                    }
                                }
                            }
                        }
                        Loader {
                            active: page.tab === 3 || visited
                            property bool visited: false
                            onLoaded: visited = true
                            sourceComponent: ColumnLayout {
                                id: align
                                Layout.fillWidth: true; Layout.fillHeight: true
                                spacing: 8
                                RowLayout {
                                    Layout.fillWidth: true
                                    Button {
                                        leadingGlyph: "align_tracks"
                                        text: page.t("自动对齐")
                                        enabled: page.selectedId !== "instrumental" && !!page.selected.path
                                        onClicked: page.controller.alignStudioTrack(page.selectedId)
                                    }
                                    Small {
                                        Layout.fillWidth: true
                                        text: page.selectedId === "instrumental" ? page.t("伴奏是对齐参照，请先在左侧选择一条人声轨。")
                                            : page.t("可直接拖动歌声波形，或在下方毫秒框输入精确偏移（正值向后，负值向前）。")
                                    }
                                }
                                MixdownAlignment {
                                    Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 260
                                    theme: page.theme; controller: page.controller
                                    tracks: page.tracks.filter(row => row.id === "instrumental" || row.id === page.selectedId)
                                    selectedId: page.selectedId
                                    positionMs: page.controller.position; canSeek: page.view.canPlay
                                    canEdit: !page.view.busy
                                }
                            }
                        }
                    }
                }
            }
        }
        Rectangle {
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
                Tool {
                    objectName: "mixdownErrorRetry"
                    leadingGlyph: "refresh"
                    text: page.t("重试播放")
                    enabled: page.view.canPlay
                    onClicked: page.controller.togglePlay()
                }
                Tool {
                    objectName: "mixdownErrorAudioSettings"
                    leadingGlyph: "sliders"
                    text: page.t("音频设置")
                    onClicked: page.controller.openAudioSettings()
                }
                Tool {
                    objectName: "mixdownErrorFeedback"
                    leadingGlyph: "feedback"
                    text: page.t("诊断与反馈")
                    onClicked: page.controller.openDiagnostics()
                }
            }
            UiDivider { theme: page.theme; anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top }
        }
        UiDivider { visible: !page.theme.glassEnabled; theme: page.theme; Layout.fillWidth: true }
        Item {
            objectName: "mixdownFooter"
            Layout.fillWidth: true
            Layout.preferredHeight: page.theme.glassEnabled ? 48 : 44
            Layout.leftMargin: page.theme.glassEnabled ? 10 : 0
            Layout.rightMargin: page.theme.glassEnabled ? 10 : 0
            Layout.bottomMargin: page.theme.glassEnabled ? 8 : 0
            Layout.topMargin: page.theme.glassEnabled ? 4 : 0
            UiGlassSurface {
                anchors.fill: parent
                theme: page.theme
                elevated: page.theme.glassEnabled
                showShadow: page.theme.glassEnabled
                radius: page.theme.glassEnabled ? 18 : 0
                tintColor: page.theme.glassChrome
            }
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12
                spacing: 6
                Tool {
                    objectName: "mixdownPlayPause"
                    glyph: page.view.playing ? "pause" : "play"; text: page.t("播放 / 暂停")
                    selected: page.view.playing
                    helpText: page.withKey("播放 / 暂停", "mix_play", ["Space"])
                    Accessible.name: page.view.playing ? page.t("暂停") : page.t("播放")
                    enabled: page.view.canPlay
                    onClicked: page.controller.togglePlay()
                }
                Small {
                    font.family: page.theme.monoFont
                    font.features: ({"tnum": 1})
                    text: page.clock(page.controller.position) + " / " + page.clock(page.view.duration)
                }
                UiSlider {
                    id: progress
                    objectName: "mixSeek"
                    hoverFormatter: ms => page.playTime(ms) + " · " + page.t("回开头") + " (Home)"
                    theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 40; compact: true
                    wheelStepEnabled: false
                    from: 0; to: Math.max(1, page.view.duration)
                    value: page.controller.position
                    enabled: page.view.canPlay
                    Accessible.name: page.t("播放位置")
                    onPressedChanged: pressed ? page.controller.beginSeek() : page.controller.commitSeek(value)
                    onMoved: if (!pressed) page.controller.commitSeek(value)
                }
                Tool {
                    objectName: "mixdownLoop"
                    glyph: "loop"
                    text: page.t("循环选区"); selected: page.view.loop
                    enabled: page.view.canPlay
                    helpText: page.t("在试听范围内反复播放。")
                    onClicked: page.controller.setLoop(!page.view.loop)
                }
                Tool {
                    glyph: "sliders"; text: page.t("试听范围、总音量与目标响度")
                    onClicked: monitorControlsLoader.ensure().open()
                }
                Tool {
                    objectName: "mixdownGlobalCompare"
                    leadingGlyph: "headphones"
                    text: page.view.selection === "A" ? page.t("对比：正在听原声") : page.t("对比：混音后")
                    helpText: page.t("一键切换原声与混音效果，方便对比听感。")
                    selected: page.view.selection === "A"
                    onClicked: page.controller.toggleStudioBypass()
                }
                Tool {
                    objectName: "mixdownLoudnessMatch"
                    readonly property string matchState: (page.view.loudnessMatch || {}).status || ""
                    leadingGlyph: "activity"
                    text: matchState === "measuring" ? page.t("正在匹配响度…") : page.t("等音量对比")
                    helpText: page.t("对比原声与混音时自动拉齐音量，避免因声音变大产生好听错觉。")
                    selected: matchState === "ready" || matchState === "measuring"
                    enabled: selected || page.view.canMatchLoudness
                    onClicked: page.controller.toggleLoudnessMatch()
                }
                Tool {
                    visible: !!page.view.result && !page.view.resultStale
                    glyph: "folder"; text: page.t("打开混音目录")
                    onClicked: page.controller.openOutputFolder()
                }
                Tool {
                    visible: !!page.view.result && !page.view.resultStale
                    text: page.t("去做视频与发布"); trailingGlyph: "arrow_right"
                    onClicked: page.controller.openStudioDelivery()
                }
                Tool {
                    objectName: "mixdownLoudness"
                    font.features: ({"tnum": 1})
                    text: page.t("音量") + " " + page.valueText(page.reading.integrated_lufs, 1)
                        + " LUFS · " + page.t("防爆音峰值") + " " + page.valueText(page.reading.true_peak_dbtp, 1) + " dB"
                    selected: page.hot
                    selectedTint: page.theme.error
                    leadingGlyph: page.hot ? "issues" : ""
                    enabled: page.hot && typeof page.reading.true_peak_time_ms === "number"
                    helpText: page.t("目标响度") + " " + page.view.targetLufs + " LUFS"
                        + (page.hot ? " · " + page.t("点击跳到最高峰值") : "")
                    onClicked: page.controller.commitSeek(Math.round(page.reading.true_peak_time_ms))
                }
            }
        }
    }

    Loader {
        id: monitorControlsLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: UiDialog {
            id: monitorControls
            objectName: "mixMonitorControls"
            theme: page.theme
            parent: Overlay.overlay; anchors.centerIn: parent
            width: 440
            title: page.t("试听设置")
            standardButtons: Dialog.Close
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
                        from: 2; to: 30; value: Math.round(page.view.previewDuration || 12); editable: true
                        onValueModified: page.controller.setPreviewRange(page.view.previewStart, value)
                    }
                }
                Button { text: page.t("重置为 0–12 秒"); onClicked: page.controller.setPreviewRange(0, 12) }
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
                    detail: page.t("以目标值对照已测响度，方便决定是否调整混音。")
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
            parent: Overlay.overlay; anchors.centerIn: parent
            title: page.t("确认导出的声音")
            modal: true
            contentItem: ColumnLayout {
                spacing: 8
                Small {
                    Layout.preferredWidth: 460
                    wrapMode: Text.Wrap; elide: Text.ElideNone
                    text: (page.guards.has_solo_tracks ? page.t("有轨道处于独奏，按当前试听导出会省去其他轨。") + "\n" : "")
                        + (page.guards.global_bypass_active ? page.t("当前正在对比原声，按当前试听导出会绕过效果。") : "")
                }
                RowLayout {
                    Button {
                        text: page.t("取消")
                        onClicked: guardDialog.close()
                    }
                    Button {
                        text: page.t("仍按当前试听导出")
                        onClicked: { page.keepAudition = true; guardDialog.openAfterClosed(() => exportSettingsLoader.ensure().open()) }
                    }
                    Button {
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
        sourceComponent: UiDialog {
            id: exportSettings
            theme: page.theme
            parent: Overlay.overlay; anchors.centerIn: parent
            modal: true
            title: page.t("导出混音 WAV")
            standardButtons: Dialog.Ok | Dialog.Cancel
            contentItem: UiSegmentedControl {
                theme: page.theme; labels: [page.t("24-bit（推荐，无损）"), page.t("16-bit（体积较小）")]
                currentIndex: page.bits === 24 ? 0 : 1
                onActivated: index => page.bits = index === 0 ? 24 : 16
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
            parent: Overlay.overlay; anchors.centerIn: parent
            title: page.t("重置当前轨？")
            modal: true; standardButtons: Dialog.Ok | Dialog.Cancel
            contentItem: Small { text: page.t("恢复这一轨的音量、声像和效果设置。") }
            onAccepted: page.controller.resetStudioTrack(page.selectedId)
        }
    }
    Loader {
        id: presetSaveLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: UiDialog {
            id: presetSave
            theme: page.theme
            parent: Overlay.overlay; anchors.centerIn: parent
            title: page.t("保存混音预设")
            modal: true; standardButtons: Dialog.Ok | Dialog.Cancel
            onOpened: {
                presetName.clear()
                const btn = standardButton(Dialog.Ok)
                if (btn) btn.enabled = false
                presetName.forceActiveFocus()
            }
            contentItem: UiTextField {
                id: presetName; theme: page.theme; placeholderText: page.t("预设名称")
                onTextChanged: {
                    const btn = presetSave.standardButton(Dialog.Ok)
                    if (btn) btn.enabled = !!text.trim()
                }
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
        nameFilters: page.pickerTrack === "instrumental"
            ? [page.t("音频") + " (*.wav *.mp3 *.m4a *.flac *.aiff *.ogg)"] : ["WAV (*.wav)"]
        captureContext: () => page.pickerTrack
        onChosen: f => page.controller.chooseSource(chosenContext, f)
    }
    VwaFileDialog {
        id: reaperPicker
        title: page.t("导出 REAPER (.rpp)")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "rpp"
        nameFilters: ["REAPER (*.rpp)"]
        onChosen: f => page.controller.exportReaperProject(f)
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
