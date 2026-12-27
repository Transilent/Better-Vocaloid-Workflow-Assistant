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
    onInjectedChanged: if (injected) Qt.callLater(() => scroll.contentY = 0)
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
                Label { text: page.t("分离与扒谱"); font.pixelSize: 18; font.bold: true; color: page.theme.text }
                Caption { text: page.injecting ? page.t("另存新工程，原文件不变") : page.t("分离人声伴奏，或扒谱生成虚拟歌手工程") }
                Action {
                    id: presetButton
                    visible: !page.injecting
                    objectName: "preparationPresetButton"
                    leadingGlyph: "sparkles"
                    enabled: !page.locked
                    text: page.t("快捷预设")
                    helpText: page.t("按本机硬件一键选用快速/均衡/精细预设，或保存与切换常用配置。")
                    onClicked: recommendationDialogLoader.ensure().open()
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
            ScrollBar.vertical: UiScrollBar { theme: page.theme; policy: ScrollBar.AsNeeded }
            ColumnLayout {
                id: form
                objectName: "preparationForm"
                width: Math.min(820, scroll.width - 36)
                anchors.horizontalCenter: parent.horizontalCenter
                y: 18
                spacing: 14

                Item {
                    Layout.fillWidth: true
                    visible: !page.done && !page.busy && (page.coreStarter.needed || page.isInstallingStarter)
                        && !page.starterDismissed
                    implicitHeight: visible ? starterContent.implicitHeight + 24 : 0
                    UiCard {
                        objectName: "coreStarterCard"
                        theme: page.theme
                        width: parent.width
                        height: parent.implicitHeight
                        ColumnLayout {
                            id: starterContent
                            x: 12
                            y: 12
                            width: parent.width - 24
                            spacing: 8
                            RowLayout {
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 2
                                    Caption {
                                        text: page.t("选择起步方案")
                                        color: page.theme.text
                                        font.bold: true
                                        font.pixelSize: 15
                                    }
                                    Caption { text: page.t("只下载缺少的组件，稍后也可以单独安装。") }
                                }
                                Action {
                                    quiet: true
                                    text: page.t("查看全部组件")
                                    onClicked: page.reviewComponents()
                                }
                                Action {
                                    objectName: "coreStarterDismiss"
                                    quiet: true
                                    text: page.t("暂不提醒")
                                    onClicked: page.starterDismissed = true
                                }
                            }
                            RowLayout {
                                visible: page.isInstallingStarter
                                Caption {
                                    color: page.theme.accent
                                    text: page.isInstallingStarter
                                        ? page.activeBundle.title + " (" + page.activeBundle.step + "/" + page.activeBundle.total
                                            + ") · " + (page.starterOperation.detail || page.t("正在安装…")) : ""
                                }
                                Action {
                                    objectName: "coreStarterCancel"
                                    text: page.t("取消安装")
                                    enabled: !!page.starterOperation.canCancel && !page.starterOperation.cancelling
                                    onClicked: page.controller.cancelOperation()
                                }
                            }
                            GridLayout {
                                Layout.fillWidth: true
                                columns: page.width >= 960 ? 3 : 1
                                columnSpacing: 8
                                Repeater {
                                    model: page.coreStarter.needed && !page.starterDismissed ? page.coreStarter.bundles : []
                                    delegate: UiCard {
                                        id: scenario
                                        required property var modelData
                                        readonly property var bundle: modelData
                                        objectName: "coreStarterScenario_" + bundle.id
                                        theme: page.theme
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true
                                        Layout.preferredWidth: 1
                                        implicitHeight: scenarioContent.implicitHeight + 20
                                        highlighted: page.activeBundle.id === bundle.id
                                        ColumnLayout {
                                            id: scenarioContent
                                            anchors.fill: parent
                                            anchors.margins: 10
                                            RowLayout {
                                                Caption {
                                                    color: page.theme.text
                                                    font.bold: true
                                                    wrapMode: Text.Wrap
                                                    text: page.t(scenario.bundle.title)
                                                }
                                                UiBadge { theme: page.theme; text: page.t(scenario.bundle.badge) }
                                            }
                                            Caption {
                                                Layout.fillHeight: true
                                                wrapMode: Text.Wrap
                                                text: page.t(scenario.bundle.summary)
                                            }
                                            RowLayout {
                                                Caption {
                                                    color: scenario.bundle.low_space ? page.theme.error : page.theme.muted
                                                    text: {
                                                        const b = scenario.bundle
                                                        if (b.status === "ready") return page.t("已就绪")
                                                        if (b.low_space) return page.t("空间不足")
                                                        if (!b.can_install || !b.download_bytes) return page.t(b.status_text)
                                                        return page.t("下载 {0}").replace("{0}", Qt.locale().formattedDataSize(b.download_bytes, 1))
                                                    }
                                                }
                                                Action {
                                                    objectName: "coreStarterInstall_" + scenario.bundle.id
                                                    primary: scenario.bundle.id === "starter_zh"
                                                    text: page.t("一键安装")
                                                    enabled: scenario.bundle.can_install && !scenario.bundle.low_space
                                                        && !page.controller.componentBusy && !page.controller.loading && !page.activeBundle.active
                                                    onClicked: page.controller.installComponentBundle(scenario.bundle.id)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                UiSegmentedControl {
                    objectName: "preparationMode"
                    theme: page.theme
                    Layout.fillWidth: true
                    enabled: !page.locked
                    labels: [page.t("从音频扒谱"), page.t("已有工程注入原唱")]
                    currentIndex: page.injecting ? 1 : 0
                    onActivated: index => {
                        if (currentIndex !== index)
                            page.set("preparation_mode", index ? "inject" : "transcribe")
                    }
                }
                ColumnLayout {
                    visible: page.injected
                    Layout.fillWidth: true
                    UiBadge { theme: page.theme; text: page.t("100% 原音符完整保留") }
                    Label {
                        Layout.fillWidth: true
                        color: page.theme.text
                        wrapMode: Text.Wrap
                        text: page.t("全局偏移 {0} ms · 移调 {1} 半音 · 八度偏移 {2} · 对齐 {3} 句")
                            .replace("{0}", page.receipt.offset_ms ?? 0).replace("{1}", page.receipt.transpose ?? 0)
                            .replace("{2}", page.receipt.octaves ?? 0).replace("{3}", page.receipt.phrases ?? 0)
                    }
                    NegotiationReceiptCard {
                        objectName: "preparationInjectionReceipt"
                        theme: page.theme
                        Layout.fillWidth: true
                        showCounts: true
                        receipt: {
                            const result = page.receipt
                            const names = {pitch: page.t("音高线"), loudness: page.t("响度/力度"),
                                tension: page.t("张力"), breathiness: page.t("气声"),
                                voicing: page.t("实声比例"), falsetto: page.t("真假声")}
                            const label = key => names[key] || key
                            const direct = result.pitch_written ? ["pitch"] : []
                            return {available: !!result.available, direct: direct.concat(result.direct || []).map(label),
                                approximated: (result.approximated || []).map(label),
                                unsupported: (result.unsupported || []).map(label),
                                skipped: (result.skipped || []).map(label)}
                        }
                    }
                }
                Loader {
                    Layout.fillWidth: true
                    active: page.injecting
                    visible: active
                    sourceComponent: Group {
                        visible: page.injecting
                        title: page.t("已有工程")
                        Setting {
                            objectName: "preparationScoreSlot"
                            title: page.name(page.draft.score_path) || page.t("拖入工程或选择文件")
                            detail: "SVP · USTX · ACEP · VPR · VPRX · VSQX"
                            helpText: page.draft.score_path || ""
                            action: Action {
                                text: page.t("选择工程…")
                                leadingGlyph: "folder"
                                enabled: !page.locked && !page.controller.handoffBusy
                                onClicked: scoreDialog.open()
                            }
                            DropArea {
                                anchors.fill: parent
                                enabled: !page.locked && !page.controller.handoffBusy
                                onDropped: drop => {
                                    if (drop.hasUrls && drop.urls.length === 1) {
                                        page.controller.chooseInjectionScore(drop.urls[0])
                                        drop.acceptProposedAction()
                                    }
                                }
                            }
                        }
                        Label {
                            Layout.fillWidth: true
                            Layout.margins: 12
                            wrapMode: Text.Wrap
                            color: page.theme.muted
                            text: page.t("100% 保留你的原音符与歌词，仅自动对齐偏移与移调并写入原唱白盒参数")
                        }
                    }
                }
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
                                    Caption {
                                        text: page.injecting ? page.t("选择与工程对应的一首歌曲，或粘贴 B 站链接。")
                                                             : page.t("可一次放入多首歌曲，也可粘贴 B 站链接。")
                                    }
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
                                text: page.t("用之前下过的原视频")
                                onClicked: page.sources.selectDownload(page.source.downloads[0].job)
                            }
                            Action {
                                quiet: true
                                enabled: !page.locked
                                glyph: "lock"
                                padding: 0
                                implicitWidth: 32; implicitHeight: 32
                                text: page.t("导入 B 站登录文件…")
                                onClicked: cookies.open()
                            }
                        }
                        Action {
                            quiet: true
                            disclosure: page.showStems ? 1 : 0
                            text: page.t("已有干声？跳过分离直接导入（WAV）")
                            onClicked: page.showStems = !page.showStems
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            visible: page.showStems
                            readonly property var extraVocalKeys: {
                                var stemsMap = page.draft.imported_stems || ({})
                                return Object.keys(stemsMap)
                                    .filter(k => /^vocal_[1-9][0-9]*$/.test(k) && !!stemsMap[k])
                                    .sort((a, b) => Number(a.split("_")[1]) - Number(b.split("_")[1]))
                            }
                            function nextExtraVocalKey() {
                                var stemsMap = page.draft.imported_stems || ({})
                                for (var idx = 1; idx <= 16; ++idx) {
                                    var candidate = "vocal_" + idx
                                    if (!stemsMap[candidate]) return candidate
                                }
                                return ""
                            }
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
                            Repeater {
                                model: parent.extraVocalKeys
                                delegate: Setting {
                                    required property string modelData
                                    title: page.t("额外干声") + " " + modelData.split("_")[1]
                                    detail: page.name((page.draft.imported_stems || {})[modelData])
                                    helpText: (page.draft.imported_stems || {})[modelData] || ""
                                    action: RowLayout {
                                        spacing: 6
                                        Action {
                                            enabled: !page.locked
                                            quiet: true
                                            text: page.t("更换…")
                                            onClicked: { page.stemKey = modelData; stems.open() }
                                        }
                                        Action {
                                            enabled: !page.locked
                                            quiet: true
                                            text: page.t("移除")
                                            onClicked: page.controller.chooseStem(modelData, "")
                                        }
                                    }
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 8
                                Action {
                                    objectName: "addExtraVocalStem"
                                    visible: !page.injecting
                                    enabled: !page.locked && !!parent.parent.nextExtraVocalKey()
                                    quiet: true
                                    leadingGlyph: "plus"
                                    text: page.t("添加更多干声轨…")
                                    helpText: page.t("支持导入任意多条人声干声，自动按与主唱音程归类为上/下和声或八度轨。")
                                    onClicked: {
                                        var nextKey = parent.parent.nextExtraVocalKey()
                                        if (nextKey) { page.stemKey = nextKey; stems.open() }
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
                }
                Loader {
                    Layout.fillWidth: true
                    active: page.queue.length > 0
                    visible: active
                    sourceComponent: Group {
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
                }
                Loader {
                    Layout.fillWidth: true
                    active: page.stages.length > 0 && (page.busy || page.task.can_retry)
                    visible: active
                    sourceComponent: Group {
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
                }
                Group {
                    title: page.injecting ? page.t("原唱曲线与分离") : page.t("目标与输出")
                    Loader {
                        Layout.fillWidth: true
                        active: !page.injecting
                        visible: active
                        sourceComponent: Setting {
                            visible: !page.injecting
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
                    }
                    Loader {
                        Layout.fillWidth: true
                        Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.topMargin: 8; Layout.bottomMargin: 8
                        active: page.projectMode
                        visible: active
                        sourceComponent: ColumnLayout {
                            objectName: "preparationProjectFormats"; visible: page.projectMode
                            spacing: 8
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 8
                                Label { text: page.t("工程格式"); color: page.theme.text; font.pixelSize: 13; font.weight: Font.Medium }
                                Label {
                                    objectName: "preparationSelectedFormatsSummary"
                                    Layout.fillWidth: true
                                    elide: Text.ElideRight
                                    font.pixelSize: 12
                                    color: page.selectedFormats.length > 0 ? page.theme.muted : page.theme.warningInk
                                    text: page.selectedFormats.length > 0
                                        ? page.t("已选 {0} 项（可多选）：{1}")
                                            .replace("{0}", page.selectedFormats.length)
                                            .replace("{1}", page.selectedFormats.map(id => page.formatShortName(id)).join(" · "))
                                        : page.t("未选择工程格式")
                                }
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
                                    model: page.coreProjectFormats
                                    delegate: Action {
                                        required property var modelData; checkable: true; selected: checked; enabled: !page.locked
                                        checked: page.selectedFormats.includes(modelData.id)
                                        text: modelData.label; helpText: page.t(modelData.tip)
                                        onToggled: page.controller.setPreparationExportFormat("project_formats", modelData.id, checked)
                                    }
                                }
                                Action {
                                    objectName: "preparationMoreFormatsToggle"
                                    quiet: true
                                    disclosure: page.showMoreFormats ? 1 : 0
                                    text: page.extraSelectedCount > 0
                                        ? page.t("更多格式（已选 {0}）").replace("{0}", page.extraSelectedCount)
                                        : page.t("更多格式")
                                    onClicked: page.showMoreFormats = !page.showMoreFormats
                                }
                            }
                            Flow {
                                Layout.fillWidth: true; spacing: 6
                                visible: page.showMoreFormats
                                Repeater {
                                    model: page.extraProjectFormats
                                    delegate: Action {
                                        required property var modelData; checkable: true; selected: checked; enabled: !page.locked
                                        checked: page.selectedFormats.includes(modelData.id)
                                        text: modelData.label; helpText: page.t(modelData.tip)
                                        onToggled: page.controller.setPreparationExportFormat("project_formats", modelData.id, checked)
                                    }
                                }
                            }
                        }
                    }
                    Setting {
                        visible: (page.projectMode || page.injecting) && page.hasParamFormat
                        title: page.t("自动附加和声轨")
                        detail: page.t("为 SVP、USTX、ACEP、VPR/VPRX、VSQX 添加可编辑的白盒和声轨，保留主唱，无需重新分离。")
                        action: Choice {
                            objectName: "preparationAutoHarmony"
                            fieldLabel: page.t("自动附加和声轨")
                            enabled: !page.locked
                            model: [{label: page.t("不附加"), value: "none"},
                                    {label: page.t("上方三度"), value: "upper_3rd"},
                                    {label: page.t("下方三度"), value: "lower_3rd"},
                                    {label: page.t("上下三度双和声"), value: "dual_3rd"},
                                    {label: page.t("高八度"), value: "octave_up"},
                                    {label: page.t("低八度"), value: "octave_down"}]
                            currentIndex: page.indexOf(model, page.draft.auto_harmony_mode || "none")
                            onActivated: page.set("auto_harmony_mode", currentValue)
                        }
                    }
                    Setting {
                        objectName: "preparationSvpVersionRow"
                        visible: page.projectMode && page.selectedFormats.includes("svp")
                        title: page.t("SynthV 工程版本")
                        detail: page.t("SV1 通用版在 SV1/SV2 都能开且支持在 VWA 手绘音高；SV2 专用版写入原生绝对音高，在 VWA 里只读。")
                        action: UiSegmentedControl {
                            objectName: "preparationSvpVersion"
                            theme: page.theme; implicitWidth: 424
                            enabled: !page.locked
                            labels: [page.t("SV1 通用版（推荐）"), page.t("SV2 专用版（原生音高）")]
                            tooltips: [
                                page.t("兼容 Synthesizer V 1/2，保留 VWA 调教页手绘音高能力。"),
                                page.t("直接写入 SynthV 2 原生连续音高；在 VWA 调教页中音高线保持只读。")
                            ]
                            currentIndex: (page.draft.svp_version || "sv1_compat") === "sv2_native" ? 1 : 0
                            onActivated: index => page.set("svp_version", index === 1 ? "sv2_native" : "sv1_compat")
                        }
                    }
                    ColumnLayout {
                        visible: page.projectMode || (page.injecting && page.hasParamFormat)
                        Layout.fillWidth: true
                        spacing: 0
                        Label {
                            visible: !page.hasPitchFormat
                            Layout.fillWidth: true; Layout.margins: 12
                            wrapMode: Text.Wrap; color: page.theme.muted; font.pixelSize: 12
                            text: page.t("当前所选格式（MIDI / MusicXML）仅包含音符与歌词，不含连续音高与参数。")
                        }
                        Setting {
                            objectName: "preparationStyleHint"
                            visible: !page.injecting && page.hasPitchFormat
                            Layout.fillWidth: true
                            title: page.t("音高与参数写入")
                            detail: page.t("控制导出的工程是否带原唱音高线，以及是否自动填入响度、气声等参数。")
                            action: UiSegmentedControl {
                                objectName: "preparationExpressionTier"
                                theme: page.theme; implicitWidth: 340
                                enabled: !page.locked
                                labels: [page.t("不带音高线"), page.t("带音高线"), page.t("带参数")]
                                tooltips: [
                                    page.t("只导出干净音符和歌词，适合从零手调。"),
                                    page.t("写入原唱音高线，不写入响度、气声等其他参数。"),
                                    page.t("同时写入原唱音高线，以及下方勾选的响度、气声、张力等参数。")
                                ]
                                currentIndex: Math.max(0, page.expressionTiers.indexOf(page.draft.expression_tier || "pitch_only"))
                                onActivated: index => page.set("expression_tier", page.expressionTiers[index])
                            }
                        }
                        Rectangle {
                            visible: page.hasPitchFormat && (page.injecting || page.fullReference)
                            Layout.fillWidth: true
                            Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 10
                            implicitHeight: paramCardCol.implicitHeight + 20
                            radius: page.theme.radiusMd
                            color: page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised
                            border.width: 1
                            border.color: page.theme.glassBorderSubtle !== undefined ? page.theme.glassBorderSubtle : page.theme.line
                            ColumnLayout {
                                id: paramCardCol
                                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                anchors.margins: 10
                                spacing: 8
                                Label {
                                    visible: !page.hasParamFormat
                                    Layout.fillWidth: true; wrapMode: Text.Wrap
                                    color: page.theme.muted; font.pixelSize: 12
                                    text: page.t("当前所选格式仅支持音高线，不含响度、气声等额外参数。")
                                }
                                UiSlider {
                                    objectName: "preparationReferenceStrength"
                                    visible: page.hasParamFormat
                                    Layout.fillWidth: true
                                    theme: page.theme; compact: true; enabled: !page.locked
                                    fieldLabel: page.t("参数强度")
                                    from: page.injecting ? .01 : 0; to: 1; stepSize: .01; resetValue: .6
                                    value: (page.injecting ? page.draft.injection_strength : page.draft.dynamics_strength) ?? .6
                                    valueText: Math.round(value * 100) + "%"
                                    onMoved: page.set(page.injecting ? "injection_strength" : "dynamics_strength", value)
                                }
                                Flow {
                                    visible: page.hasParamFormat
                                    Layout.fillWidth: true; spacing: 12
                                    Toggle {
                                        objectName: "preparationInjectionPitch"
                                        visible: page.injecting
                                        theme: page.theme
                                        enabled: !page.locked
                                        text: page.t("音高线")
                                        checked: !!page.draft.injection_pitch
                                        onToggled: page.set("injection_pitch", checked)
                                    }
                                    Repeater {
                                        model: [
                                            {key: "reference_dynamics", name: "preparationRefDynamics", label: "响度/力度",
                                                formats: ["svp", "ustx", "acep", "vpr", "vprx", "vsqx"],
                                                tip: "同步原唱强弱起伏"},
                                            {key: "reference_breathiness", name: "preparationRefBreathiness", label: "气声",
                                                formats: ["svp", "ustx", "acep", "vpr", "vsqx"],
                                                tip: "同步原唱气声与换气质感"},
                                            {key: "reference_tension", name: "preparationRefTension", label: "张力",
                                                formats: ["svp", "ustx", "acep"],
                                                tip: "同步原唱发声紧实度"},
                                            {key: "reference_voicing", name: "preparationRefVoicing", label: "实声比例",
                                                formats: ["svp", "ustx"],
                                                tip: "同步原唱实声与清浊音比例"},
                                            {key: "reference_falsetto", name: "preparationRefFalsetto", label: "真假声",
                                                formats: ["acep"],
                                                tip: "同步原唱假声通道（ACE Studio）"}
                                        ]
                                        delegate: Toggle {
                                            required property var modelData
                                            objectName: modelData.name
                                            readonly property string field: (page.injecting ? "injection_" : "") + modelData.key
                                            visible: page.injecting
                                                ? (page.draft.injection_controls || []).includes(modelData.key.slice(10))
                                                : page.paramMatches(modelData.formats).length > 0
                                            theme: page.theme
                                            enabled: !page.locked
                                            text: page.t(modelData.label) + page.paramScopeSuffix(modelData.formats)
                                            helpText: page.t(modelData.tip)
                                            checked: !!page.draft[field]
                                            onToggled: page.set(field, checked)
                                        }
                                    }
                                }
                                Toggle {
                                    visible: page.injecting
                                    theme: page.theme
                                    enabled: !page.locked
                                    text: page.t("稀疏控制点，便于手动编辑")
                                    checked: page.draft.injection_density === "editable"
                                    onToggled: page.set("injection_density", checked ? "editable" : "original")
                                }
                                Toggle {
                                    visible: page.injecting && page.draft.voice_mode !== "single"
                                        && (!page.importing || !!(page.draft.imported_stems || {}).backing)
                                    theme: page.theme
                                    enabled: !page.locked
                                    text: page.t("同时注入和声（工程需有第二条演唱轨）")
                                    checked: !!page.draft.injection_backing
                                    onToggled: page.set("injection_backing", checked)
                                }
                                Rectangle {
                                    visible: !page.injecting && page.hasParamFormat && (page.selectedFormats.includes("svp") || page.selectedFormats.includes("ustx"))
                                    Layout.fillWidth: true; implicitHeight: 1
                                    color: page.theme.line; opacity: 0.35
                                }
                                Flow {
                                    visible: !page.injecting && page.hasParamFormat && (page.selectedFormats.includes("svp") || page.selectedFormats.includes("ustx"))
                                    Layout.fillWidth: true; spacing: 12
                                    Toggle {
                                        objectName: "preparationPhonemeTiming"
                                        visible: page.paramMatches(["svp", "ustx"]).length > 0
                                        theme: page.theme; enabled: !page.locked
                                        text: page.t("咬字快慢") + page.paramScopeSuffix(["svp", "ustx"])
                                        helpText: page.t("实验：按原唱辅音与元音节奏微调音素时长")
                                        checked: !!page.draft.reference_phoneme_timing
                                        onToggled: page.set("reference_phoneme_timing", checked)
                                    }
                                    Toggle {
                                        objectName: "preparationMouthOpening"
                                        visible: page.selectedFormats.includes("svp")
                                        theme: page.theme
                                        enabled: !page.locked && page.sv2Selected
                                        text: page.t("开口度") + (page.sv2Selected ? (page.selectedParamFormats.length > 1 ? " · " + page.t("仅 SV2") : "") : " · " + page.t("需 SV2"))
                                        helpText: page.sv2Selected
                                            ? page.t("实验：还原原唱口型开合（SynthV 2）")
                                            : page.t("需将上方 SynthV 工程版本切为「SV2 专用版」后可用")
                                        checked: !!page.draft.reference_mouth_opening
                                        onToggled: page.set("reference_mouth_opening", checked)
                                    }
                                    Toggle {
                                        objectName: "preparationAutoBreath"
                                        visible: page.selectedFormats.includes("svp")
                                        theme: page.theme; enabled: !page.locked
                                        text: page.t("自动换气 br") + page.paramScopeSuffix(["svp"])
                                        helpText: page.t("实验：自动在句间插入换气音符 br")
                                        checked: !!page.draft.reference_auto_breath
                                        onToggled: page.set("reference_auto_breath", checked)
                                    }
                                }
                                Label {
                                    visible: page.done ? !!page.task.reference_notice : page.nonParamSelectedNames.length > 0
                                    Layout.fillWidth: true; wrapMode: Text.Wrap
                                    color: page.theme.muted; font.pixelSize: 11
                                    text: page.done && page.task.reference_notice
                                        ? page.t(page.task.reference_notice)
                                        : page.t("注：{0} 不支持唱腔参数，将按各自能力导出音符或音高线。").replace("{0}", page.nonParamSelectedNames.join(" / "))
                                }
                            }
                        }
                    }
                    Setting {
                        visible: (page.projectMode || page.injecting) && page.missingWorld
                        title: page.t("唱腔分析组件尚未就绪")
                        action: Action {
                            enabled: !page.locked
                            text: page.t("一键安装唱腔组件")
                            onClicked: page.controller.installPreparationComponent("expression")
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
                                fieldLabel: page.draft.language === "yue" ? page.t("粤语歌词格式") : page.t("中文歌词格式")
                                Layout.fillWidth: true
                                Layout.preferredWidth: 110
                                enabled: !page.locked && page.draft.recognize_lyrics
                                    && (page.draft.language === "zh" || page.draft.language === "yue")
                                model: page.draft.language === "yue"
                                    ? page.options(["汉字", "粤拼"], ["hanzi", "jyutping"])
                                    : page.options(["汉字", "拼音"], ["hanzi", "pinyin"])
                                currentIndex: page.indexOf(
                                    model,
                                    page.draft.language === "yue" ? page.draft.yue_lyric_mode : page.draft.zh_lyric_mode
                                )
                                onActivated: page.set(
                                    page.draft.language === "yue" ? "yue_lyric_mode" : "zh_lyric_mode",
                                    currentValue
                                )
                            }
                        }
                    }
                    Setting {
                        visible: !page.importing
                        title: page.t("人声拆分")
                        action: UiSegmentedControl {
                            theme: page.theme
                            implicitWidth: 385
                            enabled: !page.locked
                            labels: [page.t("主唱 + 和声（双轨）"), page.t("合并人声（单轨）")]
                            currentIndex: page.draft.voice_mode === "single" ? 1 : 0
                            onActivated: index => page.set("voice_mode", index === 1 ? "single" : "dual")
                        }
                    }
                    Setting {
                        id: separatorSetting
                        objectName: "preparationSeparatorRow"
                        visible: !page.importing
                        readonly property bool singleVoice: page.draft.voice_mode === "single"
                        readonly property var tiers: singleVoice ? ["dual", "duality"] : ["dual", "duality", "duality_karaoke"]
                        readonly property bool legacyMode: page.draft.separator_model === "roformer"
                            || page.draft.separator_model === "roformer_onnx"
                        title: page.t("分离质量")
                        detail: {
                            if (legacyMode)
                                return page.t("当前使用旧版兼容引擎，建议切换为“高质三轨”获得更干净的效果。")
                            if (singleVoice && page.draft.separator_model === "duality")
                                return page.t("高质量合并输出完整人声与伴奏，不拆和声，全显卡与 CPU 通用。")
                            if (page.draft.separator_model === "duality")
                                return page.t("一次干净分出主唱、和声与伴奏，大幅减少串音，全显卡与 CPU 通用。")
                            if (page.draft.separator_model === "duality_karaoke")
                                return page.t("在高质三轨后再二次清洗重度叠唱和声，耗时稍长但主唱最纯净。")
                            return page.t("免下载、速度最快，适合快速试听或轻配器歌曲。")
                        }
                        action: ColumnLayout {
                            spacing: 6
                            UiSegmentedControl {
                                id: sepTierControl
                                objectName: "preparationSeparatorModel"
                                theme: page.theme
                                implicitWidth: 385
                                enabled: !page.locked
                                labels: separatorSetting.singleVoice
                                    ? [page.t("内置轻量"), page.t("高质分离（推荐）")]
                                    : [page.t("内置轻量"), page.t("高质三轨（推荐）"), page.t("和声精修")]
                                tooltips: separatorSetting.singleVoice
                                    ? [
                                        page.t("内置 Karaoke 2：免下载，速度最快。"),
                                        page.t("Mel-Band RoFormer 合并人声（约 230 MB）：干净省时，不拆和声。")
                                    ]
                                    : [
                                        page.t("内置 Karaoke 2：免下载，速度最快。"),
                                        page.t("Mel-Band RoFormer 三轨（约 230 MB）：全显卡/CPU 通用，干净省时。"),
                                        page.t("三轨 + BS-RoFormer 二次清洗：专治极重和声叠唱。")
                                    ]
                                currentIndex: Math.max(0, separatorSetting.tiers.indexOf(page.draft.separator_model))
                                onActivated: index => page.set("separator_model", separatorSetting.tiers[index])
                            }
                            RowLayout {
                                visible: page.engine.installable
                                    || page.draft.separator_model === "roformer"
                                    || page.draft.separator_model === "roformer_onnx"
                                Layout.fillWidth: true
                                spacing: 6
                                Item { Layout.fillWidth: true }
                                Action {
                                    visible: page.draft.separator_model === "roformer"
                                        || page.draft.separator_model === "roformer_onnx"
                                    enabled: !page.locked
                                    quiet: true
                                    text: page.t("切回高质三轨")
                                    onClicked: page.set("separator_model", "duality")
                                }
                                Action {
                                    objectName: "preparationInstallSeparator"
                                    enabled: !page.locked
                                    visible: page.engine.installable
                                    leadingGlyph: "plus"
                                    text: page.t("一键安装") + (page.engine.bytes
                                        ? " (" + Math.ceil(page.engine.bytes / 1048576) + " MB)" : "")
                                    onClicked: page.engine.bundle_id
                                        ? page.controller.installPreparationBundle(page.engine.bundle_id)
                                        : page.controller.installPreparationComponent(page.engine.id)
                                }
                            }
                        }
                    }
                    Setting {
                        visible: !page.injecting && page.missingChineseAsr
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
                                sourceDialogLoader.ensure().openPane("lyrics", page.draft.lyrics_lookup || page.preview.title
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
                        Caption { text: page.t("保留标点和换行，有助于校对和调整唱腔时自动分句。") }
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
                                textFormat: TextEdit.PlainText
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
                                objectName: "preparationBackingLyrics"
                                placeholderText: page.t("粘贴和声参考歌词…")
                                enabled: !page.locked
                                textFormat: TextEdit.PlainText
                                text: page.draft.backing_lyrics || ""
                                onActiveFocusChanged: if (!activeFocus && text !== page.draft.backing_lyrics) page.set("backing_lyrics", text)
                            }
                        }
                    }
                }
                Group {
                    UiInspectorSection {
                        id: advancedOptions
                        objectName: "preparationAdvancedOptions"
                        Layout.fillWidth: true
                        theme: page.theme
                        title: page.t("高级选项")
                        expanded: false
                        Setting {
                            visible: page.projectMode
                            title: page.t("修正原唱微跑调（保留滑音颤音）")
                            action: UiCheckBox {
                                objectName: "preparationStabilizePitch"
                                theme: page.theme
                                Accessible.name: page.t("修正原唱微跑调（保留滑音颤音）")
                                enabled: !page.locked && page.draft.expression_tier !== "notes_only"
                                checked: page.draft.stabilize_pitch_intonation ?? true
                                onToggled: page.set("stabilize_pitch_intonation", checked)
                            }
                        }
                        Loader {
                            Layout.fillWidth: true
                            active: advancedOptions.expanded
                            sourceComponent: ColumnLayout {
                                spacing: 8
                                Setting {
                                    visible: !page.injecting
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
                                    visible: !page.importing && page.draft.voice_mode !== "single"
                                        && ["roformer", "roformer_onnx"].includes(page.draft.separator_model)
                                    title: page.t("独立主唱精修")
                                    action: UiCheckBox {
                                        theme: page.theme; enabled: !page.locked
                                        checked: page.draft.separation_flow === "independent"
                                        onToggled: page.set("separation_flow", checked ? "independent" : "cascade")
                                    }
                                }
                                Setting {
                                    visible: !page.importing && page.draft.voice_mode !== "single"
                                    title: page.t("和声串音处理")
                                    detail: page.t("原始保留分离结果，轻度减少重复人声，强化进一步清理串音。齐唱时可保留叠音。")
                                    action: Choice {
                                        objectName: "preparationPartitionPolicy"
                                        fieldLabel: page.t("和声串音处理")
                                        enabled: !page.locked
                                        model: [{label: page.t("保留原始分离"), value: "raw"},
                                                {label: page.t("轻度串音修复"), value: "limited"},
                                                {label: page.t("强化串音修复（默认）"), value: "repair"},
                                                {label: page.t("保留齐唱叠音"), value: "keep_unison"}]
                                        currentIndex: page.indexOf(model, page.draft.partition_policy || "repair")
                                        onActivated: page.controller.switchSeparationAuditionPolicy(currentValue)
                                    }
                                }
                                Setting {
                                    visible: !page.injecting && !page.importing && page.draft.voice_mode !== "single"
                                    title: page.t("扒谱时过滤与和声重叠音符")
                                    detail: page.t("只影响 MIDI 扒谱，不改变导出的音频分轨。")
                                    action: UiCheckBox {
                                        objectName: "preparationSuppressSharedNotes"
                                        theme: page.theme
                                        Accessible.name: page.t("扒谱时过滤与和声重叠音符")
                                        checked: page.draft.suppress_shared_notes ?? true
                                        enabled: !page.locked
                                        onToggled: page.set("suppress_shared_notes", checked)
                                    }
                                }
                                ColumnLayout {
                                    id: audition
                                    objectName: "preparationSeparationAudition"
                                    Layout.fillWidth: true
                                    visible: !page.importing && page.draft.voice_mode !== "single"
                                        && page.draft.input_mode === "local" && !!page.draft.music_path
                                    readonly property var view: page.controller.separationAudition
                                    readonly property var times: view.timings || ({})
                                    RowLayout {
                                        Caption { text: page.t("15 秒片段对比试听") }
                                        UiTextField {
                                            id: auditionStart
                                            objectName: "preparationAuditionStart"
                                            theme: page.theme
                                            implicitWidth: 114
                                            placeholderText: page.t("起点（秒）")
                                            Accessible.name: placeholderText
                                            validator: RegularExpressionValidator { regularExpression: /[0-9]+([.][0-9]+)?/ }
                                            enabled: !page.locked
                                        }
                                        Action {
                                            objectName: "preparationAuditionRun"
                                            leadingGlyph: "headphones"
                                            text: page.t("15 秒试听分离")
                                            enabled: !page.locked && (!auditionStart.text || auditionStart.acceptableInput)
                                            onClicked: page.controller.runSeparationAudition(Number(auditionStart.text), 15)
                                        }
                                    }
                                    Flow {
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: implicitHeight
                                        spacing: 4
                                        visible: audition.view.state === "ready"
                                        Repeater {
                                            model: [{key: "lead", label: page.t("主唱")}, {key: "backing", label: page.t("和声")},
                                                    {key: "vocals", label: page.t("总人声")}, {key: "raw_lead", label: page.t("原始主唱")},
                                                    {key: "raw_backing", label: page.t("原始和声")}, {key: "source", label: page.t("原曲")}]
                                            delegate: Action {
                                                required property var modelData
                                                text: modelData.label
                                                enabled: audition.view.playingStem !== modelData.key
                                                onClicked: page.controller.playSeparationAuditionStem(modelData.key)
                                            }
                                        }
                                        Action {
                                            text: page.t("停止")
                                            enabled: !!audition.view.playingStem
                                            onClicked: page.controller.stopSeparationAudition()
                                        }
                                    }
                                    Caption {
                                        visible: !!text
                                        text: audition.view.error || (audition.view.state === "ready"
                                            ? audition.view.message + " · " + (audition.times.reused_separation
                                                ? page.t("已复用分离结果") : page.t("分离耗时") + " " + Number(audition.times.inference_sec).toFixed(2) + " s")
                                                + " · " + page.t("处理耗时") + " " + Number(audition.times.postprocess_sec).toFixed(2) + " s"
                                            : audition.view.message)
                                    }
                                }
                                Setting {
                                    objectName: "preparationAnalysisDereverbRow"
                                    visible: page.projectMode
                                    title: page.t("扒谱前自动去混响（不影响导出干声）")
                                    detail: page.t("高混响人声自动生成干声供扒谱与音高提取，不改变导出的干声音频。")
                                    action: RowLayout {
                                        spacing: 8
                                        Action {
                                            objectName: "preparationInstallDereverb"
                                            visible: (page.draft.analysis_dereverb ?? true) && page.dereverb.installable
                                            enabled: !page.locked
                                            quiet: true; leadingGlyph: "plus"
                                            text: page.t("安装去混响模型") + (page.dereverb.bytes
                                                ? " (" + Math.ceil(page.dereverb.bytes / 1048576) + " MB)" : "")
                                            onClicked: page.controller.installPreparationComponent("dereverb_foxjoy")
                                        }
                                        UiCheckBox {
                                            objectName: "preparationAnalysisDereverb"
                                            theme: page.theme; enabled: !page.locked
                                            Accessible.name: page.t("扒谱前自动去混响（仅分析）")
                                            checked: page.draft.analysis_dereverb ?? true
                                            onToggled: page.set("analysis_dereverb", checked)
                                        }
                                    }
                                }
                                Setting {
                                    visible: !page.injecting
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
                width: Math.min(page.done ? 1080 : 840, parent.width - 32)
                spacing: 7
                Caption {
                    id: preparationStatusCaption
                    Layout.fillWidth: !page.done
                    Layout.alignment: Qt.AlignVCenter
                    wrapMode: page.done ? Text.NoWrap : Text.Wrap
                    color: page.draftChangedAfterDone ? page.theme.warning
                        : page.done ? page.theme.success
                        : page.task.state === "failed" ? page.theme.error
                        : page.task.state === "paused" ? page.theme.warning
                        : page.theme.text
                    text: page.draftChangedAfterDone ? page.t("参数已修改")
                        : page.done ? page.t("已完成")
                        : page.task.state === "paused" ? page.t("已安全暂停，已完成的中间步骤已保留，可随时继续。")
                        : page.task.state === "failed" ? (page.task.recovery_message
                            || page.task.message
                            || page.t("准备未完成。可用 CPU 重试，或检查素材和模型。"))
                        : page.needsComponents ? page.t("当前方案缺少 {0}。").replace("{0}", page.componentSummary)
                        : page.injecting && !page.draft.score_path ? page.t("请先选择要注入原唱的工程。")
                        : page.injecting && !page.injectionReady ? page.t("请选择至少一条曲线并将强度设为大于零。")
                        : !page.hasInput ? page.t("请先放入歌曲或粘贴 B 站链接")
                        : page.t("就绪") + " · " + page.controller.shellStatus.accelerator
                }
                Item {
                    visible: page.done
                    Layout.fillWidth: true
                    Layout.minimumWidth: 8
                }
                RowLayout {
                    id: preparationDoneActions
                    objectName: "preparationDoneActions"
                    visible: page.done
                    Layout.alignment: Qt.AlignVCenter | Qt.AlignRight
                    spacing: 6
                    Action {
                        objectName: "redoPreparationWithCurrentSettings"
                        visible: page.draftChangedAfterDone
                        primary: true
                        enabled: !page.locked && page.hasInput && (!page.injecting || page.injectionReady)
                        leadingGlyph: "refresh"
                        text: page.injecting ? page.t("以当前设置重新注入") : page.t("以当前设置重新准备")
                        helpText: page.t("按刚才调整的新参数重新生成工程，自动复用已完成的下载与缓存步骤。")
                        onClicked: page.redo()
                    }
                    UiBadge {
                        objectName: "preparationReviewCountBadge"
                        visible: !page.draftChangedAfterDone && page.projectMode && page.preparedReviewHighCount > 0 && !page.preparedHasReviewTarget
                        theme: page.theme
                        implicitHeight: 34
                        radius: page.theme.radiusMd
                        fill: page.theme.warningFill
                        ink: page.theme.warningInk
                        text: page.t("待核对 {0} 处").replace("{0}", page.preparedReviewHighCount)
                    }
                    Action {
                        objectName: "preparationReviewNotesButton"
                        visible: !page.draftChangedAfterDone && page.projectMode && page.preparedHasReviewTarget
                            && (page.preparedReviewHighCount > 0 || page.preparedReviewSecondaryCount > 0)
                        enabled: !page.locked
                        warning: page.preparedReviewHighCount > 0
                        quiet: page.preparedReviewHighCount === 0
                        leadingGlyph: "issues"
                        trailingGlyph: "arrow_right"
                        text: page.preparedReviewHighCount > 0
                            ? page.t("待核对 {0} 处").replace("{0}", page.preparedReviewHighCount)
                            : page.t("次要提示 {0} 处").replace("{0}", page.preparedReviewSecondaryCount)
                        helpText: page.preparedReviewHighCount > 0
                            ? page.t("检测到 {0} 处建议核对的音符，点击可前往“校对与快速调教”检查（非必须，也可直接打开目录获取工程）。").replace("{0}", page.preparedReviewHighCount)
                            : page.t("检测到 {0} 处次要提示，点击可前往“校对与快速调教”查看（非必须，也可直接打开目录获取工程）。").replace("{0}", page.preparedReviewSecondaryCount)
                        onClicked: page.controller.openPreparedReview()
                    }
                    Action {
                        objectName: "preparationSaveStyle"
                        visible: !page.draftChangedAfterDone && page.projectMode && page.preparedStyle.available === true
                            && page.preparedStyle.jobId === page.task.job
                        enabled: !page.locked
                        leadingGlyph: "sparkles"
                        text: page.t("收藏风格")
                        helpText: page.t("收藏原唱风格…")
                        onClicked: preparedStyleDialogLoader.ensure().showProfile(page.preparedStyle)
                    }
                    Action {
                        visible: !page.draftChangedAfterDone && (page.projectMode || page.injected)
                        primary: !(page.preparedHasReviewTarget && page.preparedReviewHighCount > 0)
                        leadingGlyph: "nav_tuning"; trailingGlyph: "arrow_right"
                        text: (page.preparedHasReviewTarget && page.preparedReviewHighCount > 0)
                            ? page.t("前往调教") : page.t("前往校对与快速调教")
                        helpText: page.t("前往校对与快速调教")
                        enabled: !page.locked
                        onClicked: page.controller.openPreparedIn("tuning")
                    }
                    Action {
                        visible: !page.draftChangedAfterDone && !page.projectMode && !page.injected
                        primary: true
                        leadingGlyph: "nav_chorus"; trailingGlyph: "arrow_right"
                        text: page.t("去真人人声修音"); enabled: !page.locked
                        onClicked: page.controller.openPreparedIn("chorus")
                    }
                    Action {
                        objectName: "preparationOpenFolder"
                        quiet: true
                        leadingGlyph: "folder"
                        text: page.draftChangedAfterDone ? page.t("上次目录") : page.t("打开目录")
                        helpText: page.t("工程已生成，无需等待核对即可直接打开输出目录使用。")
                        onClicked: page.controller.openPreparationFolder()
                    }
                    Action {
                        objectName: "preparationMoreDoneActions"
                        quiet: true
                        trailingGlyph: "chevron_down"
                        enabled: !page.locked
                        text: page.injected ? page.t("外部编辑器") : page.t("更多")
                        helpText: page.injected ? page.t("发送到外部编辑器") : page.t("更多操作")
                        onClicked: doneActionsMenu.open()
                        UiMenu {
                            id: doneActionsMenu
                            theme: page.theme
                            y: -implicitHeight - 4
                            UiMenuItem {
                                objectName: "preparationRedoMenuItem"
                                visible: !page.draftChangedAfterDone
                                height: visible ? implicitHeight : 0
                                text: page.injecting ? page.t("以当前设置重新注入") : page.t("以当前设置重新准备")
                                onTriggered: page.redo()
                            }
                            UiMenuItem {
                                visible: page.draftChangedAfterDone && (page.projectMode || page.injected)
                                height: visible ? implicitHeight : 0
                                text: page.t("前往校对与快速调教")
                                onTriggered: page.controller.openPreparedIn("tuning")
                            }
                            UiMenuSeparator { visible: page.projectMode || page.injected; height: visible ? implicitHeight : 0 }
                            UiMenuItem {
                                objectName: "preparationSendAce"
                                visible: page.projectMode || page.injected
                                height: visible ? implicitHeight : 0
                                text: page.t("发送到 ACE Studio")
                                onTriggered: page.controller.openPreparedIn("ace")
                            }
                            UiMenuItem {
                                objectName: "preparationSendTuneLab"
                                visible: page.projectMode || page.injected
                                height: visible ? implicitHeight : 0
                                text: page.t("发送到 TuneLab")
                                onTriggered: page.controller.openPreparedIn("tunelab")
                            }
                            UiMenuSeparator { visible: page.projectMode && !page.injected; height: visible ? implicitHeight : 0 }
                            UiMenuItem {
                                visible: page.projectMode
                                height: visible ? implicitHeight : 0
                                text: page.t("去真人人声修音")
                                onTriggered: page.controller.openPreparedIn("chorus")
                            }
                            UiMenuItem {
                                visible: !page.injected
                                height: visible ? implicitHeight : 0
                                text: page.t("去混音")
                                onTriggered: page.controller.openPreparedIn("audio_mixdown")
                            }
                            UiMenuItem {
                                visible: page.queue.length > 0
                                height: visible ? implicitHeight : 0
                                text: page.t("继续处理下一首")
                                onTriggered: page.begin()
                            }
                        }
                    }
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
                    objectName: "preparationFixOutputDir"
                    visible: !page.busy && page.task.state === "failed" && page.task.recovery_action === "output_directory"
                    enabled: !page.locked
                    primary: true
                    leadingGlyph: "folder"
                    text: page.t("更改输出目录…")
                    onClicked: output.open()
                }
                Action {
                    objectName: "preparationFixComponents"
                    visible: !page.busy && page.task.state === "failed" && page.task.recovery_action === "components"
                    enabled: !page.locked
                    primary: true
                    leadingGlyph: "nav_components"
                    text: page.canOfferQuickInstall ? page.t("一键安装缺失组件") : page.t("前往补齐组件")
                    onClicked: {
                        if (page.canOfferQuickInstall && typeof page.controller.installMissingPreparationComponents === "function")
                            page.controller.installMissingPreparationComponents()
                        else
                            page.reviewComponents()
                    }
                }
                Action {
                    objectName: "preparationFailureFeedback"
                    visible: !page.busy && page.task.state === "failed"
                    leadingGlyph: "feedback"
                    text: page.t("诊断与反馈")
                    helpText: page.t("打开本机诊断弹窗，一键导出脱敏 .zip 日志并直达在线反馈页。")
                    onClicked: page.controller.support.showDiagnostics()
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
                    enabled: !page.locked && (page.task.can_retry || (page.hasInput && (!page.injecting || page.injectionReady)) || page.queue.length > 0)
                    leadingGlyph: "play"
                    text: page.task.can_retry
                        ? (["paused", "partial", "cancelled"].includes(page.task.state) ? page.t("继续处理") : page.t("重新准备"))
                        : page.injecting ? page.t("注入原唱曲线")
                        : page.queue.length ? page.t("开始排队处理（{0} 首）").replace("{0}", page.queue.length) : page.t("开始准备")
                    onClicked: if (page.task.can_retry) page.controller.retryPreparation(false); else page.begin()
                }
            }
            UiDivider { theme: page.theme; anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top }
        }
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
        sourceComponent: UiDialog {
            id: recommendationDialog
            objectName: "preparationRecommendationDialog"
            readonly property var plan: page.sources.recommendation
            property var displayedCards: []
            onPlanChanged: {
                if (plan.cards?.length || !plan.busy)
                    displayedCards = plan.cards || []
            }
            theme: dialogTheme
            title: page.t("准备方案")
            width: Math.min(parent ? parent.width - 36 : 740, Math.round(740 * theme.scale))
            height: Math.min(parent ? parent.height - 28 : 680, Math.round(680 * theme.scale))
            onOpened: page.sources.recommendCards(page.draft.language)
            onClosed: page.sources.clearRecommendation()
            contentItem: ColumnLayout {
                spacing: 10
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: contextRow.implicitHeight + 14
                    radius: dialogTheme.radiusMd
                    color: dialogTheme.glassPill
                    border.width: 1
                    border.color: dialogTheme.glassBorderSubtle
                    RowLayout {
                        id: contextRow
                        anchors.fill: parent
                        anchors.leftMargin: 12
                        anchors.rightMargin: 10
                        anchors.topMargin: 7
                        anchors.bottomMargin: 7
                        spacing: 10
                        UiIcon {
                            width: 15; height: 15
                            glyph: "activity"
                            tint: dialogTheme.accent
                        }
                        Label {
                            objectName: "preparationRecommendationHardware"
                            Layout.fillWidth: true
                            text: recommendationDialog.plan.busy
                                ? page.t("正在检测本机显卡、内存与已装组件…")
                                : (recommendationDialog.plan.error
                                    || recommendationDialog.plan.hardware
                                    || page.t("已按本机配置与所选语言生成方案"))
                            color: recommendationDialog.plan.error ? dialogTheme.error : dialogTheme.text
                            font.pixelSize: 12
                            font.features: ({"tnum": 1})
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                        }
                        Label {
                            text: page.t("演唱语言")
                            color: dialogTheme.muted
                            font.pixelSize: 12
                            textFormat: Text.PlainText
                        }
                        Choice {
                            id: preferredLanguage
                            theme: dialogTheme
                            objectName: "recommendationLanguage"
                            fieldLabel: page.t("演唱语言")
                            implicitWidth: 136
                            enabled: !page.locked
                            model: page.controller.preparationLanguages
                            currentIndex: page.indexOf(model, page.draft.language)
                            onActivated: page.set("language", currentValue)
                        }
                    }
                }
                Flickable {
                    id: recommendationDetails
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    contentWidth: width
                    contentHeight: recommendationCardsCol.implicitHeight + 6
                    boundsBehavior: Flickable.StopAtBounds
                    ScrollBar.vertical: UiScrollBar { theme: dialogTheme; policy: ScrollBar.AsNeeded }
                    ColumnLayout {
                        id: recommendationCardsCol
                        width: recommendationDetails.width - 4
                        x: 2
                        y: 2
                        spacing: 8
                        Item {
                            visible: !!recommendationDialog.plan.busy && !recommendationDialog.displayedCards.length
                            Layout.fillWidth: true
                            implicitHeight: 140
                            RowLayout {
                                anchors.centerIn: parent
                                spacing: 8
                                UiIcon { width: 16; height: 16; glyph: "sparkles"; tint: dialogTheme.accent }
                                Label {
                                    text: page.t("正在读取本机组件和硬件…")
                                    color: dialogTheme.muted
                                    font.pixelSize: 13
                                    textFormat: Text.PlainText
                                }
                            }
                        }
                        Repeater {
                            model: recommendationDialog.displayedCards.length
                            delegate: UiCard {
                                id: recCard
                                required property int index
                                readonly property var modelData: recommendationDialog.displayedCards[index] || ({})
                                objectName: "recommendationCard_" + modelData.key
                                Layout.fillWidth: true
                                implicitHeight: cardBody.implicitHeight + 22
                                theme: dialogTheme
                                elevated: !!modelData.recommended
                                highlighted: !!modelData.recommended || !!modelData.alreadyMatched

                                ColumnLayout {
                                    id: cardBody
                                    anchors.fill: parent
                                    anchors.leftMargin: 13
                                    anchors.rightMargin: 13
                                    anchors.topMargin: 11
                                    anchors.bottomMargin: 11
                                    spacing: 6
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 8
                                        Rectangle {
                                            width: 26; height: 26
                                            radius: 7
                                            color: recCard.modelData.recommended ? dialogTheme.glassSelected : dialogTheme.glassPill
                                            border.width: 1
                                            border.color: recCard.modelData.recommended ? dialogTheme.selectedLine : dialogTheme.glassBorderSubtle
                                            UiIcon {
                                                anchors.centerIn: parent
                                                width: 14; height: 14
                                                glyph: recCard.modelData.glyph || "sparkles"
                                                tint: recCard.modelData.recommended ? dialogTheme.accent : dialogTheme.text
                                            }
                                        }
                                        Label {
                                            text: recCard.modelData.title || ""
                                            color: dialogTheme.text
                                            font.pixelSize: 14
                                            font.weight: Font.DemiBold
                                            textFormat: Text.PlainText
                                        }
                                        UiBadge {
                                            visible: !!recCard.modelData.recommended
                                            theme: dialogTheme
                                            text: page.t("本机推荐")
                                            ink: dialogTheme.accent
                                            fill: dialogTheme.glassSelected
                                        }
                                        UiBadge {
                                            visible: !!recCard.modelData.alreadyMatched
                                            theme: dialogTheme
                                            text: page.t("当前已采用")
                                            ink: dialogTheme.success
                                        }
                                        Item { Layout.fillWidth: true }
                                        UiBadge {
                                            theme: dialogTheme
                                            text: recCard.modelData.engine || ""
                                            ink: recCard.modelData.bsInstalled ? dialogTheme.accent : dialogTheme.muted
                                            fill: recCard.modelData.bsInstalled ? dialogTheme.glassSelected : dialogTheme.glassPill
                                        }
                                        Rectangle {
                                            id: bsInstallBanner
                                            objectName: "recommendInstallBs_" + recCard.modelData.key
                                            visible: !recCard.modelData.bsInstalled && !!recCard.modelData.bsInstallId
                                            implicitHeight: 22
                                            implicitWidth: bsBannerRow.implicitWidth + 14
                                            radius: 6
                                            color: bsBannerHover.hovered ? dialogTheme.accent : dialogTheme.glassSelected
                                            border.width: 1
                                            border.color: dialogTheme.selectedLine
                                            HoverHandler {
                                                id: bsBannerHover
                                                enabled: !page.locked && !recommendationDialog.plan.busy
                                                cursorShape: Qt.PointingHandCursor
                                            }
                                            TapHandler {
                                                enabled: !page.locked
                                                onTapped: {
                                                    const dlg = recommendationDialogLoader.item
                                                    const bundleId = recCard.modelData.bsBundleId
                                                    const targetId = recCard.modelData.bsInstallId
                                                    const spaceOk = recCard.modelData.bsSpaceOk
                                                    if (dlg) dlg.close()
                                                    if (bundleId && spaceOk) {
                                                        page.controller.openStageTool("components", "processing")
                                                        page.controller.installPreparationBundle(bundleId)
                                                    } else {
                                                        page.controller.openStageTool("components", "processing")
                                                        page.controller.setQuery("")
                                                        page.controller.selectComponent(targetId)
                                                    }
                                                }
                                            }
                                            ToolTip.visible: bsBannerHover.hovered
                                            ToolTip.delay: 400
                                            ToolTip.text: recCard.modelData.bsSpaceOk
                                                ? page.t("点击一键安装「高质分离与去混响套装」（魔搭镜像加速）；未安装前暂用内置轻量。")
                                                : page.t("安装盘可用空间不足或未确认，点击前往组件页查看空间要求。")
                                            RowLayout {
                                                id: bsBannerRow
                                                anchors.centerIn: parent
                                                spacing: 4
                                                UiIcon {
                                                    width: 11; height: 11
                                                    glyph: "sparkles"
                                                    tint: bsBannerHover.hovered ? dialogTheme.accentInk : dialogTheme.accent
                                                }
                                                Label {
                                                    text: recCard.modelData.bsBannerText || ""
                                                    color: bsBannerHover.hovered ? dialogTheme.accentInk : dialogTheme.accent
                                                    font.pixelSize: 11
                                                    font.weight: Font.Medium
                                                    font.features: ({"tnum": 1})
                                                    textFormat: Text.PlainText
                                                }
                                                UiIcon {
                                                    width: 10; height: 10
                                                    glyph: "arrow_right"
                                                    tint: bsBannerHover.hovered ? dialogTheme.accentInk : dialogTheme.accent
                                                }
                                            }
                                        }
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: recCard.modelData.subtitle || ""
                                        color: dialogTheme.muted
                                        font.pixelSize: 12
                                        wrapMode: Text.Wrap
                                        textFormat: Text.PlainText
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 6
                                        UiIcon {
                                            width: 13; height: 13
                                            glyph: ((recCard.modelData.missingCore || []).length > 0 || recCard.modelData.lyricMissing)
                                                ? "issues" : "check_circle"
                                            tint: (recCard.modelData.missingCore || []).length > 0
                                                ? dialogTheme.error
                                                : (recCard.modelData.lyricMissing ? dialogTheme.warning : dialogTheme.success)
                                        }
                                        Label {
                                            objectName: "recommendationLyricStatus_" + recCard.modelData.key
                                            Layout.fillWidth: true
                                            text: recCard.modelData.lyricStatus || ""
                                            color: recCard.modelData.lyricMissing ? dialogTheme.warning : dialogTheme.text
                                            font.pixelSize: 12
                                            wrapMode: Text.Wrap
                                            textFormat: Text.PlainText
                                        }
                                        Action {
                                            theme: dialogTheme
                                            objectName: "installRecommendation_" + recCard.modelData.key
                                            visible: !!recCard.modelData.installId
                                            quiet: true
                                            leadingGlyph: "nav_components"
                                            text: recCard.modelData.installLabel || ""
                                            enabled: !page.locked && !recommendationDialog.plan.busy
                                            onClicked: {
                                                const dlg = recommendationDialogLoader.item
                                                const bundleId = recCard.modelData.installBundle
                                                const targetId = recCard.modelData.installId
                                                if (dlg) dlg.close()
                                                page.controller.openStageTool("components", "processing")
                                                if (bundleId) {
                                                    page.controller.installPreparationBundle(bundleId)
                                                } else {
                                                    page.controller.setQuery("")
                                                    page.controller.selectComponent(targetId)
                                                }
                                            }
                                        }
                                        Action {
                                            theme: dialogTheme
                                            objectName: "applyRecommendation_" + recCard.modelData.key
                                            primary: !!recCard.modelData.recommended && !recCard.modelData.alreadyMatched
                                            leadingGlyph: recCard.modelData.alreadyMatched ? "check" : "sparkles"
                                            text: recCard.modelData.alreadyMatched ? page.t("当前已采用") : page.t("应用此方案")
                                            enabled: !!recCard.modelData.canApply && !recCard.modelData.alreadyMatched
                                                && !page.locked && !recommendationDialog.plan.busy
                                            onClicked: {
                                                const dlg = recommendationDialogLoader.item
                                                const key = recCard.modelData.key
                                                if (page.sources.applyRecommendationCard(key)) {
                                                    if (dlg) dlg.close()
                                                } else {
                                                    page.controller.pushToast(page.t("当前有任务正在运行或方案已变化，请重新检测后再应用。"), "warning")
                                                }
                                            }
                                        }
                                    }
                                    Label {
                                        visible: (recCard.modelData.missingCore || []).length > 0
                                        Layout.fillWidth: true
                                        text: (recCard.modelData.missingCore || []).join(" · ")
                                        color: dialogTheme.error
                                        font.pixelSize: 11
                                        wrapMode: Text.Wrap
                                        textFormat: Text.PlainText
                                    }
                                    Label {
                                        visible: (recCard.modelData.changes || []).length > 0
                                        Layout.fillWidth: true
                                        text: (recCard.modelData.changes || []).join(" · ")
                                        color: dialogTheme.muted
                                        font.pixelSize: 11
                                        wrapMode: Text.Wrap
                                        textFormat: Text.PlainText
                                    }
                                }
                            }
                        }
                    }
                }
                UiDivider { theme: dialogTheme; Layout.fillWidth: true }
                ColumnLayout {
                    id: customPresetsSection
                    objectName: "preparationCustomPresetsSection"
                    Layout.fillWidth: true
                    spacing: 8
                    readonly property var customPresets: (page.controller.preparationPresets || []).filter(row => !row.builtin)
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        UiIcon { width: 14; height: 14; glyph: "layers"; tint: dialogTheme.muted }
                        Label {
                            Layout.fillWidth: true
                            text: page.t("我的自定义方案")
                            color: dialogTheme.text
                            font.pixelSize: 13; font.bold: true
                        }
                        Action {
                            objectName: "saveCurrentPreparationPlan"
                            quiet: true; leadingGlyph: "plus"
                            enabled: !page.locked
                            text: page.t("将当前设置存为方案…")
                            onClicked: { recommendationDialog.close(); savePreset.open() }
                        }
                        Action {
                            objectName: "resetPreparationPlansDefault"
                            quiet: true; leadingGlyph: "refresh"
                            enabled: !page.locked
                            text: page.t("恢复默认设置")
                            onClicked: { page.controller.resetPreparationOptions(); recommendationDialog.close() }
                        }
                    }
                    Caption {
                        visible: customPresetsSection.customPresets.length === 0
                        text: page.t("暂无自定义方案；如需复用特定格式或参数，可点击右侧按钮保存当前页面设置。")
                    }
                    Flow {
                        visible: customPresetsSection.customPresets.length > 0
                        Layout.fillWidth: true
                        spacing: 6
                        Repeater {
                            model: customPresetsSection.customPresets
                            delegate: Action {
                                required property var modelData
                                theme: dialogTheme
                                enabled: !page.locked
                                text: modelData.name
                                onClicked: {
                                    const dlg = recommendationDialogLoader.item
                                    page.controller.applyPreparationPreset(modelData.key)
                                    if (dlg) dlg.close()
                                }
                            }
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Caption {
                        text: page.t("切换演唱语言会同步更新准备页与上方方案的歌词组件检测。")
                    }
                    Action {
                        quiet: true
                        leadingGlyph: "refresh"
                        text: page.t("重新检测")
                        enabled: !page.locked && !recommendationDialog.plan.busy
                        onClicked: page.sources.recommendCards(page.draft.language)
                    }
                    Action {
                        text: page.t("关闭")
                        onClicked: recommendationDialog.close()
                    }
                }
            }
        }
    }
    UiDialog {
        id: savePreset
        theme: dialogTheme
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
            theme: dialogTheme
            placeholderText: page.t("准备方案名称")
            onTextChanged: {
                const button = savePreset.standardButton(Dialog.Ok)
                if (button) button.enabled = !page.locked && !!text.trim()
            }
        }
        onAccepted: page.controller.savePreparationPreset(presetName.text.trim())
    }
    UiDialog {
        id: missingComponentDialog
        objectName: "preparationMissingComponentDialog"
        parent: Overlay.overlay
        anchors.centerIn: parent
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
                Action {
                    text: page.t("取消")
                    onClicked: missingComponentDialog.close()
                }
                Item { Layout.fillWidth: true }
                Action {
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
                Action {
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
