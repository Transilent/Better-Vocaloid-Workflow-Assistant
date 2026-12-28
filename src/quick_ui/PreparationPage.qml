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
    readonly property var preparedStyle: controller.preparationStyleProfile
    readonly property var preparedDiagnostics: controller.preparationDiagnostics
    readonly property int preparedReviewHighCount: Number(preparedDiagnostics.reviewHighCount || 0)
    readonly property int preparedReviewSecondaryCount: Number(preparedDiagnostics.reviewSecondaryCount || 0)
    readonly property bool preparedHasReviewTarget: preparedDiagnostics.hasReviewTarget === true
    readonly property QtObject sources: controller.preparationSources
    readonly property var source: sources.view
    readonly property var engine: controller.preparationEngine
    readonly property var dereverb: controller.preparationDereverb
    readonly property var queue: injecting ? [] : controller.ux.prepQueue
    readonly property bool injecting: draft.preparation_mode === "inject"
    readonly property var receipt: task.injection_receipt || ({})
    readonly property bool injected: done && !!receipt.available
    readonly property bool injectionReady: !!draft.score_path && (draft.injection_pitch
        || (draft.injection_controls || []).some(key => draft["injection_reference_" + key]))
    onInjectedChanged: if (injected) Qt.callLater(() => workflow.flickable.contentY = 0)
    readonly property bool importing: draft.voice_mode === "import"
    readonly property bool projectMode: !injecting && draft.target !== "separation"
    readonly property bool busy: controller.preparationBusy
    readonly property bool done: !busy && task.state === "done" && !!task.job
    readonly property bool draftChangedAfterDone: done
        && Number(task.completed_draft_revision ?? -1) >= 0
        && Number(task.completed_draft_revision) !== Number(draft.revision || 0)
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
    property bool showMoreFormats: false
    property bool _pendingRedo: false
    property int _lastExtraSelectedCount: 0
    property string stemKey: "lead"
    readonly property var coreProjectFormats: [
        {id: "svp", label: "SVP · SynthV", shortName: "SVP", tip: "Synthesizer V 工程"},
        {id: "ustx", label: "USTX · OpenUtau", shortName: "USTX", tip: "OpenUtau 工程"},
        {id: "vpr", label: "VPR · V5/V6", shortName: "VPR", tip: "VOCALOID 5/6 工程"},
        {id: "vsqx", label: "VSQX · V3/V4", shortName: "VSQX", tip: "VOCALOID 3/4 工程"},
        {id: "acep", label: "ACEP · ACE", shortName: "ACEP", tip: "ACE Studio 工程"},
        {id: "mid", label: "MIDI", shortName: "MIDI", tip: "标准 MIDI 乐谱（.mid）"}
    ]
    readonly property var extraProjectFormats: [
        {id: "vprx", label: "VPRX · V7", shortName: "VPRX", tip: "VOCALOID 7 工程"},
        {id: "tlpx", label: "TLPX · TuneLab", shortName: "TLPX", tip: "TuneLab 工程"},
        {id: "ufdata", label: "UFData", shortName: "UFData", tip: "ACE Studio / UtaFormatix 交换格式"},
        {id: "ust", label: "UST · UTAU", shortName: "UST", tip: "UTAU 单轨工程"},
        {id: "svip", label: "SVIP · X Studio", shortName: "SVIP", tip: "X Studio 工程"},
        {id: "ccs", label: "CCS · CeVIO", shortName: "CCS", tip: "CeVIO 工程"},
        {id: "ds", label: "DS · DiffSinger", shortName: "DS", tip: "DiffSinger 工程"},
        {id: "dspx", label: "DSPX · OpenVPI", shortName: "DSPX", tip: "OpenVPI / DiffScope 工程"},
        {id: "musicxml", label: "MusicXML", shortName: "MusicXML", tip: "通用五线谱格式"}
    ]
    readonly property var selectedFormats: injecting
        ? (draft.score_path ? [draft.score_path.split(".").pop().toLowerCase()] : [])
        : draft.project_formats || []
    readonly property int extraSelectedCount: extraProjectFormats.filter(f => selectedFormats.includes(f.id)).length
    onExtraSelectedCountChanged: {
        if (extraSelectedCount > _lastExtraSelectedCount) showMoreFormats = true
        _lastExtraSelectedCount = extraSelectedCount
    }
    Component.onCompleted: {
        _lastExtraSelectedCount = extraSelectedCount
        if (extraSelectedCount > 0) showMoreFormats = true
    }
    readonly property var paramCapableIds: ["svp", "ustx", "acep", "vpr", "vprx", "vsqx"]
    readonly property var notesOnlyIds: ["mid", "musicxml"]
    readonly property var selectedParamFormats: selectedFormats.filter(id => paramCapableIds.includes(id))
    readonly property bool hasPitchFormat: selectedFormats.length === 0
        || selectedFormats.some(id => !notesOnlyIds.includes(id))
    readonly property bool hasParamFormat: selectedParamFormats.length > 0
    readonly property bool sv2Selected: selectedFormats.includes("svp")
        && (draft.svp_version || "sv1_compat") === "sv2_native"
    readonly property var nonParamSelectedNames: selectedFormats
        .filter(id => !paramCapableIds.includes(id))
        .map(id => formatShortName(id))
    function formatShortName(id) {
        const hit = coreProjectFormats.find(f => f.id === id) || extraProjectFormats.find(f => f.id === id)
        return hit ? hit.shortName : String(id || "").toUpperCase()
    }
    function paramMatches(supportedIds) {
        return selectedParamFormats.filter(id => supportedIds.includes(id))
    }
    function paramScopeSuffix(supportedIds) {
        const hits = paramMatches(supportedIds)
        if (!hits.length || hits.length === selectedParamFormats.length) return ""
        const names = hits.map(id => formatShortName(id)).join("/")
        return " · " + t("仅 {0}").replace("{0}", names)
    }
    color: theme.pageBackground ?? theme.bgBase
    clip: true

    function t(text) { return controller.text(text) }
    function isVideo(text) { return /\bBV1[A-Za-z0-9]{9}\b/.test(text || "") }
    function options(labels, values) { return labels.map((label, i) => ({label: t(label), value: values[i]})) }
    function indexOf(rows, value) { return Math.max(0, rows.findIndex(row => row.value === value)) }
    function name(path) { return String(path || "").replace(/\\/g, "/").split("/").pop() }
    function set(key, value) { controller.setPreparationField(key, value) }
    function offerLrc(url) {
        if (lyrics.lyricsText !== (draft.lyrics || ""))
            set("lyrics", lyrics.lyricsText)
        if (lyrics.lyricsText !== (draft.lyrics || "") || !sources.offerLocalLrc(url))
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
    readonly property var coreStarter: controller.coreStarterSetup
    readonly property var activeBundle: controller.activeBundleOperation
    readonly property bool isInstallingStarter: !!activeBundle.active && String(activeBundle.id || "").startsWith("starter_")
    readonly property var starterOperation: isInstallingStarter
        ? controller.activeOperations.find(row => row.kind === "component") || ({}) : ({})
    property bool starterDismissed: false
    readonly property var missingItems: componentPlan.missingComponents || []
    readonly property bool missingWorld: (componentPlan.missingIds || []).includes("expression")
    readonly property var expressionTiers: ["notes_only", "pitch_only", "full_reference"]
    readonly property bool fullReference: draft.expression_tier === "full_reference"
    readonly property bool missingChineseAsr: (componentPlan.missingIds || []).includes("chinese")
    readonly property var lyricsComponentIds: ["chinese", "tifa", "romaji_asr", "kashi_g2p"]
    readonly property var separatorComponentIds: ["duality_kara2", "roformer_onnx", "roformer"]
    readonly property bool skipLyrics: missingItems.some(row => lyricsComponentIds.includes(row.id))
    readonly property bool missingSeparator: !importing && engine.id !== "builtin"
        && (componentPlan.missingIds || []).some(id => separatorComponentIds.includes(id))
    readonly property bool canUseCoreOptions: missingItems.length > 0
        && (!missingSeparator || componentPlan.builtinReady)
        && missingItems.every(row =>
            (missingSeparator && separatorComponentIds.includes(row.id))
            || lyricsComponentIds.includes(row.id)
            || (row.id === "expression" && (injecting || fullReference)))
    readonly property bool canOfferQuickInstall: missingItems.length > 0 && (
        missingItems.some(row => !!row.canInstall)
        || missingItems.every(row =>
            separatorComponentIds.includes(row.id) || row.id === "chinese" || row.id === "expression"))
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
        if (missingWorld && injecting) {
            set("injection_pitch", true)
            for (const key of draft.injection_controls || [])
                if (key !== "dynamics") set("injection_reference_" + key, false)
        } else if (missingWorld && fullReference) set("expression_tier", "pitch_only")
    }
    function begin() {
        _pendingRedo = false
        if (projectMode && !(draft.project_formats || []).length) {
            controller.pushToast(t("请选择至少一种虚拟歌手工程格式。"), "warning")
            return
        }
        if (!componentPlan.ready && typeof controller.refreshPreparationPlan === "function")
            controller.refreshPreparationPlan()
        if (missingItems.length) {
            if (canOfferQuickInstall || canUseCoreOptions) missingComponentDialog.open()
            else reviewComponents()
        }
        else if (queue.length)
            controller.ux.startPrepQueue()
        else
            controller.startPreparation()
    }
    function redo() {
        if (projectMode && !(draft.project_formats || []).length) {
            controller.pushToast(t("请选择至少一种虚拟歌手工程格式。"), "warning")
            return
        }
        if (!componentPlan.ready && typeof controller.refreshPreparationPlan === "function")
            controller.refreshPreparationPlan()
        if (missingItems.length) {
            _pendingRedo = true
            if (canOfferQuickInstall || canUseCoreOptions) missingComponentDialog.open()
            else reviewComponents()
        } else {
            _pendingRedo = false
            controller.redoPreparation()
        }
    }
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

    readonly property alias scoreDialog: scoreDialog
    readonly property alias mediaDialog: mediaDialog
    readonly property alias cookies: cookies
    readonly property alias stems: stems
    readonly property alias localLyrics: localLyrics
    readonly property alias sourceDialogLoader: sourceDialogLoader
    readonly property alias output: output
    readonly property alias preparedStyleDialogLoader: preparedStyleDialogLoader
    readonly property alias savePreset: savePreset
    readonly property alias recommendationDialogLoader: recommendationDialogLoader
    readonly property bool presetInDock: !busy && !done && !task.can_retry && !needsComponents

    WorkflowFormScaffold {
        id: workflow
        anchors.fill: parent
        theme: page.theme
        maxContentWidth: 820
        bottomClearance: page.busy ? 116 : 0
        dockVisible: !page.busy
        dockWidth: page.done ? 1096 : 856
        headerContent: Item {
            RowLayout {
                anchors.centerIn: parent
                width: Math.min(820, parent.width - 32)
                spacing: 10
                Label { text: page.t("分离与扒谱"); font.pixelSize: 18; font.bold: true; color: page.theme.text }
                PreparationControls.Caption { text: page.injecting ? page.t("另存新工程，原文件不变") : page.t("分离人声伴奏，或扒谱生成虚拟歌手工程") }
                PreparationControls.PresetButton {
                    owner: page
                    visible: !page.injecting && !page.presetInDock
                }
            }
        }
        formContent: ColumnLayout {
            objectName: "preparationForm"
            spacing: 14
            PreparationMediaSourceSection { page: page }
            PreparationOutputParamsSection { page: page }
            PreparationLyricsSection { id: lyrics; page: page }
            PreparationAdvancedSection { page: page }
        }
        dockContent: PreparationActionDock { page: page }
    }
    Loader {
        id: preparedStyleDialogLoader
        active: false
        function ensure() { active = true; return item }
        Component.onCompleted: setSource(Qt.resolvedUrl("PreparedStyleDialog.qml"), {theme: page.theme, actions: page.controller})
    }
    VwaFileDialog {
        id: localLyrics; objectName: "preparationLocalLyricsDialog"; property string voice: "lead"; title: page.t("选择歌词文件")
        nameFilters: [page.t("歌词文件") + " (*.lrc *.txt *.yrc)"]
        captureContext: () => {
            const context = {voice: voice, offered: voice === "lead" && page.sources.isLocalLrc(selectedFile)}
            if (context.offered) page.offerLrc(selectedFile)
            return context
        }
        onChosen: f => { if (!chosenContext.offered) page.controller.importLyrics(chosenContext.voice, f) }
    }
    VwaFileDialog {
        id: scoreDialog
        title: page.t("已有工程")
        nameFilters: ["SVP / USTX / ACEP / VPR / VPRX / VSQX (*.svp *.ustx *.acep *.vpr *.vprx *.vsqx)", "* (*)"]
        onChosen: f => page.controller.chooseInjectionScore(f)
    }
    VwaFileDialog {
        id: mediaDialog; title: page.t("选择本地歌曲或视频")
        fileMode: page.injecting ? FileDialog.OpenFile : FileDialog.OpenFiles
        onChosen: file => page.controller.acceptPreparationFiles([file])
        nameFilters: [page.t("音频与视频") + " (*.wav *.mp3 *.flac *.m4a *.mp4 *.mkv *.mov *.aac *.ogg *.webm)"]
        onChosenFiles: files => page.controller.acceptPreparationFiles(files)
    }
    VwaFileDialog {
        id: stems; title: page.t("选择分轨 WAV"); nameFilters: ["WAV (*.wav)"]
        captureContext: () => ({key: page.stemKey, wasImporting: page.importing})
        onChosen: f => {
            page.controller.resetPreparationResult()
            if (!chosenContext.wasImporting && chosenContext.key === "lead") { page.set("input_mode", "local"); page.controller.clearMusic() }
            page.controller.chooseStem(chosenContext.key, f)
            if ((page.controller.preparation.imported_stems || {}).lead) page.set("voice_mode", "import")
        }
    }
    VwaFileDialog {
        id: cookies; title: page.t("选择 B 站 Cookie 文件"); nameFilters: [page.t("文本文件") + " (*.txt)"]
        onChosen: f => page.sources.importDownloadCookies(f)
    }
    FolderDialog { id: output; title: page.t("选择本次输出目录"); onAccepted: { const d = selectedFolder; Qt.callLater(() => page.controller.chooseOutput(d)) } }
    readonly property QtObject dialogTheme: page.theme
    Loader {
        id: sourceDialogLoader
        active: false
        function ensure() { active = true; return item }
        Component.onCompleted: setSource(Qt.resolvedUrl("PreparationSourcesDialog.qml"), {theme: page.theme, controller: page.sources})
    }
    Loader {
        id: recommendationDialogLoader
        active: false
        function ensure() { active = true; return item }
        sourceComponent: PreparationRecommendationDialog { page: workflow.parent }
    }
    UiPopover {
        id: savePreset
        theme: dialogTheme
        width: 360
        title: page.t("保存准备方案")
        secondaryText: page.t("取消")
        primaryText: page.t("保存准备方案")
        primaryEnabled: !page.locked && !!presetName.text.trim()
        onSecondaryTriggered: savePreset.reject()
        onPrimaryTriggered: savePreset.accept()
        onOpened: {
            presetName.clear()
            presetName.forceActiveFocus()
        }
        contentItem: UiTextField {
            id: presetName
            theme: dialogTheme
            placeholderText: page.t("准备方案名称")
            onAccepted: if (savePreset.primaryEnabled) savePreset.accept()
        }
        onAccepted: page.controller.savePreparationPreset(presetName.text.trim())
    }
    UiDialog {
        id: missingComponentDialog
        objectName: "preparationMissingComponentDialog"
        width: 480
        theme: dialogTheme
        modal: true
        title: page.t("当前方案缺少所需组件")
        contentItem: ColumnLayout {
            spacing: 10
            Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                color: page.theme.text
                font.pixelSize: 13
                text: {
                    const lines = page.missingItems.map(row => "• " + row.title)
                    if (page.canUseCoreOptions)
                        lines.push(page.t("可点击下方一键补齐全部缺失组件，或先切换为内置选项立即运行。"))
                    else
                        lines.push(page.t("点击下方「一键安装缺失组件」即可从魔搭自动补齐并继续准备。"))
                    return lines.join("\n")
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                PreparationControls.Action {
                    text: page.t("取消")
                    onClicked: missingComponentDialog.close()
                }
                Item { Layout.fillWidth: true }
                PreparationControls.Action {
                    objectName: "preparationInstallMissingComponents"
                    visible: page.canOfferQuickInstall
                    primary: !page.canUseCoreOptions
                    text: page.missingItems.length > 1 ? page.t("一键安装缺失组件") : page.t("安装所需组件")
                    onClicked: {
                        const bundleId = page.missingSeparator && page.missingItems.every(row =>
                            page.separatorComponentIds.includes(row.id)) ? (page.engine.bundle_id || "") : ""
                        missingComponentDialog.close()
                        if (bundleId && typeof page.controller.installComponentBundle === "function")
                            page.controller.installComponentBundle(bundleId)
                        else if (typeof page.controller.installMissingPreparationComponents === "function")
                            page.controller.installMissingPreparationComponents()
                        else if (page.missingItems.length)
                            page.controller.installPreparationComponent(page.missingItems[0].id)
                    }
                }
                PreparationControls.Action {
                    objectName: "preparationContinueWithCore"
                    visible: page.canUseCoreOptions
                    primary: page.canUseCoreOptions
                    text: page.t("用内置选项立即开始")
                    onClicked: {
                        const isRedo = page._pendingRedo
                        page._pendingRedo = false
                        page.useCoreOptions()
                        missingComponentDialog.close()
                        if (isRedo) page.controller.redoPreparation()
                        else if (page.queue.length) page.controller.ux.startPrepQueue()
                        else page.controller.startPreparation()
                    }
                }
            }
        }
    }
}
