import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: inspectorRoot
    required property Item page
    property string harmonyMode: "lower_3rd"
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

    spacing: 0
    objectName: "chorusInspector"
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
                DawControls.Button {
                    Layout.fillWidth: true
                    visible: page.currentLayer < 2
                    leadingGlyph: "refresh"
                    text: page.t("还原选区")
                    enabled: page.selectedRange
                    onClicked: page.controller.clearSelectionEdits(page.layers[page.currentLayer])
                }
                DawControls.Button {
                    objectName: "chorusApplyLayer"
                    Layout.fillWidth: true
                    primary: true
                    leadingGlyph: "sparkles"
                    text: page.actions[page.currentLayer]
                    enabled: page.canProcess && (page.inspectAll || page.view.take.role === "vocal")
                    onClicked: page.controller.processStudio([page.layers[page.currentLayer]], page.inspectAll ? "all" : "track")
                }
                DawControls.Small {
                    objectName: "chorusProcessScope"
                    Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                    visible: page.processTrackCount > 0
                    text: page.t("整曲 · {0} 条人声 · {1}–{2}").replace("{0}", page.processTrackCount)
                        .replace("{1}", page.clock(0)).replace("{2}", page.clock(page.view.last - page.view.first))
                }
                DawControls.Small {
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
                DawControls.Small {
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
                DawControls.Small {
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
                    DawControls.Button {
                        objectName: "chorusAutoAlignScore"
                        Layout.fillWidth: true
                        leadingGlyph: "align_tracks"
                        text: page.t("自动对齐")
                        enabled: page.canProcess
                        onClicked: page.controller.autoAlignScore()
                    }
                    DawControls.Button {
                        objectName: "chorusAutoTuneScore"
                        Layout.fillWidth: true
                        leadingGlyph: "pitch_curve"
                        text: page.t("对谱修音")
                        enabled: page.canProcess
                        onClicked: page.controller.autoTuneToScore(page.inspectAll ? "all" : "track", page.currentLayer === 1 ? "timing" : "pitch")
                    }
                }
                UiCheckBox {
                    objectName: "chorusAllLanesMatch"
                    theme: page.theme
                    visible: (page.view.scoreLanes || []).length > 1
                    text: page.t("跨全部谱轨自动匹配")
                    checked: !!page.view.allLanesMatch
                    enabled: !page.view.busy
                    onToggled: page.controller.setAllLanesMatch(checked)
                }
                UiComboBox {
                    id: chorusRegionLaneCombo
                    objectName: "chorusRegionLaneCombo"
                    theme: page.theme; Layout.fillWidth: true
                    fieldLabel: page.t("为选区绑定参考谱轨")
                    model: page.scoreOptions()
                    enabled: !!page.view.score && page.selectedRange && page.view.take.role === "vocal"
                }
                DawControls.Button {
                    objectName: "chorusBindRegionLaneBtn"
                    Layout.fillWidth: true
                    text: page.t("绑定选区谱轨")
                    enabled: !!page.view.score && page.selectedRange && page.view.take.role === "vocal"
                    onClicked: page.controller.bindSelectionScoreLane(chorusRegionLaneCombo.currentValue, page.view.take.scoreOctave || 0)
                }
                DawControls.Small {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                    visible: (page.view.laneBindings || []).length > 0
                    text: page.t("已绑定 {0} 处局部谱轨").replace("{0}", (page.view.laneBindings || []).length)
                }
            }
            Section {
                objectName: "chorusHarmonySection"
                visible: page.currentLayer === 0
                title: page.t("选区和声生成")
                UiComboBox {
                    id: chorusHarmonyMode
                    objectName: "chorusHarmonyMode"
                    theme: page.theme; Layout.fillWidth: true
                    fieldLabel: page.t("和声声部")
                    model: [
                        {label: page.t("下三度"), value: "lower_3rd"},
                        {label: page.t("上三度"), value: "upper_3rd"},
                        {label: page.t("最近和声"), value: "closest_harmony"},
                        {label: page.t("下五度"), value: "lower_5th"},
                        {label: page.t("下六度"), value: "lower_6th"},
                        {label: page.t("齐唱"), value: "unison"}
                    ]
                    currentIndex: Math.max(0, indexOfValue(inspectorRoot.harmonyMode))
                    enabled: !!page.view.score && page.selectedRange && page.view.take.role === "vocal"
                    onActivated: inspectorRoot.harmonyMode = currentValue
                }
                DawControls.Button {
                    objectName: "chorusGenerateHarmonyBtn"
                    Layout.fillWidth: true
                    leadingGlyph: "sparkles"
                    text: page.t("生成和声")
                    enabled: !!page.view.score && page.selectedRange && page.view.take.role === "vocal"
                    onClicked: page.controller.generateHarmonyRegion(inspectorRoot.harmonyMode)
                }
            }
            Section {
                objectName: "chorusUnisonSection"
                visible: page.currentLayer === 0 && (page.view.vocals || 0) >= 2
                title: page.t("齐唱音差体检")
                DawControls.Button {
                    objectName: "chorusScanUnisonBtn"
                    Layout.fillWidth: true
                    leadingGlyph: "align_tracks"
                    text: page.t("齐唱音差体检")
                    enabled: page.canProcess && (page.view.vocals || 0) >= 2
                    onClicked: page.controller.scanUnisonIssues()
                }
                ColumnLayout {
                    objectName: "chorusUnisonIssuesList"
                    Layout.fillWidth: true; spacing: 4
                    visible: (page.view.unisonIssues || []).length > 0
                    Repeater {
                        model: page.view.unisonIssues || []
                        delegate: UiCard {
                            required property var modelData
                            Layout.fillWidth: true
                            implicitHeight: unisonContent.implicitHeight + 12
                            theme: page.theme
                            ColumnLayout {
                                id: unisonContent
                                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                anchors.margins: 6; spacing: 3
                                DawControls.Small {
                                    Layout.fillWidth: true
                                    text: page.clock(modelData.start) + "–" + page.clock(modelData.end) + " · " + modelData.tracks
                                }
                                DawControls.Small {
                                    Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                    text: page.t(modelData.detail || "")
                                }
                                DawControls.Tool {
                                    text: page.t("定位")
                                    onClicked: page.controller.focusUnisonIssue(modelData.index)
                                }
                            }
                        }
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
                DawControls.Button {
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
                DawControls.Button {
                    Layout.fillWidth: true
                    leadingGlyph: "plus"
                    text: page.t("在播放头加锚点")
                    helpText: page.t("把播放头移到选区内再添加。在波形上拖动锚点可微调该处时间。")
                    enabled: page.selectedRange && page.controller.position > page.view.rangeFirst + .015
                        && page.controller.position < page.view.rangeLast - .015
                    onClicked: page.controller.addTimeAnchor(page.controller.position)
                }
                DawControls.Button {
                    Layout.fillWidth: true
                    leadingGlyph: "check"
                    text: page.t("接受这句对齐建议")
                    enabled: page.selectedRange && page.view.canApplyTiming
                    onClicked: page.controller.acceptPhraseTiming()
                }
                DawControls.Small { text: page.t("选区微移") }
                RowLayout {
                    objectName: "chorusSlideSelectionRow"
                    Layout.fillWidth: true; spacing: 4
                    Repeater {
                        model: [
                            {label: "-20ms", ms: -20},
                            {label: "-5ms", ms: -5},
                            {label: "+5ms", ms: 5},
                            {label: "+20ms", ms: 20}
                        ]
                        delegate: DawControls.Tool {
                            required property var modelData
                            Layout.fillWidth: true
                            text: modelData.label
                            enabled: page.selectedRange && !page.view.busy
                            onClicked: page.controller.slideSelection(modelData.ms)
                        }
                    }
                }
            }
            Section {
                objectName: "chorusAudioCleanupSection"
                title: page.t("干声去爆音与喷麦")
                expanded: (page.view.damageHits || []).length > 0
                DawControls.Button {
                    objectName: "chorusScanDamageBtn"
                    Layout.fillWidth: true
                    leadingGlyph: "sparkles"
                    text: page.t("自动扫描损伤")
                    enabled: page.canProcess && page.view.take.role === "vocal"
                    onClicked: page.controller.scanTrackDamage()
                }
                DawControls.Small {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                    visible: !page.selectedRange
                    text: page.t("在波形上拖选出现爆音、喷麦或咔嗒的片段，或先自动扫描损伤。")
                }
                Flow {
                    Layout.fillWidth: true; spacing: 4
                    DawControls.Tool {
                        text: page.t("去爆音")
                        enabled: page.selectedRange
                        onClicked: page.controller.repairSelection("declip")
                    }
                    DawControls.Tool {
                        text: page.t("去喷麦")
                        enabled: page.selectedRange
                        onClicked: page.controller.repairSelection("depop")
                    }
                    DawControls.Tool {
                        objectName: "chorusRepairDeclickBtn"
                        text: page.t("去咔嗒脉冲")
                        enabled: page.selectedRange
                        onClicked: page.controller.repairSelection("declick")
                    }
                }
                UiComboBox {
                    objectName: "chorusSourceRepair"
                    theme: page.theme; Layout.fillWidth: true
                    fieldLabel: page.t("去爆音与喷麦")
                    model: [{label: page.t("选择处理方式"), value: ""},
                            {label: page.t("修复爆音破音（去削波）"), value: "declip"},
                            {label: page.t("消除喷麦噗声"), value: "depop"},
                            {label: page.t("去咔嗒脉冲"), value: "declick"},
                            {label: page.t("撤销此处修复"), value: "clear"}]
                    currentIndex: 0
                    enabled: page.selectedRange
                    onActivated: {
                        var picked = currentValue;
                        currentIndex = 0;
                        if (picked) page.controller.repairSelection(picked);
                    }
                }
                ColumnLayout {
                    objectName: "chorusDamageHitsList"
                    Layout.fillWidth: true; spacing: 4
                    visible: (page.view.damageHits || []).length > 0
                    Repeater {
                        model: page.view.damageHits || []
                        delegate: UiCard {
                            required property var modelData
                            Layout.fillWidth: true
                            implicitHeight: damageHitContent.implicitHeight + 12
                            theme: page.theme
                            ColumnLayout {
                                id: damageHitContent
                                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                anchors.margins: 6; spacing: 3
                                DawControls.Small {
                                    Layout.fillWidth: true
                                    text: page.clock(modelData.start) + " · " + page.t(modelData.label || "")
                                }
                                DawControls.Small {
                                    Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                    text: page.t(modelData.detail || "")
                                }
                                RowLayout {
                                    Layout.fillWidth: true; spacing: 4
                                    DawControls.Tool {
                                        text: page.t("定位")
                                        onClicked: page.controller.focusDamageHit(modelData.index)
                                    }
                                    DawControls.Tool {
                                        text: modelData.repaired ? page.t("已修复") : page.t("修复")
                                        enabled: !page.view.busy && !modelData.repaired
                                        onClicked: page.controller.applyDamageHit(modelData.index)
                                    }
                                }
                            }
                        }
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
                DawControls.Tool {
                    text: page.t("导入备选录音…"); leadingGlyph: "plus"
                    enabled: !page.view.busy
                    onClicked: page.pick("take")
                }
                DawControls.Button {
                    objectName: "chorusFindTakes"
                    Layout.fillWidth: true
                    text: page.t("智能匹配备选录音")
                    enabled: page.selectedRange && page.takes.length > 0
                    onClicked: page.controller.findTakes()
                }
                DawControls.Small {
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
                        {label: page.t("粤语"), value: "yue"},
                        {label: page.t("日语"), value: "ja"},
                        {label: page.t("英语"), value: "en"},
                    ]
                    currentIndex: Math.max(0, indexOfValue(page.view.ensembleLanguage || ""))
                    enabled: !page.view.busy
                    onActivated: page.controller.setEnsembleLanguage(currentValue)
                }
                DawControls.Small {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: page.activeLyric.text || page.t("先选一段人声，再识别或填写歌词。")
                }
                Flow {
                    Layout.fillWidth: true; spacing: 4
                    DawControls.Tool {
                        leadingGlyph: "sparkles"
                        text: page.t("识别这句")
                        enabled: page.selectedRange && !page.activeLyric.confirmed
                        helpText: page.t("按歌词语言识别选区，识别完成后可核对文字。")
                        onClicked: page.controller.recognizeLyrics(page.activeLyric.language || page.view.ensembleLanguage || "zh", false)
                    }
                    DawControls.Tool {
                        objectName: "chorusRecognizeWholeBtn"
                        leadingGlyph: "sparkles"
                        text: page.t("识别整轨")
                        enabled: page.canProcess && page.view.take.role === "vocal"
                        helpText: page.t("按歌词语言识别当前人声轨的整轨歌词。")
                        onClicked: page.controller.recognizeLyrics(page.activeLyric.language || page.view.ensembleLanguage || "zh", true)
                    }
                    DawControls.Tool {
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
                DawControls.Button {
                    Layout.fillWidth: true
                    leadingGlyph: "dynamics"
                    text: page.t("分析这句各字的音量")
                    enabled: page.selectedRange && !!page.syllables.ready
                    helpText: page.t("按已确认的歌词逐字测量并给出音量建议。")
                    onClicked: page.controller.analyzeGain()
                }
                DawControls.Small {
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
                        DawControls.Tool {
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
                    DawControls.Tool { text: page.t("听当前"); selected: page.syllables.audition === "current"; onClicked: page.controller.auditionGain("current") }
                    DawControls.Tool { text: page.t("听建议"); selected: page.syllables.audition === "suggested"; onClicked: page.controller.auditionGain("suggested") }
                    DawControls.Tool {
                        text: page.t("退出对比"); visible: !!page.syllables.audition
                        onClicked: page.controller.stopGainAudition()
                    }
                    DawControls.Tool { text: page.t("应用增益"); enabled: !page.view.busy; onClicked: page.controller.applySyllableGain() }
                }
                DawControls.Tool {
                    visible: page.syllables.applied > 0
                    leadingGlyph: "eraser"
                    text: page.t("清除这句逐字增益")
                    enabled: !page.view.busy
                    onClicked: page.controller.clearSyllableGain()
                }
            }
            Section {
                title: page.t("待核对清单") + " (" + page.issues.length + ")"
                DawControls.Small {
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
                            DawControls.Small {
                                Layout.fillWidth: true
                                text: page.clock(modelData.time) + " · " + page.t(
                                    modelData.kind === "timing" ? "拍点偏离" : modelData.category === "transpose"
                                    || modelData.category === "large_shift" ? "偏调明显" : "音准待核对")
                            }
                            DawControls.Small { Layout.fillWidth: true; text: modelData.shortTrack }
                            DawControls.Small {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                text: page.t(modelData.reason || "")
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                DawControls.Tool { text: page.t("定位"); onClicked: page.controller.focusStudioIssue(modelData.id) }
                                DawControls.Tool {
                                    text: page.t("修这句")
                                    enabled: modelData.canApply && !page.view.busy
                                    onClicked: page.controller.acceptIssueAt(modelData.id)
                                }
                                DawControls.Tool {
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
                DawControls.Small { text: page.t("修音算法") }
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
            DawControls.Small {
                Layout.fillWidth: true; Layout.margins: 10
                visible: !!page.view.notice
                text: page.t(page.view.notice || "")
                wrapMode: Text.Wrap; elide: Text.ElideNone
            }
            DawControls.Button {
                Layout.leftMargin: 10
                visible: page.view.busy
                leadingGlyph: "close"
                text: page.t("取消处理")
                onClicked: page.controller.cancel()
            }
            DawControls.Button {
                Layout.leftMargin: 10
                visible: !!page.view.export
                text: page.t("打开分轨目录")
                leadingGlyph: "folder"
                onClicked: page.controller.openExport()
            }
        }
    }
}
