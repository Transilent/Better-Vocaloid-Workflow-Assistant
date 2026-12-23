import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Item {
    id: board
    objectName: "styleWorkshop"
    required property QtObject theme
    required property QtObject controller
    readonly property var dataView: controller.board
    readonly property var pitchFeatures: [
        {key:"onset", label:qsTr("起音滑音"), low:-240, high:240},
        {key:"connection", label:qsTr("连音过渡"), low:0, high:25},
        {key:"vibrato", label:qsTr("长音颤音"), low:0, high:60},
        {key:"release", label:qsTr("句尾收束"), low:-240, high:240}
    ]
    readonly property var timbreFeatures: [
        {key:"loudness", label:qsTr("句尾力度"), low:-12, high:12},
        {key:"tension", label:qsTr("发声紧度（张力）"), low:-.35, high:.35},
        {key:"breathiness", label:qsTr("气声轻重"), low:-.30, high:.30},
        {key:"voicing", label:qsTr("发声强度"), low:-.18, high:0}
    ]
    property string chosenTag: ""
    property var target: ({})
    property var pendingScores: []
    property var pendingAudios: []
    property var pendingAudioRanges: ({})
    property var pendingPairAnchors: ({})
    readonly property var pendingPairs: {
        const scores = pendingScores || []
        const audios = pendingAudios || []
        const stemOf = u => {
            const name = String(u || "").replace(/\\/g, "/").split("/").pop() || ""
            return name.replace(/\.[^.]+$/, "").toLowerCase()
        }
        const byStem = {}
        for (const a of audios) byStem[stemOf(a)] = a
        const usedAudios = new Set()
        const rows = scores.map((s, idx) => {
            const st = stemOf(s)
            const matched = byStem[st] || ""
            if (matched) usedAudios.add(matched)
            return { project: s, audio: matched, mode: matched ? "paired" : "score", index: idx }
        })
        const unmatchedAudios = audios.filter(a => !usedAudios.has(a))
        // Pair remaining audios with unpaired scores if both exist; otherwise keep standalone dry vocals!
        let ui = 0
        for (let i = 0; i < rows.length && ui < unmatchedAudios.length; ++i) {
            if (!rows[i].audio) {
                rows[i].audio = unmatchedAudios[ui++]
                rows[i].mode = "paired"
            }
        }
        while (ui < unmatchedAudios.length) {
            rows.push({ project: "", audio: unmatchedAudios[ui++], mode: "audio", index: rows.length })
        }
        return rows
    }
    function fileNameOf(u) {
        const raw = decodeURIComponent(String(u || "").replace(/^file:\/+/, "").replace(/\\/g, "/"))
        return raw.split("/").pop() || ""
    }
    function addPendingFiles(urls) {
        const nextScores = (pendingScores || []).slice()
        const nextAudios = (pendingAudios || []).slice()
        for (const raw of (urls || [])) {
            const s = String(raw || "")
            const low = s.toLowerCase()
            if (/\.(svp|ustx|vpr|vprx|vsqx|acep)$/.test(low)) {
                if (!nextScores.includes(s)) nextScores.push(s)
            } else if (/\.(wav|mp3|flac|m4a|ogg|aac)$/.test(low)) {
                if (!nextAudios.includes(s)) nextAudios.push(s)
            }
        }
        pendingScores = nextScores
        pendingAudios = nextAudios
    }
    function removePendingRow(pair) {
        if (!pair) return
        if (pair.mode === "paired") setPendingAnchor(pairKey(pair), null)
        if (pair.project)
            pendingScores = (pendingScores || []).filter(s => s !== pair.project)
        if (pair.audio) {
            pendingAudios = (pendingAudios || []).filter(a => a !== pair.audio)
            setPendingRange(pair.audio, null)
        }
    }
    function setPendingRange(audio, range) {
        const ranges = Object.assign({}, pendingAudioRanges)
        if (range) ranges[audio] = range
        else delete ranges[audio]
        pendingAudioRanges = ranges
    }
    function pairKey(row) { return row.project + "|" + row.audio }
    function setPendingAnchor(key, anchor) {
        const anchors = Object.assign({}, pendingPairAnchors)
        if (anchor) anchors[key] = anchor
        else delete anchors[key]
        pendingPairAnchors = anchors
    }
    function referenceBatch() {
        return pendingPairs.map(row => {
            const anchor = pendingPairAnchors[pairKey(row)]
            return {project: row.project || "", audio: row.audio || "",
                    audioRange: row.mode === "audio" ? pendingAudioRanges[row.audio] || null : null,
                    audioZero: row.mode === "paired" && anchor ? anchor[0] - anchor[1] : null}
        })
    }
    function clearPendingRefs() {
        pendingScores = []
        pendingAudios = []
        pendingAudioRanges = ({})
        pendingPairAnchors = ({})
    }
    readonly property var allStyles: controller.boardLibrary || []
    readonly property var tags: {
        const collected = []
        for (const row of allStyles)
            for (const tag of row.tags || [])
                if (!collected.includes(tag)) collected.push(tag)
        return collected.sort()
    }
    readonly property var visibleStyles: {
        const words = query.text.trim().toLowerCase()
        return allStyles.filter(row => {
            const labels = row.tags || []
            return (!chosenTag || labels.includes(chosenTag))
                && (!words || [row.name, ...labels].some(value => value.toLowerCase().includes(words)))
        })
    }

    function t(value) { return quickTranslation.text(value) }
    function importStyle() { inbound.open() }
    function newStyle() { controller.newBoardStyle(); titleEntry.forceActiveFocus() }
    Component.onCompleted: controller.refreshBoardLibrary()

    component Action: UiButton { theme: board.theme; font.pixelSize: 13 }
    component Field: UiTextField { theme: board.theme }
    component Heading: Label { color: board.theme.text; font.pixelSize: 16; font.weight: Font.DemiBold }
    component Hint: Label {
        color: board.theme.muted; font.pixelSize: 12
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }
    component Box: UiGroupedSection { theme: board.theme; Layout.fillWidth: true }
    component Strength: UiSlider {
        required property string field
        theme: board.theme; Layout.fillWidth: true; compact: true
        value: board.dataView.features[field] || 0
        onMoved: board.controller.setBoardFeature(field, value)
    }
    component TimbreCurve: Canvas {
        id: timbreGraph
        required property string channel
        required property real limit
        readonly property var curve: board.dataView.timbrePreview[channel] || []
        readonly property var evidence: board.dataView.learnedCurves[channel] || []
        onCurveChanged: requestPaint()
        onEvidenceChanged: requestPaint()
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        Connections {
            target: board.theme
            function onDarkChanged() { timbreGraph.requestPaint() }
        }
        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            const y = value => height * (0.5 - 0.45 * Math.max(-1, Math.min(1, value / limit)))
            const trace = (points, color, dashed) => {
                if (points.length < 2) return
                ctx.beginPath()
                ctx.setLineDash(dashed ? [3, 3] : [])
                ctx.strokeStyle = color
                points.forEach((point, index) => {
                    if (index === 0) ctx.moveTo(point[0] * width, y(point[1]))
                    else ctx.lineTo(point[0] * width, y(point[1]))
                })
                ctx.stroke()
            }
            trace([[0, 0], [1, 0]], board.theme.line, false)
            trace(evidence, board.theme.muted, true)
            trace(curve.map((value, index) => [index / (curve.length - 1), value]), board.theme.accent, false)
        }
    }
    component Expert: UiSettingRow {
        required property string field
        required property int minimum
        required property int maximum
        required property string unit
        theme: board.theme; Layout.fillWidth: true
        action: Field {
            implicitWidth: 94
            text: String(board.dataView.features[field])
            validator: DoubleValidator { bottom: minimum; top: maximum; decimals: unit === "Hz" ? 1 : 0 }
            onEditingFinished: if (acceptableInput) board.controller.setBoardFeature(field, Number(text))
        }
    }
    component Envelope: Canvas {
        id: graph
        required property var features
        property var baseFeatures: null
        property bool hasReference: false
        property int kind: 0
        property bool compact: false
        onFeaturesChanged: requestPaint()
        onBaseFeaturesChanged: requestPaint()
        onHasReferenceChanged: requestPaint()
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onKindChanged: requestPaint()
        Connections {
            target: board.theme
            function onDarkChanged() { graph.requestPaint() }
        }
        function pulse(x, center, radius) {
            const u = Math.max(0, 1 - Math.abs(x - center) / radius)
            return u * u * (3 - 2 * u)
        }
        function baseNotePitch(x) {
            if (kind === 1) return x < .48 ? -.30 : .30
            return 0
        }
        function pitchCurve(f, x) {
            if (!f) return baseNotePitch(x)
            if (compact)
                return .52 * (f[0] * pulse(x, .12, .14) - f[1] * pulse(x, .36, .18)
                    + f[2] * Math.sin(35 * x) * pulse(x, .62, .25) + f[3] * pulse(x, .88, .15))
            if (kind === 0) {
                if (x < .12) return 0
                const t = (x - .12) / .82
                const w = Math.max(.08, (f.onsetMs || 120) / 520)
                return (f.onset || 0) / 240 * pulse(t, .06, w)
            }
            if (kind === 1) {
                const w = Math.max(.06, (f.connectionMs || 100) / 700)
                const smooth = 1 / (1 + Math.exp(-(x - .48) / (w * .32)))
                const step = -.30 + .60 * smooth
                const blend = Math.min(1, (f.connection || 0) / 25)
                const rawStep = baseNotePitch(x)
                const overshoot = (f.connection || 0) / 25 * .22 * pulse(x, .52, w)
                return rawStep * (1 - blend * .75) + step * (blend * .75) + overshoot
            }
            if (kind === 2) {
                const startX = .10 + Math.min(.55, (f.vibratoMs || 300) / 1400)
                const since = x - startX
                if (since <= 0) return 0
                const env = Math.min(1, since * 6.5) * (x > .92 ? Math.max(0, (1 - x) / .08) : 1)
                return (f.vibrato || 0) / 60 * .78 * env * Math.sin(2 * Math.PI * (f.vibratoRate || 5.3) * since * 1.15)
            }
            const t = x / .90
            const w = Math.max(.08, (f.releaseMs || 200) / 800)
            return (f.release || 0) / 240 * pulse(t, .90, w)
        }
        onPaint: {
            const ctx = getContext("2d")
            ctx.clearRect(0, 0, width, height)
            const center = height * (kind === 3 && !compact ? .44 : .50)
            const amp = height * (compact ? .40 : .34)
            if (!compact) {
                ctx.fillStyle = board.theme.dark ? "rgba(255,255,255,0.06)" : "rgba(15,23,42,0.05)"
                ctx.strokeStyle = board.theme.lineSubtle
                ctx.lineWidth = 1
                if (kind === 0) {
                    ctx.fillRect(width * .12, center - 11, width * .82, 22)
                    ctx.strokeRect(width * .12, center - 11, width * .82, 22)
                } else if (kind === 1) {
                    const yLow = center + .30 * amp, yHigh = center - .30 * amp
                    ctx.fillRect(width * .06, yLow - 9, width * .40, 18)
                    ctx.strokeRect(width * .06, yLow - 9, width * .40, 18)
                    ctx.fillRect(width * .48, yHigh - 9, width * .46, 18)
                    ctx.strokeRect(width * .48, yHigh - 9, width * .46, 18)
                } else if (kind === 2) {
                    ctx.fillRect(width * .06, center - 11, width * .88, 22)
                    ctx.strokeRect(width * .06, center - 11, width * .88, 22)
                } else {
                    ctx.fillRect(width * .06, center - 10, width * .84, 20)
                    ctx.strokeRect(width * .06, center - 10, width * .84, 20)
                    // Loudness envelope bar at bottom for release dynamics
                    const loud = (features && typeof features.loudness === "number") ? features.loudness : 0
                    const baseLoud = (baseFeatures && typeof baseFeatures.loudness === "number") ? baseFeatures.loudness : 0
                    const barY = height - 10
                    ctx.fillStyle = board.theme.dark ? "rgba(124,92,255,0.18)" : "rgba(99,102,241,0.16)"
                    const normAfter = Math.max(.08, Math.min(1, .5 + loud / 24))
                    ctx.fillRect(width * .06, barY - 6 * normAfter, width * .84, 6 * normAfter)
                    if (hasReference && Math.abs(loud - baseLoud) > .05) {
                        const normBefore = Math.max(.08, Math.min(1, .5 + baseLoud / 24))
                        ctx.strokeStyle = board.theme.muted
                        ctx.setLineDash([3, 3])
                        ctx.beginPath()
                        ctx.moveTo(width * .06, barY - 6 * normBefore)
                        ctx.lineTo(width * .90, barY - 6 * normBefore)
                        ctx.stroke()
                        ctx.setLineDash([])
                    }
                }
            }
            ctx.lineWidth = 1; ctx.strokeStyle = board.theme.lineSubtle
            ctx.beginPath(); ctx.moveTo(0, center); ctx.lineTo(width, center); ctx.stroke()
            const samples = 100
            const basePts = []
            const curPts = []
            for (let i = 0; i <= samples; ++i) {
                const x = i / samples
                const bv = compact ? 0 : (hasReference && baseFeatures ? pitchCurve(baseFeatures, x) : baseNotePitch(x))
                const cv = pitchCurve(features, x)
                basePts.push([x * width, center - Math.max(-1, Math.min(1, bv)) * amp])
                curPts.push([x * width, center - Math.max(-1, Math.min(1, cv)) * amp])
            }
            if (!compact) {
                // Shaded delta band between baseline and current adjusted curve
                ctx.fillStyle = board.theme.dark ? "rgba(139,116,255,0.20)" : "rgba(99,102,241,0.16)"
                ctx.beginPath()
                for (let i = 0; i <= samples; ++i) {
                    if (!i) ctx.moveTo(curPts[i][0], curPts[i][1])
                    else ctx.lineTo(curPts[i][0], curPts[i][1])
                }
                for (let i = samples; i >= 0; --i)
                    ctx.lineTo(basePts[i][0], basePts[i][1])
                ctx.closePath()
                ctx.fill()

                // Dashed baseline (unmodified note or imported reference)
                ctx.strokeStyle = board.theme.muted
                ctx.lineWidth = 1.4
                ctx.setLineDash([4, 3])
                ctx.beginPath()
                for (let i = 0; i <= samples; ++i) {
                    if (!i) ctx.moveTo(basePts[i][0], basePts[i][1])
                    else ctx.lineTo(basePts[i][0], basePts[i][1])
                }
                ctx.stroke()
                ctx.setLineDash([])
            }
            // Solid adjusted curve
            ctx.lineWidth = compact ? 1.5 : 2.2
            ctx.lineCap = "round"; ctx.lineJoin = "round"
            ctx.strokeStyle = board.theme.accent
            ctx.beginPath()
            for (let i = 0; i <= samples; ++i) {
                if (!i) ctx.moveTo(curPts[i][0], curPts[i][1])
                else ctx.lineTo(curPts[i][0], curPts[i][1])
            }
            ctx.stroke()
        }
    }

    RowLayout {
        anchors.left: parent.left; anchors.right: parent.right
        anchors.top: parent.top; anchors.bottom: saveBar.top
        spacing: 0
        ScrollView {
            id: workbench
            objectName: "styleWorkbench"
            Layout.fillWidth: true; Layout.fillHeight: true
            Layout.preferredWidth: 595
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: workbench.availableWidth
                spacing: 14
                Heading { Layout.leftMargin: 16; Layout.topMargin: 17; text: board.t("制作唱腔风格") }
                Hint {
                    Layout.fillWidth: true; Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.topMargin: -8
                    text: board.t("把一首歌的唱法提炼为风格卡，保存到风格库后可跨歌曲复用。")
                }
                Box {
                    title: board.t("1. 选择唱法参考")
                    Layout.leftMargin: 16; Layout.rightMargin: 16
                    Item {
                        Layout.fillWidth: true
                        implicitHeight: basketColumn.implicitHeight + 20
                        DropArea {
                            id: basketDrop
                            anchors.fill: parent
                            enabled: !board.dataView.busy
                            onDropped: event => {
                                if (!event.hasUrls) return
                                board.clearPendingRefs()
                                board.addPendingFiles(event.urls)
                                if (board.pendingPairs.length > 0) {
                                    const batch = board.referenceBatch()
                                    board.clearPendingRefs()
                                    board.controller.addBoardReferences(batch)
                                }
                            }
                        }
                        ColumnLayout {
                            id: basketColumn
                            property bool addingReference: false
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 10; spacing: 6
                            Flow {
                                Layout.fillWidth: true
                                Layout.preferredHeight: childrenRect.height
                                visible: board.dataView.sources.length === 0 || basketColumn.addingReference
                                spacing: 5
                                Action {
                                    objectName: "styleBatchImportButton"
                                    primary: true; leadingGlyph: "plus"
                                    text: board.t("导入干声 / 工程")
                                    enabled: !board.dataView.busy
                                    onClicked: {
                                        basketColumn.addingReference = false
                                        referenceImportDialog.open()
                                    }
                                }
                                Action {
                                    quiet: true; leadingGlyph: "plus"
                                    text: board.t("从当前选中乐句蒸馏")
                                    enabled: board.dataView.hasProject && !board.dataView.busy
                                    onClicked: {
                                        basketColumn.addingReference = false
                                        board.controller.distillSelection()
                                    }
                                }
                                Action {
                                    quiet: true; leadingGlyph: "plus"; trailingGlyph: "chevron_down"
                                    text: board.t("从内置风格起步")
                                    enabled: !board.dataView.busy
                                    onClicked: templates.open()
                                    UiMenu {
                                        id: templates
                                        theme: board.theme; y: parent.height + 3
                                        Repeater {
                                            model: board.controller.boardTemplates
                                            delegate: UiMenuItem {
                                                required property var modelData
                                                text: board.t(modelData.label)
                                                onTriggered: {
                                                    basketColumn.addingReference = false
                                                    board.controller.addBoardTemplate(modelData.id)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                            Hint {
                                Layout.fillWidth: true
                                visible: board.dataView.sources.length === 0
                                text: basketDrop.containsDrag
                                    ? board.t("松开即可自动分析导入的干声或参考工程。")
                                    : board.t("也可以将原唱干声或已调音工程拖到这里。")
                            }
                            Repeater {
                                model: (board.dataView.sources || []).length
                                delegate: ColumnLayout {
                                    id: sourceRow
                                    required property int index
                                    readonly property var entry: (board.dataView.sources || [])[index] || ({})
                                    Layout.fillWidth: true; spacing: 2
                                    RowLayout {
                                        Layout.fillWidth: true; spacing: 6
                                        UiIcon { Layout.preferredWidth: 16; Layout.preferredHeight: 16; glyph: "music_note"; tint: board.theme.muted }
                                        Label {
                                            Layout.fillWidth: true
                                            text: sourceRow.entry.title || ""
                                            color: board.theme.text; font.pixelSize: 13; elide: Text.ElideRight
                                            textFormat: Text.PlainText
                                        }
                                        UiSlider {
                                            objectName: "styleSourceWeight_" + sourceRow.index
                                            visible: board.dataView.sources.length >= 2
                                            theme: board.theme; Layout.preferredWidth: 150; compact: true
                                            fieldLabel: board.t("权重")
                                            from: 0; to: 1; stepSize: .01
                                            value: typeof sourceRow.entry.weight === "number" ? sourceRow.entry.weight : 1
                                            resetValue: 1
                                            valueText: Math.round(value * 100) + "%"
                                            onMoved: if (sourceRow.entry.id) board.controller.weightBoardSource(sourceRow.entry.id, value)
                                        }
                                        Action {
                                            objectName: "styleRefinePreparedSpan"
                                            quiet: true
                                            visible: !!(sourceRow.entry.reference || {}).audio
                                            enabled: !board.dataView.busy
                                            text: board.t("选段与试听")
                                            onClicked: {
                                                const source = sourceRow.entry.reference
                                                clipRange.audio = source.audio
                                                clipRange.anchorKey = ""
                                                clipRange.sourceId = sourceRow.entry.id
                                                clipRange.autoSpan = source.autoSpan
                                                rangeStart.text = source.span[0].toFixed(2)
                                                rangeEnd.text = source.span[1].toFixed(2)
                                                clipRange.open()
                                            }
                                        }
                                        Action {
                                            quiet: true; glyph: "close"; text: board.t("移除素材")
                                            onClicked: if (sourceRow.entry.id) board.controller.removeBoardSource(sourceRow.entry.id)
                                        }
                                    }
                                    Label {
                                        visible: !!(sourceRow.entry.summary)
                                        Layout.fillWidth: true; Layout.leftMargin: 22
                                        font.pixelSize: 11; elide: Text.ElideRight; textFormat: Text.PlainText
                                        color: sourceRow.entry.hasSignal === false ? (board.theme.warning || "#e7b671") : board.theme.muted
                                        text: sourceRow.entry.summary || ""
                                    }
                                    Label {
                                        visible: !!sourceRow.entry.warning
                                        Layout.fillWidth: true; Layout.leftMargin: 22
                                        font.pixelSize: 11; wrapMode: Text.WordWrap; textFormat: Text.PlainText
                                        color: board.theme.warning || "#e7b671"
                                        text: board.t("独立音频未核验为人声，请试听原素材。")
                                    }
                                }
                            }
                            Action {
                                objectName: "styleBlendAnotherReference"
                                visible: board.dataView.sources.length > 0
                                enabled: !board.dataView.busy
                                quiet: true; leadingGlyph: "plus"
                                disclosure: basketColumn.addingReference ? 1 : 0
                                text: board.t("叠加另一份参考混调（进阶）")
                                onClicked: basketColumn.addingReference = !basketColumn.addingReference
                            }
                        }
                    }
                }
                Box {
                    title: board.t("2. 微调唱法手感")
                    Layout.leftMargin: 16; Layout.rightMargin: 16
                    UiCard {
                        objectName: "styleCompositePreviewCard"
                        Layout.fillWidth: true
                        Layout.leftMargin: 10; Layout.rightMargin: 10; Layout.topMargin: 6
                        implicitHeight: compositeBody.implicitHeight + 16
                        theme: board.theme; elevated: true
                        ColumnLayout {
                            id: compositeBody
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 8; spacing: 5
                            Label {
                                text: board.t("唱法总览示意")
                                color: board.theme.text; font.pixelSize: 13; font.weight: Font.DemiBold
                            }
                            Hint {
                                Layout.fillWidth: true
                                text: board.dataView.hasSources
                                    ? board.t("虚线是参考唱法，实线是调整后的音高，下方显示力度。")
                                    : board.t("虚线是原始音高，实线是调整后的音高，下方显示力度。")
                            }
                            Canvas {
                                id: compositeCanvas
                                objectName: "styleCompositePreview"
                                Layout.fillWidth: true; Layout.preferredHeight: 138
                                readonly property var features: board.dataView.features || ({})
                                readonly property var baseFeatures: board.dataView.baseline || null
                                readonly property var learnedCurves: board.dataView.learnedCurves || ({})
                                readonly property bool hasReference: !!board.dataView.hasSources
                                onFeaturesChanged: requestPaint()
                                onBaseFeaturesChanged: requestPaint()
                                onLearnedCurvesChanged: requestPaint()
                                onHasReferenceChanged: requestPaint()
                                onWidthChanged: requestPaint()
                                onHeightChanged: requestPaint()
                                Connections {
                                    target: board.theme
                                    function onDarkChanged() { compositeCanvas.requestPaint() }
                                }
                                function pulse(x, center, radius) {
                                    const u = Math.max(0, 1 - Math.abs(x - center) / radius)
                                    return u * u * (3 - 2 * u)
                                }
                                function sampleCurve(pts, phase) {
                                    if (!pts || pts.length < 2) return 0
                                    if (phase <= pts[0][0]) return pts[0][1]
                                    const last = pts[pts.length - 1]
                                    if (phase >= last[0]) return last[1]
                                    for (let i = 1; i < pts.length; i++) {
                                        if (phase <= pts[i][0]) {
                                            const x0 = pts[i - 1][0], y0 = pts[i - 1][1]
                                            const x1 = pts[i][0], y1 = pts[i][1]
                                            const t = x1 > x0 ? (phase - x0) / (x1 - x0) : 0
                                            return y0 + (y1 - y0) * t
                                        }
                                    }
                                    return 0
                                }
                                // Two connected notes: Note 1 (x: 0.08..0.40, pitch -0.26), Note 2 (x: 0.40..0.92, pitch +0.26)
                                function baseNotePitch(x) {
                                    return x < 0.40 ? -0.26 : 0.26
                                }
                                function parametricPitch(f, x) {
                                    const raw = baseNotePitch(x)
                                    if (!f) return raw
                                    const connW = Math.max(0.035, (f.connectionMs || 100) / 1400)
                                    const smooth = 1 / (1 + Math.exp(-(x - 0.40) / (connW * 0.34)))
                                    const glide = -0.26 + 0.52 * smooth
                                    const connBlend = Math.min(1, (f.connection || 0) / 25)
                                    const connOver = (f.connection || 0) / 25 * 0.14 * pulse(x, 0.43, connW * 1.1)
                                    let p = raw * (1 - connBlend * 0.8) + glide * (connBlend * 0.8) + connOver
                                    if (x >= 0.08 && x < 0.36) {
                                        const onsetW = Math.max(0.04, (f.onsetMs || 120) / 1100)
                                        p += ((f.onset || 0) / 240) * 0.34 * pulse(x, 0.10, onsetW)
                                    }
                                    const vibStart = 0.44 + Math.min(0.22, (f.vibratoMs || 300) / 2600)
                                    if (x > vibStart && x < 0.88) {
                                        const since = x - vibStart
                                        const env = Math.min(1, since * 14) * (x > 0.80 ? Math.max(0, (0.88 - x) / 0.08) : 1)
                                        p += ((f.vibrato || 0) / 60) * 0.22 * env * Math.sin(2 * Math.PI * (f.vibratoRate || 5.3) * since * 2.1)
                                    }
                                    if (x > 0.68 && x <= 0.94) {
                                        const relW = Math.max(0.045, (f.releaseMs || 200) / 1600)
                                        p += ((f.release || 0) / 240) * 0.34 * pulse(x, 0.90, relW)
                                    }
                                    return Math.max(-0.92, Math.min(0.92, p))
                                }
                                function learnedBaselinePitch(x) {
                                    const pts = learnedCurves && learnedCurves.pitch ? learnedCurves.pitch : []
                                    const base = hasReference && baseFeatures ? parametricPitch(baseFeatures, x) : baseNotePitch(x)
                                    if (!hasReference || pts.length < 5) return base
                                    // Map real learned per-note relative pitch contour (cents) onto Note 1 & Note 2
                                    let phase = 0
                                    if (x < 0.40) phase = Math.max(0, Math.min(1, (x - 0.08) / 0.32))
                                    else phase = Math.max(0, Math.min(1, (x - 0.40) / 0.52))
                                    const learnedCents = sampleCurve(pts, phase)
                                    const learnedOffset = (learnedCents / 240) * 0.38
                                    return Math.max(-0.92, Math.min(0.92, base + learnedOffset * 0.72))
                                }
                                function finalCompositePitch(x) {
                                    const baselineVal = learnedBaselinePitch(x)
                                    if (!hasReference || !baseFeatures) return parametricPitch(features, x)
                                    // Apply user's manual slider delta directly on top of the learned reference curve
                                    const delta = parametricPitch(features, x) - parametricPitch(baseFeatures, x)
                                    return Math.max(-0.92, Math.min(0.92, baselineVal + delta))
                                }
                                onPaint: {
                                    const ctx = getContext("2d")
                                    ctx.clearRect(0, 0, width, height)
                                    const plotH = height - 26
                                    const midY = plotH * 0.50
                                    const amp = plotH * 0.42
                                    const yOf = v => midY - v * amp
                                    const n1x = width * 0.08, n1w = width * 0.32
                                    const n2x = width * 0.40, n2w = width * 0.52

                                    // Subtle pitch grid lines
                                    ctx.strokeStyle = board.theme.dark ? "rgba(255,255,255,0.05)" : "rgba(15,23,42,0.06)"
                                    ctx.lineWidth = 1
                                    for (const gv of [-0.52, -0.26, 0, 0.26, 0.52]) {
                                        const gy = yOf(gv)
                                        ctx.beginPath(); ctx.moveTo(0, gy); ctx.lineTo(width, gy); ctx.stroke()
                                    }

                                    // Two target note blocks (piano roll bars)
                                    ctx.fillStyle = board.theme.dark ? "rgba(255,255,255,0.07)" : "rgba(15,23,42,0.06)"
                                    ctx.strokeStyle = board.theme.lineSubtle
                                    ctx.fillRect(n1x, yOf(-0.26) - 10, n1w, 20)
                                    ctx.strokeRect(n1x, yOf(-0.26) - 10, n1w, 20)
                                    ctx.fillRect(n2x, yOf(0.26) - 10, n2w, 20)
                                    ctx.strokeRect(n2x, yOf(0.26) - 10, n2w, 20)

                                    // Phase labels along top
                                    ctx.fillStyle = board.theme.muted
                                    ctx.font = "10px '" + board.theme.uiFont + "'"
                                    ctx.fillText(board.t("起音"), n1x + 4, 12)
                                    ctx.fillText(board.t("衔接"), n2x - 10, 12)
                                    ctx.fillText(board.t("颤音"), n2x + n2w * 0.36, 12)
                                    ctx.fillText(board.t("收腔"), n2x + n2w - 28, 12)

                                    // Shaded delta band between learned reference baseline and final curve
                                    const steps = 140
                                    ctx.fillStyle = board.theme.dark ? "rgba(167,139,250,0.18)" : "rgba(124,58,237,0.14)"
                                    ctx.beginPath()
                                    for (let i = 0; i <= steps; i++) {
                                        const x = 0.08 + 0.84 * (i / steps)
                                        const py = yOf(finalCompositePitch(x))
                                        if (i === 0) ctx.moveTo(x * width, py); else ctx.lineTo(x * width, py)
                                    }
                                    for (let i = steps; i >= 0; i--) {
                                        const x = 0.08 + 0.84 * (i / steps)
                                        const by = yOf(learnedBaselinePitch(x))
                                        ctx.lineTo(x * width, by)
                                    }
                                    ctx.closePath()
                                    ctx.fill()

                                    // Dashed learned reference baseline (or original straight note pitch)
                                    ctx.save()
                                    ctx.setLineDash([4, 3])
                                    ctx.strokeStyle = board.theme.muted
                                    ctx.lineWidth = 1.5
                                    ctx.beginPath()
                                    for (let i = 0; i <= steps; i++) {
                                        const x = 0.08 + 0.84 * (i / steps)
                                        const by = yOf(learnedBaselinePitch(x))
                                        if (i === 0) ctx.moveTo(x * width, by); else ctx.lineTo(x * width, by)
                                    }
                                    ctx.stroke()
                                    ctx.restore()

                                    // Solid final synthesized pitch curve
                                    ctx.strokeStyle = board.theme.accent
                                    ctx.lineWidth = 2.4
                                    ctx.beginPath()
                                    for (let i = 0; i <= steps; i++) {
                                        const x = 0.08 + 0.84 * (i / steps)
                                        const py = yOf(finalCompositePitch(x))
                                        if (i === 0) ctx.moveTo(x * width, py); else ctx.lineTo(x * width, py)
                                    }
                                    ctx.stroke()

                                    // Bottom loudness contour strip (uses real learned loudness envelope when available)
                                    const stripTop = plotH + 4
                                    const stripMid = stripTop + 11
                                    ctx.strokeStyle = board.theme.lineSubtle
                                    ctx.lineWidth = 1
                                    ctx.beginPath(); ctx.moveTo(n1x, stripMid); ctx.lineTo(n2x + n2w, stripMid); ctx.stroke()
                                    const lPts = learnedCurves && learnedCurves.loudness ? learnedCurves.loudness : []
                                    const loudDelta = ((features.loudness || 0) - (hasReference && baseFeatures ? (baseFeatures.loudness || 0) : 0)) / 12
                                    const baseLoudVal = x => {
                                        if (hasReference && lPts.length >= 3) {
                                            const ph = x < 0.40 ? Math.max(0, Math.min(1, (x - 0.08) / 0.32))
                                                : Math.max(0, Math.min(1, (x - 0.40) / 0.52))
                                            return Math.max(-1, Math.min(1, sampleCurve(lPts, ph) / 12))
                                        }
                                        return (hasReference && baseFeatures ? (baseFeatures.loudness || 0) / 12 : 0) * pulse(x, 0.86, 0.22)
                                    }
                                    if (hasReference) {
                                        ctx.save(); ctx.setLineDash([3, 3]); ctx.strokeStyle = board.theme.muted; ctx.lineWidth = 1.2
                                        ctx.beginPath()
                                        for (let i = 0; i <= 60; i++) {
                                            const x = 0.08 + 0.84 * (i / 60)
                                            const ly = stripMid - baseLoudVal(x) * 8.5
                                            if (i === 0) ctx.moveTo(x * width, ly); else ctx.lineTo(x * width, ly)
                                        }
                                        ctx.stroke(); ctx.restore()
                                    }
                                    ctx.strokeStyle = board.theme.accent
                                    ctx.lineWidth = 1.8
                                    ctx.beginPath()
                                    for (let i = 0; i <= 60; i++) {
                                        const x = 0.08 + 0.84 * (i / 60)
                                        const lv = Math.max(-1, Math.min(1, baseLoudVal(x) + loudDelta * pulse(x, 0.86, 0.22)))
                                        const ly = stripMid - lv * 8.5
                                        if (i === 0) ctx.moveTo(x * width, ly); else ctx.lineTo(x * width, ly)
                                    }
                                    ctx.stroke()
                                }
                            }
                        }
                    }
                    GridLayout {
                        Layout.fillWidth: true; Layout.margins: 10
                        columns: workbench.availableWidth >= 540 ? 2 : 1
                        columnSpacing: 18; rowSpacing: 8
                        ColumnLayout {
                            Layout.fillWidth: true; Layout.preferredWidth: 1
                            spacing: 3
                            Label {
                                text: board.t("音高习惯")
                                color: board.theme.text; font.pixelSize: 13; font.weight: Font.DemiBold
                            }
                            Repeater {
                                model: board.pitchFeatures
                                delegate: Strength {
                                    required property var modelData
                                    objectName: "styleFeature_" + modelData.key
                                    field: modelData.key
                                    fieldLabel: modelData.label
                                    from: modelData.low; to: modelData.high; stepSize: 1
                                    resetValue: 0; valueText: Math.round(value) + " ¢"
                                }
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; Layout.preferredWidth: 1
                            spacing: 3
                            Label {
                                text: board.t("气声与张力")
                                color: board.theme.text; font.pixelSize: 13; font.weight: Font.DemiBold
                            }
                            Repeater {
                                model: board.timbreFeatures
                                delegate: Strength {
                                    required property var modelData
                                    objectName: "styleFeature_" + modelData.key
                                    field: modelData.key
                                    fieldLabel: modelData.label
                                    from: modelData.low; to: modelData.high; stepSize: field === "loudness" ? .1 : .001
                                    resetValue: 0
                                    valueText: field === "loudness" ? value.toFixed(1) + " dB" : value.toFixed(3)
                                }
                            }
                        }
                    }
                    UiInspectorSection {
                        objectName: "styleAdvancedDetails"
                        theme: board.theme; Layout.fillWidth: true
                        title: board.t("曲线详情与精细数值（进阶）")
                        expanded: false
                        GridLayout {
                            Layout.fillWidth: true
                            columns: workbench.availableWidth >= 540 ? 2 : 1
                            columnSpacing: 10; rowSpacing: 8
                            Repeater {
                                model: board.pitchFeatures
                                delegate: ColumnLayout {
                                    required property var modelData
                                    required property int index
                                    Layout.fillWidth: true; Layout.preferredWidth: 1
                                    Hint { text: modelData.label }
                                    Envelope {
                                        Layout.fillWidth: true; Layout.preferredHeight: 74
                                        kind: index
                                        features: board.dataView.features
                                        baseFeatures: board.dataView.baseline
                                        hasReference: board.dataView.hasSources
                                    }
                                }
                            }
                            Repeater {
                                model: board.timbreFeatures.slice(1)
                                delegate: ColumnLayout {
                                    required property var modelData
                                    Layout.fillWidth: true; Layout.preferredWidth: 1
                                    Hint { text: modelData.label }
                                    TimbreCurve {
                                        Layout.fillWidth: true; Layout.preferredHeight: 28
                                        channel: modelData.key
                                        limit: -modelData.low
                                    }
                                }
                            }
                        }
                        Expert { field: "onsetMs"; title: board.t("滑音时长（毫秒）"); minimum: 25; maximum: 300; unit: "ms" }
                        Expert { field: "connectionMs"; title: board.t("衔接时长（毫秒）"); minimum: 25; maximum: 240; unit: "ms" }
                        Expert { field: "vibratoMs"; title: board.t("颤音开始时间（毫秒）"); minimum: 100; maximum: 800; unit: "ms" }
                        Expert { field: "vibratoRate"; title: board.t("每秒颤动次数"); minimum: 4; maximum: 8; unit: "Hz" }
                        Expert { field: "releaseMs"; title: board.t("收腔时长（毫秒）"); minimum: 25; maximum: 400; unit: "ms" }
                    }
                }

            }
        }
        UiDivider { theme: board.theme; vertical: true; Layout.fillHeight: true }
        ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            Layout.preferredWidth: 465; Layout.minimumWidth: 285
            Layout.margins: 16
            spacing: 10
            Heading { text: board.t("我的唱腔风格库") }
            RowLayout {
                Layout.fillWidth: true
                Field {
                    id: query
                    objectName: "styleSearch"
                    Layout.fillWidth: true
                    leadingGlyph: "search"
                    placeholderText: board.t("搜索风格名或标签…")
                }
                UiComboBox {
                    theme: board.theme; Layout.preferredWidth: 146
                    model: [board.t("全部标签"), ...board.tags].map(label => ({label: label, value: label}))
                    currentIndex: Math.max(0, board.tags.indexOf(board.chosenTag) + 1)
                    onActivated: index => board.chosenTag = index ? board.tags[index - 1] : ""
                }
            }
            Item {
                Layout.fillWidth: true; Layout.fillHeight: true
                UiEmptyState {
                    visible: !board.visibleStyles.length
                    width: Math.min(270, parent.width - 16); anchors.centerIn: parent
                    theme: board.theme
                    glyph: "nav_workshop"
                    title: board.allStyles.length ? board.t("没有符合的风格") : board.t("还没有唱腔风格")
                    detail: board.allStyles.length ? board.t("试试其他关键词或标签。")
                        : board.t("保存左侧做好的风格，或导入别人分享的 .vwastyle 文件。")
                }
                ListView {
                    objectName: "styleLibrary"
                    anchors.fill: parent; spacing: 8; clip: true
                    model: board.visibleStyles
                    ScrollBar.vertical: UiScrollBar { theme: board.theme }
                    delegate: UiCard {
                        id: styleCard
                        required property var modelData
                        theme: board.theme; width: ListView.view.width - 4
                        height: cardBody.implicitHeight + 20
                        ColumnLayout {
                            id: cardBody
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 10; spacing: 6
                            Label {
                                Layout.fillWidth: true
                                color: board.theme.text; font.pixelSize: 14; font.weight: Font.DemiBold
                                textFormat: Text.PlainText; elide: Text.ElideRight
                                text: styleCard.modelData.name
                            }
                            Envelope {
                                compact: true
                                Layout.fillWidth: true; Layout.preferredHeight: 28
                                features: styleCard.modelData.envelope || [0, 0, 0, 0]
                            }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 5
                                Label {
                                    Layout.fillWidth: true
                                    text: (styleCard.modelData.tags || []).join(" · ")
                                    textFormat: Text.PlainText; elide: Text.ElideRight
                                    color: board.theme.muted; font.pixelSize: 12
                                }
                                Action {
                                    text: board.t("在调音中选用")
                                    enabled: board.dataView.canApply && !board.dataView.busy
                                    quiet: true
                                    onClicked: board.controller.applyBoardStyle(styleCard.modelData.id, styleCard.modelData.version)
                                }
                                Action {
                                    text: board.t("编辑"); quiet: true; leadingGlyph: "edit"
                                    enabled: !board.dataView.busy
                                    onClicked: board.controller.editBoardStyle(styleCard.modelData.id, styleCard.modelData.version)
                                }
                                Action {
                                    text: board.t("更多风格操作"); quiet: true; glyph: "more"
                                    enabled: !board.dataView.busy
                                    onClicked: rowMenu.open()
                                    UiMenu {
                                        id: rowMenu
                                        theme: board.theme; y: parent.height + 3
                                        UiMenuItem {
                                            text: board.t("导出 .vwastyle 分享")
                                            onTriggered: {
                                                board.target = styleCard.modelData
                                                outbound.open()
                                            }
                                        }
                                        UiMenuItem {
                                            text: board.t("导出风格卡 JSON")
                                            onTriggered: { board.target = styleCard.modelData; jsonFile.open() }
                                        }
                                        UiMenuItem { text: board.t("复制一份"); onTriggered: board.controller.manageBoardStyle("copy", styleCard.modelData.id, styleCard.modelData.version) }
                                        UiMenuItem {
                                            text: board.t("删除")
                                            onTriggered: { board.target = styleCard.modelData; removeStyle.open() }
                                        }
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
        id: saveBar
        objectName: "styleSaveBar"
        anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
        height: saveContent.implicitHeight + 20
        color: board.theme.glassChrome
        Rectangle {
            visible: board.theme.glassEnabled
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            height: 1; color: board.theme.glassSpecular
        }
        UiDivider { theme: board.theme; anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top }
        ColumnLayout {
            id: saveContent
            anchors.fill: parent; anchors.margins: 10
            spacing: 6
            RowLayout {
                Layout.fillWidth: true
                Field {
                    id: titleEntry
                    objectName: "styleTitle"
                    Layout.fillWidth: true
                    placeholderText: board.t("风格名称")
                    maximumLength: 80; text: board.dataView.name
                    onTextEdited: board.controller.editBoardText("name", text)
                }
                Field {
                    Layout.fillWidth: true
                    placeholderText: board.t("标签（可选）")
                    maximumLength: 656; text: board.dataView.tags
                    onTextEdited: board.controller.editBoardText("tags", text)
                }
                Action {
                    objectName: "styleSaveOnly"
                    leadingGlyph: "save"
                    enabled: titleEntry.text.trim().length > 0 && !board.dataView.busy
                    text: board.t("保存到风格库")
                    onClicked: board.controller.saveBoardStyle(false)
                }
                Action {
                    objectName: "saveAndApplyStyle"
                    primary: true; leadingGlyph: "check"
                    enabled: titleEntry.text.trim().length > 0 && board.dataView.canApply && !board.dataView.busy
                    text: board.t("保存并在调音中选用")
                    onClicked: board.controller.saveBoardStyle(true)
                }
            }
            Hint {
                objectName: "styleApplicationScope"
                Layout.fillWidth: true
                text: board.dataView.hasProject
                    ? board.t("目标工程 {0} · {1} 条演唱轨 · {2}。选用后可在调音页应用，已有片段保留。")
                        .replace("{0}", board.dataView.targetTitle).replace("{1}", board.dataView.targetTracks)
                        .replace("{2}", board.dataView.targetRange || board.t("未选区间"))
                    : board.t("打开调音工程后即可选用，也可先保存到风格库。")
            }
            Hint { Layout.fillWidth: true; visible: !!board.dataView.notice; text: board.dataView.notice }
        }
    }

    UiDialog {
        id: referenceImportDialog
        objectName: "styleReferenceImportDialog"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(580, parent ? parent.width - 40 : 580)
        theme: board.theme
        modal: true
        title: board.t("批量添加参考工程与干声")
        contentItem: ColumnLayout {
            spacing: 10
            Hint {
                Layout.fillWidth: true
                text: board.t("支持单独导入人声干声（WAV / MP3 / FLAC / M4A）、单独导入已调音工程（SVP / USTX / VPR / VSQX / ACEP），或同时导入同名工程与干声进行精确配对。")
            }
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 48
                radius: board.theme.radiusLg
                color: refDrop.containsDrag ? board.theme.glassSelected
                    : (board.theme.glassEnabled ? board.theme.glassControl : board.theme.bgRaised)
                border.color: refDrop.containsDrag ? board.theme.accent : board.theme.glassBorder
                DropArea {
                    id: refDrop
                    anchors.fill: parent
                    onDropped: event => { if (event.hasUrls) board.addPendingFiles(event.urls) }
                }
                RowLayout {
                    anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10; spacing: 8
                    Action {
                        objectName: "stylePickAudios"
                        leadingGlyph: "folder"
                        text: board.t("批量选干声音频…")
                        onClicked: referenceAudio.open()
                    }
                    Action {
                        objectName: "stylePickScores"
                        leadingGlyph: "folder"
                        text: board.t("批量选工程…")
                        onClicked: referenceScore.open()
                    }
                    Item { Layout.fillWidth: true }
                    Action {
                        quiet: true; glyph: "trash"
                        visible: board.pendingScores.length > 0 || board.pendingAudios.length > 0
                        text: board.t("清空列表")
                        onClicked: board.clearPendingRefs()
                    }
                }
            }
            ScrollView {
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(220, Math.max(76, board.pendingPairs.length * 36 + 16))
                clip: true
                contentWidth: availableWidth
                ColumnLayout {
                    width: parent.width
                    spacing: 4
                    Hint {
                        Layout.fillWidth: true; Layout.margins: 8
                        visible: !board.pendingPairs.length
                        text: board.t("尚未选择参考素材。点击上方按钮选择干声音频或虚拟歌手工程，或直接拖入此处。")
                    }
                    Repeater {
                        model: board.pendingPairs.length
                        delegate: RowLayout {
                            required property int index
                            readonly property var pair: board.pendingPairs[index] || ({})
                            Layout.fillWidth: true; spacing: 6
                            Label {
                                Layout.fillWidth: true
                                text: pair.project ? board.fileNameOf(pair.project) : board.fileNameOf(pair.audio)
                                color: board.theme.text; font.pixelSize: 12; elide: Text.ElideRight; textFormat: Text.PlainText
                            }
                            Label {
                                Layout.preferredWidth: 126
                                readonly property var span: board.pendingAudioRanges[pair.audio]
                                text: pair.mode === "paired"
                                    ? (board.pendingPairAnchors[board.pairKey(pair)] ? board.t("手动对齐") : "+ " + board.fileNameOf(pair.audio))
                                    : (pair.mode === "audio" ? (span ? span[0] + "–" + span[1] + " s" : board.t("纯干声自动分析"))
                                                            : board.t("仅提取工程参数"))
                                color: (pair.mode === "paired" || pair.mode === "audio") ? board.theme.accent : board.theme.muted
                                font.pixelSize: 12; elide: Text.ElideRight; textFormat: Text.PlainText
                            }
                            Action {
                                objectName: "styleAudioRange_" + index
                                visible: pair.mode === "audio" || pair.mode === "paired"
                                quiet: true
                                text: board.t(pair.mode === "paired" ? "对齐位置" : "选段与试听")
                                onClicked: {
                                    clipRange.audio = pair.audio
                                    clipRange.sourceId = ""
                                    clipRange.anchorKey = pair.mode === "paired" ? board.pairKey(pair) : ""
                                    const span = clipRange.anchorKey ? board.pendingPairAnchors[clipRange.anchorKey]
                                                                    : board.pendingAudioRanges[pair.audio]
                                    rangeStart.text = span ? String(span[0]) : "0"
                                    rangeEnd.text = span ? String(span[1]) : ""
                                    clipRange.open()
                                }
                            }
                            Action {
                                quiet: true; leadingGlyph: "close"; text: ""
                                Accessible.name: board.t("移除")
                                onClicked: board.removePendingRow(pair)
                            }
                        }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                Hint {
                    Layout.fillWidth: true
                    text: board.pendingPairs.length
                        ? board.t("待提取：{0} 份参考").replace("{0}", board.pendingPairs.length)
                        : ""
                }
                Action {
                    text: board.t("取消")
                    onClicked: referenceImportDialog.close()
                }
                Action {
                    objectName: "styleConfirmBatchImport"
                    primary: true
                    enabled: board.pendingPairs.length > 0 && !board.dataView.busy
                    text: board.t("开始批量提取")
                    onClicked: {
                        const batch = board.referenceBatch()
                        board.clearPendingRefs()
                        referenceImportDialog.close()
                        board.controller.addBoardReferences(batch)
                    }
                }
            }
        }
    }

    UiDialog {
        id: clipRange
        objectName: "styleAudioRangeDialog"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(470, parent ? parent.width - 40 : 470)
        theme: board.theme
        modal: true
        title: anchorKey ? board.t("手动对齐") : board.t("选段与试听")
        property string audio: ""
        property string anchorKey: ""
        property string sourceId: ""
        property var autoSpan: []
        readonly property real startTime: Number(rangeStart.text)
        readonly property real endTime: Number(rangeEnd.text)
        readonly property bool validRange: rangeStart.acceptableInput && rangeEnd.acceptableInput
                                           && (!!anchorKey || (endTime - startTime >= .24 && endTime - startTime <= 120))
        contentItem: ColumnLayout {
            spacing: 8
            Hint { Layout.fillWidth: true; text: board.fileNameOf(clipRange.audio) }
            RowLayout {
                Layout.fillWidth: true
                Field {
                    id: rangeStart
                    objectName: "styleAudioRangeStart"
                    Layout.fillWidth: true
                    placeholderText: clipRange.anchorKey ? board.t("工程位置（秒）") : board.t("起始秒数")
                    validator: DoubleValidator { bottom: 0; decimals: 2; notation: DoubleValidator.StandardNotation; locale: "C" }
                }
                Field {
                    id: rangeEnd
                    objectName: "styleAudioRangeEnd"
                    Layout.fillWidth: true
                    placeholderText: clipRange.anchorKey ? board.t("音频位置（秒）") : board.t("结束秒数")
                    validator: DoubleValidator { bottom: 0; decimals: 2; notation: DoubleValidator.StandardNotation; locale: "C" }
                }
            }
            Hint {
                Layout.fillWidth: true
                text: board.dataView.notice || (clipRange.anchorKey
                      ? board.t("填写同一个音节在工程和参考音频里的位置。")
                      : board.t("片段长度需为 0.24 至 120 秒。试听将在系统播放器中打开。"))
            }
            RowLayout {
                Layout.fillWidth: true
                Action {
                    quiet: true; text: clipRange.anchorKey ? board.t("恢复自动对齐") : board.t("恢复自动选段")
                    enabled: !board.dataView.busy
                    onClicked: {
                        if (clipRange.sourceId)
                            board.controller.refinePreparedSource(clipRange.sourceId, clipRange.autoSpan[0], clipRange.autoSpan[1])
                        else if (clipRange.anchorKey) board.setPendingAnchor(clipRange.anchorKey, null)
                        else board.setPendingRange(clipRange.audio, null)
                        clipRange.close()
                    }
                }
                Item { Layout.fillWidth: true }
                Action {
                    objectName: "styleAuditionAudioSpan"
                    text: board.t("试听片段")
                    visible: !clipRange.anchorKey
                    enabled: clipRange.validRange && !board.dataView.busy
                    onClicked: board.controller.auditionReferenceSpan(clipRange.audio, clipRange.startTime, clipRange.endTime)
                }
                Action {
                    objectName: "styleConfirmAudioSpan"
                    primary: true; text: clipRange.anchorKey ? board.t("使用此对齐位置") : board.t("使用此区间")
                    enabled: clipRange.validRange && !board.dataView.busy
                    onClicked: {
                        const values = [clipRange.startTime, clipRange.endTime]
                        if (clipRange.sourceId)
                            board.controller.refinePreparedSource(clipRange.sourceId, values[0], values[1])
                        else if (clipRange.anchorKey) board.setPendingAnchor(clipRange.anchorKey, values)
                        else board.setPendingRange(clipRange.audio, values)
                        clipRange.close()
                    }
                }
            }
        }
    }

    VwaFileDialog {
        id: referenceScore
        title: board.t("批量选择参考虚拟歌手工程")
        fileMode: FileDialog.OpenFiles
        nameFilters: [board.t("虚拟歌手工程") + " (*.svp *.ustx *.vpr *.vprx *.vsqx *.acep)"]
        onChosenFiles: files => board.addPendingFiles(files)
    }
    VwaFileDialog {
        id: referenceAudio
        title: board.t("批量选择参考人声干声音频")
        fileMode: FileDialog.OpenFiles
        nameFilters: [board.t("音频文件") + " (*.wav *.mp3 *.flac *.m4a *.ogg *.aac)"]
        onChosenFiles: files => board.addPendingFiles(files)
    }
    VwaFileDialog {
        id: inbound
        title: board.t("导入唱腔风格")
        nameFilters: ["VWA (*.vwastyle)"]
        onChosen: f => board.controller.importBoardStyle(f)
    }
    VwaFileDialog {
        id: jsonFile
        title: board.t("导出风格卡 JSON")
        fileMode: FileDialog.SaveFile
        nameFilters: ["JSON (*.json)"]
        defaultSuffix: "json"
        captureContext: () => ({id: board.target.id, version: board.target.version})
        onChosen: f => board.controller.exportBoardJson(chosenContext.id, chosenContext.version, f)
    }
    VwaFileDialog {
        id: outbound
        title: board.t("导出唱腔风格")
        fileMode: FileDialog.SaveFile
        nameFilters: ["VWA (*.vwastyle)"]
        defaultSuffix: "vwastyle"
        captureContext: () => ({id: board.target.id, version: board.target.version})
        onChosen: f => board.controller.exportBoardStyle(chosenContext.id, chosenContext.version, f)
    }
    UiDialog {
        id: removeStyle
        parent: Overlay.overlay
        anchors.centerIn: parent
        theme: board.theme
        title: board.t("删除唱腔风格？")
        modal: true
        standardButtons: Dialog.Cancel | Dialog.Yes
        contentItem: Hint { text: board.t("将从风格库移除") + " · " + (board.target.name || "") }
        onAccepted: board.controller.manageBoardStyle("delete", board.target.id, board.target.version)
    }
}
