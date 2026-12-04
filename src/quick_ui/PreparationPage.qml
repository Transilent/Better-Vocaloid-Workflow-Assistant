import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Rectangle {
    id: page
    objectName: "preparationPage"
    required property QtObject theme
    required property QtObject controller
    readonly property var draft: controller.preparation
    readonly property var task: controller.preparationTask
    readonly property QtObject sources: controller.preparationSources
    readonly property var source: sources.view
    readonly property var engine: controller.preparationEngine
    readonly property var queue: controller.ux.prepQueue
    readonly property bool importing: draft.voice_mode === "import"
    readonly property bool projectMode: draft.target !== "separation"
    readonly property bool busy: controller.preparationBusy
    readonly property bool done: !busy && task.state === "done" && !!task.job
    readonly property bool locked: controller.workBusy
    readonly property bool canRetryCpu: !locked && task.can_retry
        && ["failed", "interrupted", "partial"].includes(task.state)
    readonly property var stages: task.stages || []
    readonly property var preview: draft.input_mode === "bilibili" ? source.sourcePreview || ({}) : ({})
    readonly property bool hasInput: importing ? !!(draft.imported_stems || {}).lead
        : draft.input_mode === "bilibili" ? isVideo(draft.source) : !!draft.music_path
    property bool showReference: false
    property bool showHarmony: false
    property bool showStems: false
    property string stemKey: "lead"
    color: theme.pageBackground ?? theme.bgBase
    clip: true

    function t(text) { return controller.text(text) }
    function isVideo(text) { return /\bBV1[A-Za-z0-9]{9}\b/.test(text || "") }
    function options(labels, values) { return labels.map((label, i) => ({label: t(label), value: values[i]})) }
    function indexOf(rows, value) { return Math.max(0, rows.findIndex(row => row.value === value)) }
    function name(path) { return String(path || "").replace(/\\/g, "/").split("/").pop() }
    function set(key, value) { controller.setPreparationField(key, value) }
    function offerLrc(url) {
        if (leadLyrics.text !== (draft.lyrics || ""))
            set("lyrics", leadLyrics.text)
        if (leadLyrics.text !== (draft.lyrics || "") || !sources.offerLocalLrc(url))
            return false
        showReference = true
        return true
    }
    function submitVideo(text) {
        const value = text.trim()
        if (!isVideo(value)) {
            if (value) controller.pushToast(t("请粘贴完整的 B 站 BV 号或视频链接。"), "warning")
            else if (draft.input_mode === "bilibili") set("source", "")
            return
        }
        if (importing) set("voice_mode", "dual")
        if (draft.input_mode !== "bilibili" || draft.source !== value) controller.resetPreparationResult()
        set("input_mode", "bilibili")
        set("source", value)
        sources.inspectVideo()
    }
    readonly property var componentPlan: controller.componentTaskPlan
    readonly property var missingItems: componentPlan.missingComponents || []
    readonly property bool missingChineseAsr: (componentPlan.missingIds || []).includes("chinese")
    readonly property var lyricsComponentIds: ["chinese", "tifa", "romaji_asr", "kashi_g2p"]
    readonly property bool skipLyrics: missingItems.some(row => lyricsComponentIds.includes(row.id))
    readonly property bool missingSeparator: !importing && engine.id !== "builtin"
        && (componentPlan.missingIds || []).includes(engine.id)
    readonly property bool canUseCoreOptions: missingItems.length > 0
        && (!missingSeparator || componentPlan.builtinReady)
        && missingItems.every(row => (missingSeparator && row.id === engine.id) || lyricsComponentIds.includes(row.id))
    readonly property bool canOfferQuickInstall: missingItems.every(row => row.id === engine.id || row.id === "chinese")
    readonly property bool needsComponents: !done && !task.can_retry && (hasInput || queue.length > 0)
        && missingItems.length > 0
    readonly property string componentSummary: missingItems.map(row => row.title).join(" · ")
    function reviewComponents() {
        controller.openStageTool("components", "processing")
        controller.setQuery("")
        if (missingItems.length) controller.selectComponent(missingItems[0].id)
    }
    function useCoreOptions() {
        if (missingSeparator) set("separator_model", "dual")
        if (skipLyrics) set("recognize_lyrics", false)
    }
    function begin() {
        if (projectMode && !(draft.project_formats || []).length)
            controller.pushToast(t("请选择至少一种虚拟歌手工程格式。"), "warning")
        else if (missingItems.length) {
            if (canUseCoreOptions && canOfferQuickInstall) missingComponentDialog.open()
            else reviewComponents()
        }
        else if (queue.length)
            controller.ux.startPrepQueue()
        else
            controller.startPreparation()
    }

    component Group: UiGroupedSection { theme: page.theme; Layout.fillWidth: true }
    function stepState(step) {
        if (step.state === "done") return "ready"
        if (step.state === "failed") return "error"
        if (step.key === task.current && busy) return "running"
        if (step.state === "skipped" || step.state === "cancelled" || step.state === "paused") return "warning"
        return "idle"
    }
    function stepStatus(step) {
        const label = ({ready:"已完成", error:"未完成", running:"正在处理", idle:"等待中",
            warning: step.state === "skipped" ? "已跳过" : step.state === "paused" ? "已暂停" : "已停止"})[stepState(step)]
        return t(label)
    }

    component Setting: UiSettingRow {
        theme: page.theme; Layout.fillWidth: true
        explainTruncation: true
    }
    component Action: UiButton {
        theme: page.theme
        explainTruncation: true
        helpText: leadingGlyph || trailingGlyph || disclosure >= 0 ? text : ""
    }
    component Caption: Label {
        id: caption
        property string fullText: ""
        Layout.fillWidth: true
        HoverHandler { id: captionHover; enabled: caption.truncated || !!caption.fullText }
        ToolTip.visible: captionHover.hovered && !!ToolTip.text
        ToolTip.delay: 500
        ToolTip.text: fullText || text
        color: page.theme.muted
        font.pixelSize: 12
        elide: Text.ElideRight
        textFormat: Text.PlainText
    }
    component Choice: UiComboBox {
        theme: page.theme; implicitWidth: 245
        ToolTip.visible: (hovered || visualFocus) && !!currentText
        ToolTip.delay: 500
        ToolTip.text: fieldLabel ? fieldLabel + " · " + currentText : currentText
    }
    component Toggle: UiCheckBox {
        property string helpText: text || Accessible.name
        ToolTip.visible: (hovered || visualFocus) && !!helpText
        ToolTip.delay: 500
        ToolTip.text: helpText
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 46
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
                anchors.centerIn: parent
                width: Math.min(820, parent.width - 32)
                spacing: 10
                Label { text: page.t("准备素材"); font.pixelSize: 18; font.bold: true; color: page.theme.text }
                Caption { text: page.t("分离人声伴奏，或扒谱生成虚拟歌手工程") }
                Action {
                    objectName: "openPreparationRecommendation"
                    enabled: !page.locked
                    leadingGlyph: "sparkles"
                    text: page.t("推荐方案…")
                    onClicked: recommendationDialog.open()
                }
                Action {
                    id: presetButton
                    objectName: "preparationPresetButton"
                    leadingGlyph: "layers"
                    trailingGlyph: "chevron_down"
                    enabled: !page.locked
                    text: page.t("准备方案")
                    helpText: page.t("切换常用准备方案，或把当前设置保存下来。")
                    onClicked: presets.open()
                }
            }
            UiDivider { theme: page.theme; anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom }
        }
        Flickable {
            id: scroll
            Layout.bottomMargin: page.busy ? 116 : 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: width
            contentHeight: form.implicitHeight + 36
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
            ColumnLayout {
                id: form
                objectName: "preparationForm"
                width: Math.min(820, scroll.width - 36)
                anchors.horizontalCenter: parent.horizontalCenter
                y: 18
                spacing: 14

                Group {
                    title: page.t("放入歌曲")
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.margins: 12
                        spacing: 9
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 74
                            radius: page.theme.radiusLg
                            color: mediaDrop.containsDrag ? page.theme.glassSelected
                                : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
                            border.width: mediaDrop.containsDrag ? 1.5 : 1
                            border.color: mediaDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
                            Rectangle {
                                visible: page.theme.glassEnabled
                                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                                height: 1; color: page.theme.glassSpecular
                            }
                            RowLayout {
                                anchors.fill: parent
                                anchors.margins: 12
                                spacing: 12
                                Rectangle {
                                    Layout.preferredWidth: 42; Layout.preferredHeight: 42
                                    radius: 11
                                    color: page.theme.glassSelected
                                    border.width: 1
                                    border.color: page.theme.dark ? Qt.rgba(0.68, 0.56, 1.0, 0.25) : Qt.rgba(0.39, 0.27, 0.83, 0.18)
                                    UiIcon {
                                        anchors.centerIn: parent
                                        width: 20; height: 20
                                        glyph: "music_note"; tint: page.theme.accent
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 2
                                    Caption {
                                        fullText: page.draft.input_mode === "local" ? page.draft.music_path || "" : ""
                                        font.bold: true; font.pixelSize: 14; color: page.theme.text
                                        elide: Text.ElideRight; textFormat: Text.PlainText
                                        text: page.importing ? page.t("使用已有分轨")
                                            : page.draft.input_mode === "local" && page.draft.music_name
                                                ? page.draft.music_name : page.t("拖入音频或视频")
                                    }
                                    Caption { text: page.t("可一次放入多首歌曲，也可粘贴 B 站链接。") }
                                }
                                Action {
                                    visible: page.draft.input_mode === "local" && !!page.draft.music_name
                                    enabled: !page.locked
                                    quiet: true
                                    glyph: "close"
                                    padding: 0
                                    implicitWidth: 32; implicitHeight: 32
                                    text: page.t("清除")
                                    onClicked: page.controller.clearMusic()
                                }
                                Action {
                                    objectName: "choosePreparationMusic"
                                    enabled: !page.locked
                                    leadingGlyph: "folder"
                                    text: page.t("选择本地文件…")
                                    onClicked: mediaDialog.open()
                                }
                            }
                            DropArea {
                                id: mediaDrop
                                anchors.fill: parent
                                enabled: !page.locked
                                onDropped: event => { if (event.hasUrls) page.controller.acceptPreparationFiles(event.urls) }
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            UiTextField {
                                id: videoInput
                                objectName: "preparationBilibiliInput"
                                Layout.fillWidth: true
                                theme: page.theme
                                leadingGlyph: "link"
                                enabled: !page.locked
                                placeholderText: page.t("粘贴 B 站 BV 号或视频链接…")
                                hoverEnabled: true
                                ToolTip.visible: hovered && !!text
                                ToolTip.delay: 500
                                ToolTip.text: text
                                text: page.draft.input_mode === "bilibili" ? page.draft.source || "" : ""
                                onTextEdited: previewTimer.restart()
                                onAccepted: { previewTimer.stop(); page.submitVideo(text) }
                                Timer {
                                    id: previewTimer
                                    interval: 460
                                    onTriggered: if (!videoInput.text || page.isVideo(videoInput.text)) page.submitVideo(videoInput.text)
                                }
                            }
                            Action {
                                objectName: "preparationPasteLink"
                                glyph: "clipboard"; text: page.t("粘贴")
                                enabled: videoInput.enabled && videoInput.canPaste
                                onClicked: videoInput.paste()
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            visible: page.draft.input_mode === "bilibili" && page.isVideo(page.draft.source)
                            Image {
                                Layout.preferredWidth: 65; Layout.preferredHeight: 38
                                visible: status === Image.Ready
                                source: page.preview.cover || ""
                                asynchronous: true
                                fillMode: Image.PreserveAspectCrop
                            }
                            Caption {
                                text: (page.preview.title || (page.source.busy ? page.t("正在读取视频资料…") : page.draft.source))
                                    + (page.preview.seconds ? " · " + Math.floor(page.preview.seconds / 60)
                                        + ":" + String(page.preview.seconds % 60).padStart(2, "0") : "")
                            }
                            Action {
                                visible: (page.source.downloads || []).length > 0
                                enabled: !page.locked
                                leadingGlyph: "refresh"
                                selected: !!page.source.selectedDownload
                                text: page.t("复用本地已有素材")
                                onClicked: page.sources.selectDownload(page.source.downloads[0].job)
                            }
                            Action {
                                quiet: true
                                enabled: !page.locked
                                glyph: "lock"
                                padding: 0
                                implicitWidth: 32; implicitHeight: 32
                                text: page.t("导入 Cookie…")
                                onClicked: cookies.open()
                            }
                        }
                        Action {
                            quiet: true
                            disclosure: page.showStems ? 1 : 0
                            text: page.t("已有分轨 WAV 导入")
                            onClicked: page.showStems = !page.showStems
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            visible: page.showStems
                            Repeater {
                                model: [{key: "lead", label: "人声干声 WAV"}, {key: "instrumental", label: "伴奏 WAV（可选）"},
                                        {key: "backing", label: "和声 WAV（可选）"}]
                                delegate: Setting {
                                    required property var modelData
                                    title: page.t(modelData.label)
                                    detail: page.name((page.draft.imported_stems || {})[modelData.key])
                                    helpText: (page.draft.imported_stems || {})[modelData.key] || ""
                                    action: Action {
                                        enabled: !page.locked
                                        leadingGlyph: "folder"
                                        text: page.t("选择 WAV…")
                                        onClicked: { page.stemKey = modelData.key; stems.open() }
                                    }
                                }
                            }
                            Action {
                                visible: page.importing
                                quiet: true
                                text: page.t("改用歌曲文件")
                                onClicked: page.set("voice_mode", "dual")
                            }
                        }
                    }
                }
                Group {
                    objectName: "preparationQueue"
                    visible: page.queue.length > 0
                    title: page.t("等待处理")
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: 12; Layout.rightMargin: 12
                        Caption { text: page.t("{0} 首待处理").replace("{0}", page.queue.length) }
                        Action {
                            objectName: "clearPreparationQueue"
                            quiet: true
                            text: page.t("清空队列")
                            helpText: page.t("移除所有等待歌曲，保留正在处理的歌曲。")
                            onClicked: page.controller.ux.clearPrepQueue()
                        }
                    }
                    Repeater {
                        model: page.queue.length
                        delegate: RowLayout {
                            id: queued
                            required property int index
                            readonly property var entry: page.queue[index] || ({})
                            Layout.fillWidth: true
                            Layout.leftMargin: 12; Layout.rightMargin: 12
                            Layout.preferredHeight: 39
                            spacing: 5
                            Caption {
                                fullText: queued.entry.music_path
                                text: queued.entry.fileName || queued.entry.title
                                color: page.theme.text
                            }
                            Action {
                                objectName: "preparationQueueUp_" + queued.index
                                quiet: true; glyph: "chevron_up"; text: page.t("上移")
                                enabled: queued.index > 0
                                onClicked: page.controller.ux.moveQueuedPreparation(queued.entry.id, -1)
                            }
                            Action {
                                objectName: "preparationQueueDown_" + queued.index
                                quiet: true; glyph: "chevron_down"; text: page.t("下移")
                                enabled: queued.index + 1 < page.queue.length
                                onClicked: page.controller.ux.moveQueuedPreparation(queued.entry.id, 1)
                            }
                            Action {
                                objectName: "preparationQueueRemove_" + queued.index
                                quiet: true; glyph: "close"; text: page.t("移出队列")
                                onClicked: page.controller.ux.removeQueuedPreparation(queued.entry.id)
                            }
                        }
                    }
                }
                Group {
                    objectName: "preparationStages"
                    visible: page.stages.length > 0 && (page.busy || page.task.can_retry)
                    title: page.t("准备进度")
                    Repeater {
                        model: page.stages
                        delegate: RowLayout {
                            required property var modelData
                            readonly property string tone: page.stepState(modelData)
                            objectName: "preparationStage_" + modelData.key
                            Layout.fillWidth: true
                            Layout.leftMargin: 12; Layout.rightMargin: 12
                            Layout.preferredHeight: 31
                            spacing: 8
                            UiStatusDot { theme: page.theme; state: parent.tone }
                            Caption { text: parent.modelData.label; color: page.theme.text }
                            UiBadge {
                                theme: page.theme
                                text: page.stepStatus(parent.modelData)
                                ink: parent.tone === "error" ? page.theme.error : parent.tone === "ready" ? page.theme.success : parent.tone === "warning" ? page.theme.warning : page.theme.muted
                            }
                        }
                    }
                    RowLayout {
                        visible: page.busy
                        Layout.fillWidth: true
                        Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 8; Layout.topMargin: 2
                        spacing: 7
                        Caption {
                            text: page.task.state === "pausing" ? page.t("正在等待当前安全断点并暂停，已完成步骤将保留…")
                                : page.task.state === "cancelling" ? page.t("正在取消，已完成步骤将保留…")
                                : page.t("可随时安全暂停并保留中间结果，稍后从断点继续。")
                        }
                        Action {
                            objectName: "pausePreparation"
                            enabled: page.task.state === "running"
                            text: page.task.state === "pausing" ? page.t("正在暂停…") : page.t("安全暂停")
                            helpText: page.t("在当前安全断点暂停并保留已完成步骤，后续可直接继续处理。")
                            onClicked: page.controller.pausePreparation()
                        }
                        Action {
                            objectName: "cancelPreparation"
                            quiet: true
                            enabled: page.task.state === "running" || page.task.state === "pausing"
                            text: page.t("取消")
                            onClicked: page.controller.cancelPreparation()
                        }
                    }
                }
                Group {
                    title: page.t("目标与输出")
                    Setting {
                        title: page.t("任务目标")
                        action: UiSegmentedControl {
                            objectName: "preparationTarget"
                            theme: page.theme
                            implicitWidth: 385
                            enabled: !page.locked
                            labels: ["分离 + 扒谱生成工程", "仅分离干声与伴奏"].map(page.t)
                            tooltips: ["同时生成可编辑的虚拟歌手工程。", "只生成独立的干声与伴奏文件。"].map(page.t)
                            currentIndex: page.projectMode ? 0 : 1
                            onActivated: index => page.set("target", index === 0 ? "midi" : "separation")
                        }
                    }
                    ColumnLayout {
                        objectName: "preparationProjectFormats"; visible: page.projectMode
                        Layout.fillWidth: true; Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.topMargin: 6; Layout.bottomMargin: 6; spacing: 8
                        RowLayout {
                            Layout.fillWidth: true
                            Label { text: page.t("工程格式"); color: page.theme.text; font.pixelSize: 13; font.weight: Font.Medium }
                            Item { Layout.fillWidth: true }
                            Toggle {
                                theme: page.theme; enabled: !page.locked; text: page.t("附带 LRC/SRT 歌词")
                                helpText: page.t("同时生成可在播放器和剪辑软件中使用的歌词文件。")
                                checked: page.draft.target === "subtitles"
                                onToggled: page.set("target", checked ? "subtitles" : "midi")
                            }
                        }
                        Flow {
                            Layout.fillWidth: true; spacing: 6
                            Repeater {
                                model: [
                                    {id: "svp", label: "SVP", tip: "Synthesizer V 工程"}, {id: "ustx", label: "USTX", tip: "OpenUtau 工程"},
                                    {id: "vpr", label: "VPR", tip: "VOCALOID 5/6 工程"}, {id: "vprx", label: "VPRX", tip: "VOCALOID 7 工程"},
                                    {id: "vsqx", label: "VSQX", tip: "VOCALOID 3/4 工程"},
                                    {id: "ufdata", label: "UFData", tip: "ACE Studio / UtaFormatix 交换格式"}, {id: "mid", label: "MIDI", tip: "标准 MIDI 乐谱（.mid）"},
                                    {id: "ust", label: "UST", tip: "UTAU 单轨工程"}, {id: "svip", label: "SVIP", tip: "X Studio 工程"},
                                    {id: "ccs", label: "CCS", tip: "CeVIO 工程"}, {id: "ds", label: "DS", tip: "DiffSinger 工程"},
                                    {id: "dspx", label: "DSPX", tip: "OpenVPI / DiffScope 工程"}, {id: "musicxml", label: "MusicXML", tip: "通用五线谱格式"}
                                ]
                                delegate: Action {
                                    required property var modelData; checkable: true; selected: checked; enabled: !page.locked
                                    checked: (page.draft.project_formats || []).includes(modelData.id)
                                    text: modelData.label; helpText: page.t(modelData.tip)
                                    onToggled: page.controller.setPreparationExportFormat("project_formats", modelData.id, checked)
                                }
                            }
                        }
                    }
                    Setting {
                        objectName: "preparationLyricSettings"
                        visible: page.projectMode
                        title: page.t("歌词选项")
                        detail: page.t("填写参考歌词时按词对齐，留空则自动识别写入。")
                        action: RowLayout {
                            implicitWidth: 360
                            Toggle {
                                theme: page.theme
                                helpText: page.t("根据参考歌词对齐，留空时自动识别。")
                                checked: !!page.draft.recognize_lyrics
                                enabled: !page.locked
                                text: page.t("写入歌词")
                                onToggled: page.set("recognize_lyrics", checked)
                            }
                            Choice {
                                fieldLabel: page.t("歌词语言")
                                Layout.fillWidth: true
                                Layout.preferredWidth: 128
                                enabled: !page.locked && page.draft.recognize_lyrics
                                model: page.controller.preparationLanguages
                                currentIndex: page.indexOf(model, page.draft.language)
                                onActivated: page.set("language", currentValue)
                            }
                            Choice {
                                fieldLabel: page.t("中文歌词格式")
                                Layout.fillWidth: true
                                Layout.preferredWidth: 110
                                enabled: !page.locked && page.draft.recognize_lyrics && page.draft.language === "zh"
                                model: page.options(["汉字", "拼音"], ["hanzi", "pinyin"])
                                currentIndex: page.indexOf(model, page.draft.zh_lyric_mode)
                                onActivated: page.set("zh_lyric_mode", currentValue)
                            }
                        }
                    }
                    Setting {
                        visible: !page.importing
                        title: page.t("人声拆分")
                        action: Choice {
                            enabled: !page.locked
                            model: page.options(["主唱 + 和声（双轨）", "合并人声（单轨）"], ["dual", "single"])
                            currentIndex: page.draft.voice_mode === "single" ? 1 : 0
                            onActivated: page.set("voice_mode", currentValue)
                        }
                    }
                    Setting {
                        visible: !page.importing
                        title: page.t("分离引擎")
                        detail: page.draft.voice_mode === "single"
                            ? page.t("分离后将主唱与和声合并为一轨。") : ""
                        action: RowLayout {
                            implicitWidth: 365
                            Choice {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 240
                                enabled: !page.locked
                                model: page.options(["BS-RoFormer（推荐）", "Karaoke 2（轻量快速）", "BS-RoFormer ONNX（AMD WebGPU）"],
                                                    ["roformer", "dual", "roformer_onnx"])
                                currentIndex: page.indexOf(model, page.draft.separator_model)
                                onActivated: page.set("separator_model", currentValue)
                            }
                            Action {
                                enabled: !page.locked
                                visible: page.engine.installable
                                leadingGlyph: "plus"
                                text: page.t("一键安装") + (page.engine.bytes
                                    ? " (" + Math.ceil(page.engine.bytes / 1048576) + " MB)" : "")
                                onClicked: page.controller.installPreparationComponent(page.engine.id)
                            }
                        }
                    }
                    Setting {
                        visible: page.missingChineseAsr
                        title: page.t("中文歌词识别模型尚未安装")
                        detail: page.t("可立即安装，或先关闭“写入歌词”用内置模型直接生成纯音高工程。")
                        action: RowLayout {
                            spacing: 6
                            Action {
                                enabled: !page.locked
                                quiet: true
                                text: page.t("暂不写歌词")
                                onClicked: page.set("recognize_lyrics", false)
                            }
                            Action {
                                enabled: !page.locked
                                text: page.t("安装歌词识别模型")
                                onClicked: page.controller.installPreparationComponent("chinese")
                            }
                        }
                    }
                }
                Group {
                    id: referenceSection
                    objectName: "preparationReferenceLyrics"
                    visible: page.projectMode
                    DropArea {
                        parent: referenceSection.surface
                        objectName: "preparationLrcDrop"
                        anchors.fill: parent
                        enabled: referenceSection.visible && !page.locked
                        onEntered: drag => {
                            drag.accepted = drag.hasUrls && drag.urls.length === 1
                                && page.sources.isLocalLrc(drag.urls[0])
                        }
                        onDropped: drop => {
                            if (drop.hasUrls && drop.urls.length === 1 && page.offerLrc(drop.urls[0]))
                                drop.acceptProposedAction()
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.margins: 6
                        Action {
                            Layout.fillWidth: true
                            leftAligned: true; quiet: true
                            disclosure: page.showReference ? 1 : 0
                            text: page.t("提供参考歌词（可选 · 留空自动识别）")
                            onClicked: page.showReference = !page.showReference
                        }
                        Action {
                            quiet: true; leadingGlyph: "search"
                            enabled: !page.locked
                            objectName: "searchPreparationLyrics"
                            text: page.t("搜网易云歌词")
                            onClicked: {
                                page.showReference = true
                                sourceDialog.openPane("lyrics", page.draft.lyrics_lookup || page.preview.title
                                    || page.controller.songs.current.title || page.draft.music_name.replace(/\.[^.]+$/, ""))
                            }
                        }
                    }
                    ColumnLayout {
                        visible: page.showReference
                        Layout.fillWidth: true
                        Layout.margins: 12
                        Action {
                            objectName: "importLeadLyrics"
                            text: page.t("导入本地歌词文件…")
                            enabled: !page.locked
                            onClicked: { localLyrics.voice = "lead"; localLyrics.open() }
                        }
                        Caption { text: page.t("在此处拖入一个 .lrc 文件，填入主唱歌词。") }
                        ScrollView {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 122
                            UiTextArea {
                                id: leadLyrics
                                objectName: "preparationLeadLyrics"
                                theme: page.theme
                                color: page.theme.text
                                wrapMode: TextEdit.Wrap
                                placeholderText: page.t("粘贴主唱参考歌词…")
                                enabled: !page.locked
                                text: page.draft.lyrics || ""
                                onTextChanged: if (text !== (page.draft.lyrics || "")) page.sources.cancelLocalLrc()
                                onActiveFocusChanged: if (!activeFocus && text !== page.draft.lyrics) page.set("lyrics", text)
                            }
                        }
                        ColumnLayout {
                            id: lrcPreview
                            readonly property var candidate: page.sources.localLrcPreview
                            visible: !!candidate.text
                            Layout.fillWidth: true
                            Caption {
                                text: page.t("预览 LRC 歌词") + " · " + (lrcPreview.candidate.name || "")
                                font.bold: true
                            }
                            Caption { text: page.t("只略过明确标注的译文。未标注的行会保留，请核对。") }
                            ScrollView {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 122
                                UiTextArea {
                                    objectName: "preparationLrcPreview"
                                    theme: page.theme
                                    color: page.theme.text
                                    readOnly: true
                                    wrapMode: TextEdit.Wrap
                                    text: lrcPreview.candidate.text || ""
                                }
                            }
                            RowLayout {
                                Action {
                                    objectName: "cancelPreparationLrc"
                                    text: page.t("取消")
                                    onClicked: page.sources.cancelLocalLrc()
                                }
                                Action {
                                    objectName: "replacePreparationLrc"
                                    text: page.t("替换主唱歌词")
                                    enabled: !page.locked
                                    onClicked: page.sources.replaceLocalLrc()
                                }
                            }
                        }
                        Action {
                            quiet: true; leadingGlyph: "plus"
                            text: page.t("补充和声歌词")
                            onClicked: page.showHarmony = !page.showHarmony
                        }
                        Action {
                            visible: page.showHarmony
                            text: page.t("导入本地和声歌词…")
                            enabled: !page.locked
                            onClicked: { localLyrics.voice = "backing"; localLyrics.open() }
                        }
                        ScrollView {
                            visible: page.showHarmony
                            Layout.fillWidth: true
                            Layout.preferredHeight: 100
                            UiTextArea {
                                theme: page.theme
                                color: page.theme.text
                                wrapMode: TextEdit.Wrap
                                placeholderText: page.t("粘贴和声参考歌词…")
                                enabled: !page.locked
                                text: page.draft.backing_lyrics || ""
                                onActiveFocusChanged: if (!activeFocus && text !== page.draft.backing_lyrics) page.set("backing_lyrics", text)
                            }
                        }
                    }
                }
                Group {
                    UiInspectorSection {
                        Layout.fillWidth: true
                        theme: page.theme
                        title: page.t("高级选项")
                        expanded: false
                        Setting {
                            title: page.t("手动指定 BPM")
                            detail: page.t("留空自动测速。")
                            action: UiTextField {
                                theme: page.theme; implicitWidth: 150; enabled: !page.locked
                                placeholderText: page.t("自动")
                                text: page.draft.bpm || ""
                                onEditingFinished: page.set("bpm", text)
                            }
                        }
                        Setting {
                            visible: page.projectMode
                            title: page.t("写入连续音高曲线")
                            action: UiCheckBox {
                                theme: page.theme; implicitWidth: 35; enabled: !page.locked
                                checked: !!page.draft.export_pitch
                                onToggled: page.set("export_pitch", checked)
                            }
                        }
                        Setting {
                            visible: !page.importing && page.draft.voice_mode !== "single" && page.draft.separator_model !== "dual"
                            title: page.t("独立主唱精修")
                            action: UiCheckBox {
                                theme: page.theme; implicitWidth: 35; enabled: !page.locked
                                checked: page.draft.separation_flow === "independent"
                                onToggled: page.set("separation_flow", checked ? "independent" : "cascade")
                            }
                        }
                        Setting {
                            title: page.t("分轨导出格式")
                            action: RowLayout {
                                implicitWidth: 155
                                Repeater {
                                    model: ["wav", "flac"]
                                    delegate: Action {
                                        required property string modelData
                                        text: modelData.toUpperCase()
                                        enabled: !page.locked
                                        checkable: true
                                        checked: (page.draft.audio_formats || []).includes(modelData)
                                        selected: checked
                                        onToggled: page.controller.setPreparationExportFormat("audio_formats", modelData, checked)
                                    }
                                }
                            }
                        }
                        Setting {
                            title: page.t("本次单独指定输出目录")
                            helpText: page.draft.output_directory || ""
                            detail: page.draft.output_directory || page.t("使用设置中的默认工程目录")
                            action: RowLayout {
                                spacing: 6
                                Action {
                                    objectName: "resetPreparationOutputButton"
                                    visible: !!page.draft.output_directory
                                    quiet: true; enabled: !page.locked
                                    glyph: "refresh"
                                    padding: 0
                                    implicitWidth: 32; implicitHeight: 32
                                    text: page.t("恢复默认")
                                    onClicked: page.controller.resetPreparationOutput()
                                }
                                Action {
                                    leadingGlyph: "folder"; enabled: !page.locked
                                    text: page.t("更改目录…")
                                    onClicked: output.open()
                                }
                            }
                        }
                    }
                }
            }
        }
        Rectangle {
            objectName: "preparationActionBar"
            visible: !page.busy
            Layout.fillWidth: true
            Layout.preferredHeight: Math.max(54, preparationActions.implicitHeight + 14)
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
                id: preparationActions
                anchors.centerIn: parent
                width: Math.min(820, parent.width - 32)
                spacing: 7
                Caption {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    color: page.done ? page.theme.success
                        : page.task.state === "failed" ? page.theme.error
                        : page.task.state === "paused" ? page.theme.warning
                        : page.theme.text
                    text: page.done ? page.t("已完成")
                        : page.task.state === "paused" ? page.t("已安全暂停，已完成的中间步骤已保留，可随时继续。")
                        : page.task.state === "failed" ? (page.task.recovery_message
                            || page.t("准备未完成。可用 CPU 重试，或检查素材和模型。"))
                        : page.needsComponents ? page.t("当前方案缺少 {0}。").replace("{0}", page.componentSummary)
                        : page.t("当前算力") + " · " + page.controller.shellStatus.accelerator
                            + (!page.hasInput ? " · " + page.t("请先放入歌曲") : "")
                }
                Action {
                    objectName: "preparationReviewComponents"
                    visible: page.needsComponents
                    enabled: !page.locked
                    quiet: true
                    leadingGlyph: "nav_components"
                    text: page.t("查看所需组件")
                    onClicked: page.reviewComponents()
                }
                Action {
                    objectName: "preparationUseCoreOptions"
                    visible: page.needsComponents && page.canUseCoreOptions
                    enabled: !page.locked
                    quiet: true
                    text: page.t("改用内置选项")
                    onClicked: page.useCoreOptions()
                }
                Action {
                    visible: !page.done && !page.canRetryCpu && !page.needsComponents
                    quiet: true; glyph: "sliders"
                    padding: 0
                    implicitWidth: 34; implicitHeight: 34
                    text: page.t("去设置调整")
                    onClicked: page.controller.openSettingsTab("hardware")
                }
                Action {
                    visible: page.done && page.projectMode
                    quiet: true; leadingGlyph: "nav_tuning"; trailingGlyph: "arrow_right"
                    text: page.t("去虚拟歌手调音"); enabled: !page.locked
                    onClicked: page.controller.openPreparedIn("tuning")
                }
                Action {
                    visible: page.done
                    quiet: true; leadingGlyph: "nav_chorus"; trailingGlyph: "arrow_right"
                    text: page.t("去人声修音"); enabled: !page.locked
                    onClicked: page.controller.openPreparedIn("chorus")
                }
                Action {
                    visible: page.done
                    quiet: true; leadingGlyph: "nav_mixdown"; trailingGlyph: "arrow_right"
                    text: page.t("去混音"); enabled: !page.locked
                    onClicked: page.controller.openPreparedIn("audio_mixdown")
                }
                Action {
                    visible: page.done
                    glyph: "folder"
                    padding: 0
                    implicitWidth: 34; implicitHeight: 34
                    text: page.t("打开目录")
                    onClicked: page.controller.openPreparationFolder()
                }
                Action {
                    visible: page.done && page.queue.length > 0
                    quiet: true; leadingGlyph: "play"
                    text: page.t("继续处理下一首")
                    onClicked: page.begin()
                }
                Action {
                    objectName: "retryPreparationCpu"
                    visible: page.canRetryCpu
                    leadingGlyph: "refresh"
                    text: page.t("改用 CPU 重试")
                    helpText: page.t("继续原来的歌曲，从未完成的步骤改用 CPU，保留已完成的文件。")
                    onClicked: page.controller.retryPreparation(true)
                }
                Action {
                    objectName: "startPreparation"
                    visible: !page.busy && !page.done
                    primary: true
                    enabled: !page.locked && (page.task.can_retry || page.hasInput || page.queue.length > 0)
                    leadingGlyph: "play"
                    text: page.task.can_retry
                        ? (["paused", "partial", "cancelled"].includes(page.task.state) ? page.t("继续处理") : page.t("重新准备"))
                        : page.queue.length ? page.t("开始排队处理（{0} 首）").replace("{0}", page.queue.length) : page.t("开始准备")
                    onClicked: if (page.task.can_retry) page.controller.retryPreparation(false); else page.begin()
                }
            }
            UiDivider { theme: page.theme; anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top }
        }
    }
    FileDialog {
        id: localLyrics; objectName: "preparationLocalLyricsDialog"; property string voice: "lead"; title: page.t("选择歌词文件")
        nameFilters: [page.t("歌词文件") + " (*.lrc *.txt *.yrc)"]
        onAccepted: {
            const v = voice, f = selectedFile
            if (v === "lead" && page.sources.isLocalLrc(f))
                page.offerLrc(f)
            else
                Qt.callLater(() => page.controller.importLyrics(v, f))
        }
    }
    FileDialog {
        id: mediaDialog; title: page.t("选择本地歌曲或视频"); fileMode: FileDialog.OpenFiles
        nameFilters: [page.t("音频与视频") + " (*.wav *.mp3 *.flac *.m4a *.mp4 *.mkv *.mov *.aac *.ogg *.webm)"]
        onAccepted: { const files = Array.from(selectedFiles); Qt.callLater(() => page.controller.acceptPreparationFiles(files)) }
    }
    FileDialog {
        id: stems; title: page.t("选择分轨 WAV"); nameFilters: ["WAV (*.wav)"]
        onAccepted: {
            const key = page.stemKey, f = selectedFile, wasImporting = page.importing
            Qt.callLater(() => {
                page.controller.resetPreparationResult()
                if (!wasImporting && key === "lead") { page.set("input_mode", "local"); page.controller.clearMusic() }
                page.controller.chooseStem(key, f)
                if ((page.controller.preparation.imported_stems || {}).lead) page.set("voice_mode", "import")
            })
        }
    }
    FileDialog {
        id: cookies; title: page.t("选择 B 站 Cookie 文件"); nameFilters: [page.t("文本文件") + " (*.txt)"]
        onAccepted: { const f = selectedFile; Qt.callLater(() => page.sources.importDownloadCookies(f)) }
    }
    FolderDialog { id: output; title: page.t("选择本次输出目录"); onAccepted: { const d = selectedFolder; Qt.callLater(() => page.controller.chooseOutput(d)) } }
    PreparationSourcesDialog { id: sourceDialog; theme: page.theme; controller: page.sources }
    UiDialog {
        id: recommendationDialog
        objectName: "preparationRecommendationDialog"
        readonly property var plan: page.sources.recommendation
        readonly property var alternate: plan.alternative || ({})
        theme: page.theme
        title: page.t("推荐准备方案")
        width: Math.min(parent ? parent.width - 36 : 650, Math.round(650 * theme.scale))
        height: Math.min(parent ? parent.height - 36 : 560, Math.round(560 * theme.scale))
        onClosed: page.sources.clearRecommendation()
        contentItem: ColumnLayout {
            spacing: 8
            Setting {
                title: page.t("常用演唱语言")
                action: Choice {
                    id: preferredLanguage
                    objectName: "recommendationLanguage"
                    fieldLabel: page.t("常用演唱语言")
                    enabled: !recommendationDialog.plan.busy
                    model: page.options(["不确定", "混合语言"], ["unsure", "mixed"]).concat(page.controller.preparationLanguages)
                    onActivated: page.sources.clearRecommendation()
                }
            }
            Setting {
                title: page.t("处理偏好")
                action: Choice {
                    id: preferredPriority
                    objectName: "recommendationPriority"
                    fieldLabel: page.t("处理偏好")
                    enabled: !recommendationDialog.plan.busy
                    model: page.options(["速度优先", "平衡", "质量优先"], ["speed", "balanced", "quality"])
                    currentIndex: 1
                    onActivated: page.sources.clearRecommendation()
                }
            }
            ScrollView {
                id: recommendationDetails
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                ColumnLayout {
                    width: recommendationDetails.availableWidth
                    spacing: 8
                    RecommendationText {
                        objectName: "preparationRecommendationName"
                        visible: !!text
                        text: recommendationDialog.plan.name || ""
                        font.bold: true
                    }
                    RecommendationText {
                        visible: !!text
                        text: recommendationDialog.plan.busy ? page.t("正在读取本机组件和硬件…")
                            : recommendationDialog.plan.error || recommendationDialog.plan.resources || ""
                    }
                    Repeater {
                        model: recommendationDialog.plan.reasons || []
                        delegate: RecommendationText { required property string modelData; text: modelData }
                    }
                    RecommendationText {
                        objectName: "preparationRecommendationMissing"
                        visible: !!text
                        text: (recommendationDialog.plan.missing || []).length
                            ? page.t("核心组件或运行条件待补齐").concat(" · ", recommendationDialog.plan.missing.join(" · ")) : ""
                    }
                    RecommendationText {
                        visible: !!text
                        text: (recommendationDialog.plan.missingLyrics || []).length
                            ? page.t("待补歌词组件").concat(" · ", recommendationDialog.plan.missingLyrics.join(" · ")) : ""
                    }
                    RecommendationText {
                        visible: !!recommendationDialog.plan.name
                        text: (recommendationDialog.plan.changes || []).length
                            ? page.t("确认后应用到当前草稿的改动") : page.t("当前设置与此方案一致。")
                        font.bold: true
                    }
                    Repeater {
                        model: recommendationDialog.plan.changes || []
                        delegate: RecommendationText { required property string modelData; text: modelData }
                    }
                    RecommendationText {
                        visible: !!recommendationDialog.alternate.title
                        font.bold: true
                        text: page.t("质量优先备选")
                    }
                    RecommendationText {
                        visible: !!recommendationDialog.alternate.title
                        text: [recommendationDialog.alternate.title, recommendationDialog.alternate.device,
                               recommendationDialog.alternate.precision].filter(v => !!v).join(" · ")
                    }
                    RecommendationText {
                        visible: !!recommendationDialog.alternate.title
                        text: recommendationDialog.alternate.condition || ""
                    }
                    RecommendationText {
                        visible: !!recommendationDialog.alternate.title
                        text: recommendationDialog.alternate.installed ? page.t("组件已安装")
                            : (recommendationDialog.alternate.downloadLabel || "") + " "
                                + (recommendationDialog.alternate.space_ok ? "" : page.t("安装空间不足或未确认。"))
                    }
                }
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Action { text: page.t("关闭"); onClicked: recommendationDialog.close() }
                Action {
                    objectName: "calculatePreparationRecommendation"
                    text: page.t("查看推荐")
                    enabled: !page.locked
                    onClicked: page.sources.recommendPreparation(preferredLanguage.currentValue, preferredPriority.currentValue)
                }
                Action {
                    objectName: "applyPreparationRecommendation"
                    text: page.t("应用到当前草稿")
                    primary: true
                    enabled: !!recommendationDialog.plan.canApply && !page.locked
                    onClicked: if (page.sources.applyRecommendation()) recommendationDialog.close()
                }
            }
        }
    }

    component RecommendationText: Label {
        Layout.fillWidth: true
        color: page.theme.text
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
    }
    UiMenu {
        id: presets
        objectName: "preparationPresetsMenu"
        parent: presetButton
        y: presetButton.height + 4
        theme: page.theme
        Repeater {
            model: page.controller.preparationPresets
            delegate: MenuItem {
                required property var modelData
                text: modelData.name
                onTriggered: page.controller.applyPreparationPreset(modelData.key)
            }
        }
        MenuSeparator {}
        MenuItem { text: page.t("将当前设置存为准备方案…"); onTriggered: savePreset.open() }
        MenuItem { text: page.t("恢复默认设置"); onTriggered: page.controller.resetPreparationOptions() }
    }
    UiDialog {
        id: savePreset
        theme: page.theme
        title: page.t("保存准备方案")
        standardButtons: Dialog.Ok | Dialog.Cancel
        onOpened: {
            presetName.clear()
            const button = standardButton(Dialog.Ok)
            if (button) button.enabled = false
            presetName.forceActiveFocus()
        }
        UiTextField {
            id: presetName
            theme: page.theme
            placeholderText: page.t("准备方案名称")
            onTextChanged: {
                const button = savePreset.standardButton(Dialog.Ok)
                if (button) button.enabled = !!text.trim()
            }
        }
        onAccepted: page.controller.savePreparationPreset(presetName.text.trim())
    }
    UiDialog {
        id: missingComponentDialog
        objectName: "preparationMissingComponentDialog"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: 460
        theme: page.theme
        modal: true
        title: page.t("当前选项需要可选组件")
        contentItem: ColumnLayout {
            spacing: 10
            Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                color: page.theme.text
                font.pixelSize: 13
                text: (page.missingSeparator ? page.t("• 当前所选分离引擎尚未安装（可切换为内置 Karaoke 2 立即运行）。") + "\n" : "")
                    + (page.missingChineseAsr ? page.t("• 中文自动歌词识别需要 Qwen3-ASR 组件（也可先关闭“写入歌词”直接扒谱生成工程）。") : "")
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                Action {
                    text: page.t("取消")
                    onClicked: missingComponentDialog.close()
                }
                Item { Layout.fillWidth: true }
                Action {
                    text: page.t("安装所需组件")
                    onClicked: {
                        const targetId = page.missingSeparator ? page.engine.id : "chinese"
                        missingComponentDialog.close()
                        page.controller.installPreparationComponent(targetId)
                    }
                }
                Action {
                    objectName: "preparationContinueWithCore"
                    primary: true
                    text: page.t("用内置选项立即开始")
                    onClicked: {
                        page.useCoreOptions()
                        missingComponentDialog.close()
                        if (page.queue.length) page.controller.ux.startPrepQueue()
                        else page.controller.startPreparation()
                    }
                }
            }
        }
    }
}
