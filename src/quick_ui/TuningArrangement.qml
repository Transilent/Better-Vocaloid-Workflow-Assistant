import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import Vwa.Tuning 1.0
import "core"

Item {
    id: panel
    required property QtObject controller
    required property QtObject theme
    required property var rows
    required property Item roll
    required property var view
    property bool pageActive: true
    readonly property QtObject phrases: controller.phrases
    readonly property var styleCards: phrases.styleCards || []
    readonly property var hostCaps: phrases.hostCapabilities || ({})
    readonly property var channelStates: phrases.referenceChannelStates || []
    readonly property var customSummary: phrases.customRegionsSummary || []
    readonly property var curveStatus: phrases.curvePreviewStatus || ({})
    readonly property var sources: [t("紧贴当前原唱"), t("套用风格卡片"), t("原唱 + 风格染色")]
    property int mode: 0
    property string selectedCard: "gentle"
    property var amounts: ({})
    property int laneChannel: 0
    property bool manualDraw: false
    property bool distillOpen: false
    property bool renderDiffMode: false
    property bool _pickAfterSave: false
    signal referenceRequested()
    signal auditionRequested()
    signal renderDiffCloseRequested()

    TuningHarmonyDialog {
        id: harmony
        controller: panel.controller
        theme: panel.theme
        selectedCount: panel.selectedCount
    }

    function openDistillCard() {
        if (controller.styleBoard) controller.styleBoard.refreshBoardLibrary()
        distillOpen = true
    }

    function syncSettings() {
        const settings = phrases.settings || ({})
        const src = settings.source || "reference"
        mode = Math.max(0, ["reference", "style", "blend"].indexOf(src))
        if (settings.card && settings.card !== "none") selectedCard = settings.card
        else if (!selectedCard && styleCards.length > 0) selectedCard = styleCards[0].id
        amounts = settings
    }
    Component.onCompleted: syncSettings()
    onVisibleChanged: {
        if (visible && panel.view && panel.view.source) {
            // Keep the prepared curves when only the viewport changes.
            phrases.frame()
        }
    }
    Connections {
        target: panel.phrases
        function onChanged() { panel.syncSettings() }
        function onDistillRequested() { panel.openDistillCard() }
    }
    Connections {
        target: panel.controller.styleBoard
        function onStyleSaved(cardId) {
            if (cardId) panel.selectedCard = cardId
            if (panel._pickAfterSave) {
                panel._pickAfterSave = false
                panel.mode = 1
                panel.distillOpen = false
            }
        }
    }
    function t(value) { return controller.text(value) }
    function fileName(path) { return String(path || "").replace(/\\/g, "/").split("/").pop() }
    function apply(scope, key, cardId) {
        if (styleControls.item)
            phrases.apply(scope, Object.assign({}, styleControls.item.values,
                {source: key, card: cardId || selectedCard || "gentle"}))
    }
    readonly property int selectedCount: rows.filter(p => p.selected).length
    readonly property string selectedRangeSummary: {
        const nums = rows.filter(p => p.selected).map(p => p.number + 1).sort((a, b) => a - b)
        if (!nums.length) return ""
        const spans = []
        let start = nums[0], prev = nums[0]
        for (let i = 1; i < nums.length; i++) {
            if (nums[i] === prev + 1) prev = nums[i]
            else { spans.push(start === prev ? String(start) : start + "–" + prev); start = prev = nums[i] }
        }
        spans.push(start === prev ? String(start) : start + "–" + prev)
        return spans.slice(0, 4).join("、") + (spans.length > 4 ? "…" : "")
    }
    readonly property string selectionHeading: {
        const picked = rows.filter(p => p.selected)
        if (!picked.length) return t("未选中乐句")
        if (picked.length === 1) return t("选中乐句") + " · " + t("第 {0} 句").replace("{0}", picked[0].number + 1)
        return t("批量选中") + " (" + picked.length + ") · " + t("第 {0} 句").replace("{0}", selectedRangeSummary)
    }

    component Button: UiButton { theme: panel.theme; font.pixelSize: 12 }
    component SectionTitle: Label { font.weight: Font.DemiBold; font.pixelSize: 13; color: panel.theme.text }
    component Hint: Label { font.pixelSize: 11; color: panel.theme.muted; wrapMode: Text.Wrap; textFormat: Text.PlainText }
    component Amount: UiSlider {
        theme: panel.theme
        Layout.fillWidth: true
        required property string key
        value: panel.amounts[key] ?? (key === "transition" ? 100 : key === "strength" ? 0.65 : key === "adherence" ? 0.8 : 1.0)
        onMoved: panel.amounts = Object.assign({}, panel.amounts, {[key]: value})
        compact: true
        from: 0; to: 1; stepSize: 0.01
        valueText: Math.round(value * 100) + "%"
    }
    component BasePicker: UiComboBox {
        required property bool backing
        theme: panel.theme
        Layout.fillWidth: true
        fieldLabel: backing ? panel.t("伴唱默认底色") : panel.t("主唱默认底色")
        textRole: "label"; valueRole: "id"
        model: [{id: "none", label: panel.t("紧贴当前原唱")}, {id: "soft", label: panel.t("轻柔伴唱减参")}]
            .concat(panel.styleCards.map(c => ({id: c.id, label: c.label})))
        readonly property string voice: backing ? "backing" : "lead"
        enabled: !!panel.phrases.defaults[voice]
        currentIndex: Math.max(0, model.findIndex(row => row.id === panel.phrases.defaults[voice]))
        onActivated: i => {
            const id = valueAt(i)
            const scope = backing ? "backing" : "lead"
            if (id === "soft")
                panel.phrases.apply(scope, {source: "blend", card: "gentle", strength: 0.35, pitch: 0.3,
                                            dynamics: 0.5, adherence: 0.75, transition: 100})
            else panel.apply(scope, id === "none" ? "reference" : "style", id)
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // 上半区：当前乐句白盒曲线预览台（手绘微调默认关闭）
        Loader {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.max(145, Math.min(198, panel.height * 0.30))
            objectName: "tuningStyleCurvePreview"
            visible: !!panel.view.source && !panel.distillOpen && !panel.renderDiffMode
            property bool visited: false
            active: !!panel.roll && !!panel.view.source && ((!panel.distillOpen && !panel.renderDiffMode) || visited)
            onLoaded: visited = true
            sourceComponent: Rectangle {
                color: panel.theme.bgSurface
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 8
                    spacing: 6
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        UiSegmentedControl {
                            theme: panel.theme
                            objectName: "tuningCurveChannel"
                            labels: [panel.t("音高"), panel.t("力度"), panel.t("张力"), panel.t("气声")]
                            currentIndex: panel.laneChannel
                            onActivated: idx => panel.laneChannel = idx
                        }
                        Button {
                            leadingGlyph: panel.controller.reviewAudioPlayingId ? "pause" : "play"
                            text: panel.controller.reviewAudioPlayingId ? panel.t("停止试听") : panel.t("播本句 (Space)")
                            onClicked: panel.auditionRequested()
                        }
                        Button {
                            objectName: "tuningOpenHarmonyButton"
                            text: panel.t("生成和声轨…")
                            onClicked: harmony.open()
                        }
                        UiStatusDot {
                            theme: panel.theme
                            state: panel.curveStatus.busy ? "running" : (panel.curveStatus.hasStylePitch ? "ready" : "idle")
                        }
                        Hint {
                            Layout.fillWidth: true
                            elide: Text.ElideRight
                            maximumLineCount: 1
                            text: panel.curveStatus.busy
                                ? panel.t("正在刷新当前乐句曲线预览…")
                                : panel.manualDraw
                                    ? (panel.laneChannel === 0
                                        ? panel.t("手绘微调已开启，可在下方曲线区手动修正局部走向。")
                                        : panel.t("拖拽可手绘当前参数曲线（左键绘制，右键擦除）。"))
                                    : panel.curveStatus.hasStylePitch
                                        ? panel.t("已刷新风格曲线预览（紫线为风格效果，灰线为原工程）。")
                                        : panel.t("只读预览当前乐句曲线；应用下方风格卡片或参数后立即刷新对照。")
                        }
                        UiButton {
                            objectName: "tuningDecimateCurveBtn"
                            theme: panel.theme
                            quiet: true
                            text: panel.t("曲线抽稀")
                            visible: panel.laneChannel === 0 && (panel.view.pitchEditReason === "" || panel.view.format === "svp")
                            enabled: !panel.view.busy
                            onClicked: panel.controller.decimateActivePitchCurve(8.0, 12)
                        }
                        UiButton {
                            objectName: "tuningManualDrawToggle"
                            theme: panel.theme
                            quiet: !panel.manualDraw
                            selected: panel.manualDraw
                            leadingGlyph: "edit"
                            text: panel.manualDraw ? panel.t("关闭手绘微调") : panel.t("手绘微调")
                            onClicked: panel.manualDraw = !panel.manualDraw
                        }
                    }
                    TuningParameterLane {
                        id: previewPitchLane
                        visible: panel.laneChannel === 0
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        theme: panel.theme
                        controller: panel.controller
                        roll: panel.roll
                        view: panel.view
                        studioMode: true
                        manualDrawEnabled: panel.manualDraw
                    }
                    UiG2Rect {
                        id: previewExprLane
                        objectName: "tuningExpressionLane"
                        visible: panel.laneChannel !== 0
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        radius: VwaTheme.radiusSm
                        fillColor: panel.theme.base
                        borderWidth: 1
                        borderColor: panel.theme.line
                        clip: true
                        readonly property string channel: ["", "loudness", "tension", "breathiness"][panel.laneChannel]
                        readonly property bool hasChannelCurve: panel.laneChannel === 1 ? !!panel.curveStatus.hasLoudness
                            : panel.laneChannel === 2 ? !!panel.curveStatus.hasTension
                            : panel.laneChannel === 3 ? !!panel.curveStatus.hasBreathiness : false
                        TuningCurvePaintItem {
                            objectName: "tuningExpressionGpuCurve"
                            anchors.fill: parent
                            visible: previewExprLane.visible && panel.pageActive
                            curveSource: panel.controller
                            curveChannel: "expr_" + previewExprLane.channel
                            curveRevision: panel.controller.gpuCurveRevision
                            layerStyle: ({
                                scale: panel.theme.scale || 1,
                                lineColor: String(panel.theme.line),
                                accentColor: String(panel.theme.accent)
                            })
                            projection: [panel.roll.visibleStart, panel.roll.visibleSpan, 12, Math.max(40, width - 24),
                                height * 0.5, -height * 0.40]
                        }
                        TuningCurvePaintItem {
                            objectName: "tuningExpressionLiveInk"
                            anchors.fill: parent
                            visible: previewExprLane.visible && exprMouse.drawing && exprMouse.livePoints.length >= 2
                            projection: [panel.roll.visibleStart, panel.roll.visibleSpan, 12, Math.max(40, width - 24),
                                height * 0.5, -height * 0.40]
                            layers: visible ? [{
                                rows: [{points: exprMouse.livePoints}],
                                color: exprMouse.activeTool === "erase" ? String(panel.theme.warning) : String(panel.theme.accent),
                                width: 2.0 * (panel.theme.scale || 1),
                                dash: exprMouse.activeTool === "erase" ? [5, 4] : []
                            }] : []
                        }
                        Hint {
                            anchors.centerIn: parent
                            visible: !previewExprLane.hasChannelCurve && !panel.curveStatus.busy && !panel.manualDraw
                            text: panel.t("当前通道暂无曲线变化，应用风格卡或勾选白盒参数后自动刷新。")
                        }
                        Hint {
                            objectName: "tuningExpressionDrawHint"
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            anchors.margins: 6
                            visible: panel.manualDraw && previewExprLane.visible
                            text: panel.t("拖拽可手绘当前参数曲线")
                        }
                        MouseArea {
                            id: exprMouse
                            objectName: "tuningExpressionMouse"
                            anchors.fill: parent
                            enabled: panel.manualDraw && previewExprLane.visible && !panel.view.busy && previewExprLane.channel.length > 0
                            acceptedButtons: Qt.LeftButton | Qt.RightButton
                            preventStealing: true
                            cursorShape: enabled ? Qt.CrossCursor : Qt.ArrowCursor
                            property bool drawing: false
                            property string activeTool: "draw"
                            property var livePoints: []
                            function samplePoint(mx, my) {
                                const plotW = Math.max(40, width - 24)
                                const u = Math.max(0, Math.min(1, (mx - 12) / plotW))
                                const sec = panel.roll.visibleStart + u * panel.roll.visibleSpan
                                const halfH = Math.max(1, height * 0.40)
                                const val = Math.max(-1.0, Math.min(1.0, (height * 0.5 - my) / halfH))
                                return [sec, val]
                            }
                            function appendPoint(mx, my, force) {
                                const pt = samplePoint(mx, my)
                                const pts = livePoints.slice()
                                const last = pts.length ? pts[pts.length - 1] : null
                                if (!force && last
                                        && Math.abs(last[0] - pt[0]) < panel.roll.visibleSpan * 0.004
                                        && Math.abs(last[1] - pt[1]) < 0.015)
                                    return
                                if (pts.length >= 512) pts[pts.length - 1] = pt
                                else pts.push(pt)
                                livePoints = pts
                            }
                            onPressed: mouse => {
                                drawing = true
                                activeTool = mouse.button === Qt.RightButton ? "erase" : "draw"
                                livePoints = []
                                appendPoint(mouse.x, mouse.y, true)
                            }
                            onPositionChanged: mouse => {
                                if (drawing) appendPoint(mouse.x, mouse.y, false)
                            }
                            onReleased: mouse => {
                                if (!drawing) return
                                appendPoint(mouse.x, mouse.y, true)
                                const payload = livePoints.slice()
                                const tool = activeTool
                                drawing = false
                                livePoints = []
                                if (payload.length > 0 && previewExprLane.channel.length > 0)
                                    panel.controller.paintExpression(previewExprLane.channel, tool, payload)
                            }
                            onCanceled: {
                                drawing = false
                                livePoints = []
                            }
                        }
                    }
                }
            }
        }
        UiDivider { visible: !!panel.view.source && !panel.distillOpen && !panel.renderDiffMode; theme: panel.theme; Layout.fillWidth: true }

        // 下半区：成品质检（顶部第 3 个 Tab：原唱 vs 渲染干声逐句声学 Diff 与 A/B 试听）
        Loader {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: panel.renderDiffMode
            property bool visited: false
            active: (panel.renderDiffMode) || visited
            onLoaded: visited = true
            sourceComponent: TuningRenderDiffCard {
                controller: panel.controller
                theme: panel.theme
                onCloseRequested: panel.renderDiffCloseRequested()
            }
        }

        // 下半区：白盒风格蒸馏内嵌卡片（点击蒸馏/管理风格卡时原地覆盖，不跳转旧全屏页）
        Loader {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: panel.distillOpen && !panel.renderDiffMode
            property bool visited: false
            active: (panel.distillOpen && !panel.renderDiffMode) || visited
            onLoaded: visited = true
            sourceComponent: TuningInlineDistillCard {
                controller: panel.controller
                theme: panel.theme
                selectedCount: panel.selectedCount
                onCloseRequested: {
                    panel._pickAfterSave = false
                    panel.distillOpen = false
                }
                onSaveAndPickRequested: panel._pickAfterSave = true
            }
        }

        // 下半区：左右双栏紧凑卡片（左：表达来源与白盒参数 / 风格卡片；右：多风格总览与常驻宿主能力清单）
        Loader {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: !panel.distillOpen && !panel.renderDiffMode
            property bool visited: false
            active: !!panel.view.source && ((!panel.distillOpen && !panel.renderDiffMode) || visited)
            onLoaded: visited = true
            id: styleControls
            sourceComponent: ScrollView {
                readonly property var values: ({
                    strength: strength.value, pitch: pitch.value, dynamics: dynamics.value,
                    adherence: adherence.value, transition: transition.value
                })
                clip: true
                contentWidth: availableWidth
                ScrollBar.vertical: UiScrollBar { theme: panel.theme }
                RowLayout {
                    width: parent.width
                    spacing: 12
                    anchors.margins: 12

                    // 左卡：白盒表达配置 (~60%)
                    UiCard {
                        theme: panel.theme
                        Layout.fillWidth: true
                        Layout.preferredWidth: 3
                        Layout.alignment: Qt.AlignTop
                        Layout.margins: 12
                        Layout.rightMargin: 0
                        implicitHeight: leftCardCol.implicitHeight + 24
                        ColumnLayout {
                            id: leftCardCol
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 12
                            spacing: 10
                            RowLayout {
                                Layout.fillWidth: true
                                SectionTitle { text: panel.selectionHeading; Layout.fillWidth: true }
                                Button {
                                    quiet: true
                                    leadingGlyph: "palette"
                                    text: panel.t("风格卡片库")
                                    onClicked: panel.openDistillCard()
                                }
                            }
                            UiSegmentedControl {
                                objectName: "phraseSource"
                                theme: panel.theme
                                Layout.fillWidth: true
                                labels: panel.sources
                                currentIndex: panel.mode
                                onActivated: i => panel.mode = i
                            }

                            // 参考原唱绑定条（紧贴原唱 / 原唱+染色时显示）
                            UiG2Rect {
                                visible: panel.mode !== 1
                                Layout.fillWidth: true
                                implicitHeight: refRow.implicitHeight + 12
                                radius: VwaTheme.radiusSm
                                fillColor: panel.theme.bgRaised
                                borderWidth: 1
                                borderColor: panel.theme.line
                                RowLayout {
                                    id: refRow
                                    anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                    anchors.margins: 8
                                    spacing: 8
                                    Label {
                                        Layout.fillWidth: true
                                        color: panel.controller.studioReference ? panel.theme.text : panel.theme.muted
                                        font.pixelSize: 12
                                        elide: Text.ElideMiddle
                                        text: panel.controller.studioReference
                                            ? panel.t("参考原唱：") + panel.fileName(panel.controller.studioReference)
                                            : panel.t("尚未绑定参考原唱干声（绑定后可提取原唱音高与唱腔）")
                                    }
                                    Button {
                                        text: panel.controller.studioReference ? panel.t("更换原唱") : panel.t("选择参考原唱")
                                        onClicked: panel.referenceRequested()
                                    }
                                }
                            }

                            // 可视化风格卡片网格（套用风格卡片 / 原唱+风格染色时显示；限高滚动保证下方滑块与应用按钮常驻首屏）
                            ColumnLayout {
                                visible: panel.mode !== 0
                                Layout.fillWidth: true
                                spacing: 6
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    SectionTitle { text: panel.t("选择白盒风格卡片"); Layout.fillWidth: true }
                                    Hint {
                                        visible: panel.styleCards.length > 4
                                        text: panel.t("共 {0} 张").replace("{0}", panel.styleCards.length)
                                    }
                                    Button {
                                        quiet: true
                                        leadingGlyph: "plus"
                                        text: panel.selectedCount > 1
                                            ? panel.t("批量蒸馏") + " (" + panel.selectedCount + ")"
                                            : panel.t("蒸馏新卡")
                                        enabled: panel.rows.length > 0
                                        onClicked: panel.phrases.distill()
                                    }
                                }
                                ScrollView {
                                    id: cardScroll
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: Math.min(cardFlow.implicitHeight + 4, 216)
                                    clip: true
                                    contentWidth: availableWidth
                                    ScrollBar.vertical: UiScrollBar { theme: panel.theme }
                                    Flow {
                                        id: cardFlow
                                        width: cardScroll.availableWidth
                                        spacing: 8
                                        Repeater {
                                            model: panel.styleCards
                                            delegate: UiG2Rect {
                                                id: cardTile
                                                required property var modelData
                                                readonly property bool picked: panel.selectedCard === modelData.id
                                                width: Math.max(136, Math.min(196, (cardFlow.width - 16) / 2))
                                                implicitHeight: tileCol.implicitHeight + 14
                                                radius: VwaTheme.radiusMd
                                                fillColor: picked ? Qt.alpha(modelData.color || panel.theme.accent, 0.18) : panel.theme.bgRaised
                                                borderWidth: picked ? 1.5 : 1
                                                borderColor: picked ? (modelData.color || panel.theme.accent) : panel.theme.line
                                                ColumnLayout {
                                                    id: tileCol
                                                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                                    anchors.margins: 8
                                                    spacing: 3
                                                    RowLayout {
                                                        Layout.fillWidth: true
                                                        spacing: 6
                                                        Rectangle {
                                                            width: 8; height: 8; radius: width / 2
                                                            color: cardTile.modelData.color || panel.theme.accent
                                                        }
                                                        Label {
                                                            Layout.fillWidth: true
                                                            text: cardTile.modelData.label
                                                            color: panel.theme.text
                                                            font.weight: Font.DemiBold
                                                            font.pixelSize: 12
                                                            elide: Text.ElideRight
                                                        }
                                                    }
                                                    Label {
                                                        Layout.fillWidth: true
                                                        text: cardTile.modelData.summary
                                                        color: panel.theme.muted
                                                        font.pixelSize: 11
                                                        wrapMode: Text.Wrap
                                                        maximumLineCount: 2
                                                        elide: Text.ElideRight
                                                    }
                                                }
                                                MouseArea {
                                                    anchors.fill: parent
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: panel.selectedCard = cardTile.modelData.id
                                                }
                                            }
                                        }
                                        UiG2Rect {
                                            width: Math.max(136, Math.min(196, (cardFlow.width - 16) / 2))
                                            implicitHeight: 58
                                            radius: VwaTheme.radiusMd
                                            fillColor: "transparent"
                                            borderWidth: 1
                                            borderColor: panel.theme.accent
                                            ColumnLayout {
                                                anchors.centerIn: parent
                                                spacing: 2
                                                Label {
                                                    Layout.alignment: Qt.AlignHCenter
                                                    text: "+ " + panel.t("从选中乐句蒸馏新卡")
                                                    color: panel.theme.accent
                                                    font.weight: Font.Medium
                                                    font.pixelSize: 12
                                                }
                                                Label {
                                                    Layout.alignment: Qt.AlignHCenter
                                                    text: panel.t("提取唱腔保存复用")
                                                    color: panel.theme.muted
                                                    font.pixelSize: 10
                                                }
                                            }
                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                enabled: panel.rows.length > 0
                                                onClicked: panel.phrases.distill()
                                            }
                                        }
                                    }
                                }
                            }

                            // 具体白盒参数勾选（紧贴原唱 / 原唱+染色时显示，与准备页口径一致）
                            ColumnLayout {
                                visible: panel.mode !== 1 && panel.channelStates.length > 0
                                Layout.fillWidth: true
                                spacing: 6
                                RowLayout {
                                    Layout.fillWidth: true
                                    SectionTitle { text: panel.t("写入哪些白盒参数"); Layout.fillWidth: true }
                                    UiSegmentedControl {
                                        theme: panel.theme
                                        labels: [panel.t("稀疏可手修"), panel.t("紧贴精细")]
                                        currentIndex: panel.phrases.expressionDensity === "dense" ? 1 : 0
                                        onActivated: i => panel.phrases.setExpressionDensity(i === 1 ? "dense" : "editable")
                                    }
                                }
                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    Repeater {
                                        model: panel.channelStates
                                        delegate: UiCheckBox {
                                            required property var modelData
                                            theme: panel.theme
                                            text: modelData.note ? (modelData.label + " (" + modelData.note + ")") : modelData.label
                                            checked: !!modelData.checked
                                            enabled: !!modelData.supported && !panel.controller.view.busy
                                            onToggled: panel.phrases.setReferenceChannel(modelData.key, checked)
                                        }
                                    }
                                }
                            }

                            // 紧凑动态滑块（绝不显示当前模式无意义的滑块）
                            GridLayout {
                                Layout.fillWidth: true
                                columns: leftCardCol.width > 420 ? 2 : 1
                                columnSpacing: 14
                                rowSpacing: 6
                                Amount { id: adherence; key: "adherence"; visible: panel.mode !== 1; fieldLabel: panel.t("原唱贴合度") }
                                Amount { id: strength; key: "strength"; visible: panel.mode !== 0; fieldLabel: panel.t("风格强度") }
                                Amount { id: pitch; key: "pitch"; fieldLabel: panel.t("音高表现力") }
                                Amount { id: dynamics; key: "dynamics"; fieldLabel: panel.t("唱腔动态") }
                                Amount {
                                    id: transition; key: "transition"
                                    visible: panel.mode !== 0 || panel.customSummary.length > 0
                                    fieldLabel: panel.t("句间平滑过渡")
                                    to: 500; stepSize: 10
                                    valueText: Math.round(value) + " ms"
                                }
                            }

                            // 提交与快捷操作（不重复放导出/外部打开）
                            Flow {
                                Layout.fillWidth: true
                                spacing: 6
                                Button {
                                    objectName: "applyPhraseStyle"
                                    primary: true
                                    leadingGlyph: "check"
                                    text: panel.selectedCount > 1
                                        ? panel.t("批量应用") + " (" + panel.selectedCount + ")"
                                        : panel.t("应用到选中乐句")
                                    enabled: panel.rows.length > 0 && !panel.controller.view.busy
                                    onClicked: panel.apply("selected", ["reference", "style", "blend"][panel.mode], panel.selectedCard)
                                }
                                Button {
                                    objectName: "distillSelectedPhrases"
                                    leadingGlyph: "palette"
                                    text: panel.selectedCount > 1
                                        ? panel.t("批量蒸馏") + " (" + panel.selectedCount + ")"
                                        : panel.t("蒸馏风格卡")
                                    enabled: panel.rows.length > 0 && !panel.controller.view.busy
                                    onClicked: panel.phrases.distill()
                                }
                                Button { leadingGlyph: "copy"; text: panel.t("复制配置"); onClicked: panel.phrases.apply("copy", {}) }
                                Button { visible: panel.phrases.canPaste; leadingGlyph: "clipboard"; text: panel.t("粘贴配置"); onClicked: panel.phrases.apply("paste", {}) }
                                Button {
                                    quiet: true
                                    leadingGlyph: "restore"
                                    text: panel.t("恢复继承底色")
                                    enabled: panel.customSummary.length > 0
                                    onClicked: panel.phrases.clearSelectedStyles()
                                }
                            }
                        }
                    }

                    // 右卡：轨道底色、多风格总览与常驻宿主能力清单 (~40%)
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 2
                        Layout.alignment: Qt.AlignTop
                        Layout.margins: 12
                        Layout.leftMargin: 0
                        spacing: 10

                        UiCard {
                            theme: panel.theme
                            Layout.fillWidth: true
                            implicitHeight: overviewCol.implicitHeight + 24
                            ColumnLayout {
                                id: overviewCol
                                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                anchors.margins: 12
                                spacing: 8
                                SectionTitle { text: panel.t("轨道默认底色与多风格总览") }
                                BasePicker { backing: false }
                                BasePicker { backing: true; visible: panel.phrases.hasBackingTrack }
                                UiDivider { theme: panel.theme; Layout.fillWidth: true }
                                Hint {
                                    Layout.fillWidth: true
                                    text: panel.customSummary.length > 0
                                        ? panel.t("当前轨道已定制 {0} 段局部风格，其余乐句继承默认底色。").replace("{0}", panel.customSummary.length)
                                        : panel.t("当前轨道全部乐句均继承默认底色。在左栏多选副歌等乐句即可单独套用风格。")
                                }
                                Flow {
                                    visible: panel.customSummary.length > 0
                                    Layout.fillWidth: true
                                    spacing: 6
                                    Repeater {
                                        model: panel.customSummary
                                        delegate: UiButton {
                                            required property var modelData
                                            theme: panel.theme
                                            quiet: true
                                            text: modelData.rangeText + " · " + modelData.label
                                            onClicked: {
                                                panel.phrases.select(modelData.first, false, false)
                                                if (modelData.last > modelData.first)
                                                    panel.phrases.select(modelData.last, true, false)
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // 常驻目标宿主能力清单（打开即可见，应用后原地展示回执）
                        UiCard {
                            objectName: "tuningHostCapabilityCard"
                            theme: panel.theme
                            Layout.fillWidth: true
                            visible: !!panel.hostCaps.available
                            implicitHeight: capCol.implicitHeight + 24
                            ColumnLayout {
                                id: capCol
                                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                anchors.margins: 12
                                spacing: 6
                                RowLayout {
                                    Layout.fillWidth: true
                                    SectionTitle { text: panel.t("当前格式支持能力"); Layout.fillWidth: true }
                                    UiBadge { theme: panel.theme; text: String(panel.hostCaps.formatLabel || "") }
                                }
                                RowLayout {
                                    visible: (panel.hostCaps.direct || []).length > 0
                                    Layout.fillWidth: true
                                    spacing: 6
                                    UiStatusDot { theme: panel.theme; state: "ready"; Layout.alignment: Qt.AlignTop; Layout.topMargin: 4 }
                                    Hint {
                                        Layout.fillWidth: true
                                        color: panel.theme.text
                                        text: panel.t("直接写入：") + (panel.hostCaps.direct || []).join(" · ")
                                    }
                                }
                                RowLayout {
                                    visible: (panel.hostCaps.approximated || []).length > 0
                                    Layout.fillWidth: true
                                    spacing: 6
                                    UiStatusDot { theme: panel.theme; state: "warning"; Layout.alignment: Qt.AlignTop; Layout.topMargin: 4 }
                                    Hint {
                                        Layout.fillWidth: true
                                        text: panel.t("近似映射：") + (panel.hostCaps.approximated || []).join(" · ")
                                    }
                                }
                                RowLayout {
                                    visible: (panel.hostCaps.unsupported || []).length > 0
                                    Layout.fillWidth: true
                                    spacing: 6
                                    UiStatusDot { theme: panel.theme; state: "error"; Layout.alignment: Qt.AlignTop; Layout.topMargin: 4 }
                                    Hint {
                                        Layout.fillWidth: true
                                        text: panel.t("当前软件不支持：") + (panel.hostCaps.unsupported || []).join(" · ")
                                    }
                                }
                                NegotiationReceiptCard {
                                    theme: panel.theme
                                    Layout.fillWidth: true
                                    receipt: panel.controller.view.negotiationReceipt || ({})
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    Button {
                                        id: finalizeBtn
                                        objectName: "tuningHostFinalizeBtn"
                                        Layout.fillWidth: true
                                        leadingGlyph: "export_file"
                                        enabled: !!panel.view.source && !panel.view.busy
                                        text: panel.t("宿主体检打包")
                                        onClicked: {
                                            panel.controller.inspectHostReadiness()
                                            hostFinalizePopover.openAt(finalizeBtn)
                                        }
                                    }
                                }
                                Hint {
                                    Layout.fillWidth: true
                                    text: panel.t("调整满意后，点击右上角「导出工程」保存新副本，或使用「宿主体检打包」生成便携交付包。")
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    UiPopover {
        id: hostFinalizePopover
        objectName: "tuningHostFinalizePopover"
        theme: panel.theme
        width: Math.min(440, Math.max(320, panel.width - 32))
        title: panel.t("宿主体检与便携打包")
        subtitle: panel.t("核查声库绑定、伴奏路径与曲线密度，导出含清单的便携交付目录。")
        readonly property var readiness: panel.controller.hostReadiness || ({})
        contentItem: ColumnLayout {
            spacing: 10
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                UiStatusDot {
                    theme: panel.theme
                    state: hostFinalizePopover.readiness.error ? "error"
                        : hostFinalizePopover.readiness.host_ready ? "ready" : "warning"
                }
                Label {
                    Layout.fillWidth: true
                    color: panel.theme.text
                    font.weight: Font.DemiBold
                    font.pixelSize: 12
                    text: hostFinalizePopover.readiness.error
                        ? String(hostFinalizePopover.readiness.error)
                        : hostFinalizePopover.readiness.host_ready
                            ? panel.t("宿主就绪，可直接交付")
                            : panel.t("发现 {0} 处阻断项，建议打包时补齐").replace("{0}", Number(hostFinalizePopover.readiness.blocker_count || 0))
                }
                UiBadge {
                    theme: panel.theme
                    visible: !!hostFinalizePopover.readiness.target_host
                    text: String(hostFinalizePopover.readiness.target_host || "").toUpperCase()
                }
            }
            ColumnLayout {
                visible: (hostFinalizePopover.readiness.blockers || []).length > 0
                Layout.fillWidth: true
                spacing: 4
                Repeater {
                    model: (hostFinalizePopover.readiness.blockers || []).slice(0, 6)
                    delegate: UiG2Rect {
                        required property var modelData
                        Layout.fillWidth: true
                        implicitHeight: blockerText.implicitHeight + 10
                        radius: panel.theme.radiusSm
                        fillColor: panel.theme.bgRaised
                        borderWidth: 1
                        borderColor: panel.theme.line
                        Hint {
                            id: blockerText
                            anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            anchors.margins: 6
                            color: panel.theme.warning
                            text: String(modelData.message || modelData.code || "")
                        }
                    }
                }
            }
            ColumnLayout {
                visible: (hostFinalizePopover.readiness.warnings || []).length > 0
                Layout.fillWidth: true
                spacing: 4
                Repeater {
                    model: (hostFinalizePopover.readiness.warnings || []).slice(0, 4)
                    delegate: Hint {
                        required property var modelData
                        Layout.fillWidth: true
                        text: "• " + String(modelData.message || "")
                    }
                }
            }
            UiTextField {
                id: hostVoicebankField
                objectName: "tuningHostVoicebankField"
                theme: panel.theme
                Layout.fillWidth: true
                placeholderText: panel.t("声库名称（可选，如 Asterian / 诗岸）")
                Accessible.name: panel.t("声库名称")
            }
            UiCheckBox {
                id: hostDropEmptyCheck
                objectName: "tuningHostDropEmptyCheck"
                theme: panel.theme
                text: panel.t("自动剔除空轨")
                checked: false
            }
            Hint {
                visible: !!hostFinalizePopover.readiness.lastExportPath
                Layout.fillWidth: true
                color: panel.theme.accent
                text: panel.t("最近打包：") + String(hostFinalizePopover.readiness.lastExportPath || "")
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Button {
                    objectName: "tuningHostRefreshBtn"
                    quiet: true
                    text: panel.t("重新体检")
                    onClicked: panel.controller.inspectHostReadiness()
                }
                Item { Layout.fillWidth: true }
                Button {
                    objectName: "tuningHostExportPackBtn"
                    primary: true
                    enabled: !!panel.view.source && !panel.view.busy && !hostFinalizePopover.readiness.error
                    text: panel.t("导出便携宿主包…")
                    onClicked: {
                        hostPackFolderDialog.currentFolder = panel.controller.suggestedProjectExportFolder()
                        hostPackFolderDialog.open()
                    }
                }
            }
        }
    }

    FolderDialog {
        id: hostPackFolderDialog
        objectName: "tuningHostPackFolderDialog"
        title: panel.t("选择便携宿主包导出目录")
        onAccepted: {
            const folder = selectedFolder
            const vb = hostVoicebankField.text
            const dropEmpty = hostDropEmptyCheck.checked
            Qt.callLater(() => panel.controller.exportHostPortablePack(folder, vb, dropEmpty))
        }
    }
}
