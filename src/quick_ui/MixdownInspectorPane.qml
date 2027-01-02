import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property Item page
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

    spacing: 0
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
                    width: 8; height: 8; radius: width / 2
                    color: page.tone(page.selectedId)
                }
                DawControls.Small {
                    Layout.preferredWidth: Math.min(185, implicitWidth)
                    color: page.theme.text
                    font.weight: Font.Medium
                    text: page.t("当前选中轨") + " · " + page.title(page.selected)
                }
                DawControls.Tool {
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
                DawControls.Tool {
                    id: resetTrackButton
                    glyph: "refresh"
                    text: page.t("重置本轨")
                    helpText: page.t("恢复这一轨的音量、声像和效果设置。")
                    onClicked: page.resetTrackLoader.ensure().open()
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
            Flickable {
                id: eqScroll
                Layout.fillWidth: true; Layout.fillHeight: true
                clip: true
                contentWidth: width
                contentHeight: eqTabCol.height
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: UiScrollBar { theme: page.theme; policy: ScrollBar.AsNeeded }
                ColumnLayout {
                    id: eqTabCol
                    width: eqScroll.width
                    height: Math.max(eqScroll.height, implicitHeight)
                    spacing: 4
                    RowLayout {
                        visible: page.selectedId !== "instrumental"
                        DawControls.Small { text: page.t("人声起点") }
                        Repeater {
                            model: [
                                {label: page.t("清澈"), tip: page.t("减少闷感，提亮人声细节")},
                                {label: page.t("贴耳"), tip: page.t("突出人声存在感，更靠前")},
                                {label: page.t("温暖"), tip: page.t("柔和顺滑，减少尖锐刺耳")}
                            ]
                            delegate: DawControls.Tool {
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
                        width: dynamics.availableWidth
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
                            DawControls.Small {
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
                    readonly property bool usesPerTrackRoom: (page.view.perTrackRoomIds || []).indexOf(page.selectedId) >= 0 || Number(page.fx.wet || 0) > 0
                    ColumnLayout {
                        width: ambience.availableWidth
                        spacing: 10
                        UiGroupedSection {
                            objectName: "mixdownBusReverbSection"
                            theme: page.theme; Layout.fillWidth: true
                            title: page.t("人声总线混响（预设共享）")
                            UiSettingRow {
                                Layout.fillWidth: true; Layout.minimumWidth: 0
                                theme: page.theme
                                title: page.t("启用总线混响")
                                helpText: page.t("内置混音预设默认使用人声总线共享混响，可在此统一调节或按轨调整发送量。")
                                action: UiCheckBox {
                                    objectName: "mixdownBusReverbEnabled"
                                    theme: page.theme
                                    checked: !!page.view.reverbEnabled
                                    onToggled: page.controller.setOption("reverbEnabled", checked)
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true; Layout.leftMargin: 10; Layout.rightMargin: 10; Layout.topMargin: 2; Layout.bottomMargin: 4
                                UiSegmentedControl {
                                    objectName: "mixdownBusReverbRoom"
                                    theme: page.theme
                                    enabled: !!page.view.reverbEnabled
                                    labels: [page.t("短空间"), page.t("自然空间"), page.t("宽阔空间")]
                                    currentIndex: Math.max(0, ["small", "natural", "wide"].indexOf(page.view.reverbRoom || "natural"))
                                    onActivated: index => page.controller.setOption("reverbRoom", ["small", "natural", "wide"][index])
                                }
                                Item { Layout.fillWidth: true }
                                DawControls.Small { text: page.t("预设共享人声空间") }
                            }
                            UiSlider {
                                objectName: "mixdownBusReverbMix"
                                theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.leftMargin: 8; Layout.rightMargin: 8
                                fieldLabel: page.t("总线湿声返回")
                                helpText: page.t("控制人声总线共享混响的湿声返回比例。")
                                from: 0.0; to: 1.0; stepSize: 0.01; resetValue: 0.14
                                value: typeof page.view.reverbMix === "number" ? page.view.reverbMix : 0.10
                                valueText: Math.round(value * 100) + "%"
                                enabled: !!page.view.reverbEnabled
                                onMoved: page.controller.setOption("reverbMix", value)
                            }
                            UiSlider {
                                objectName: "mixdownTrackReverbSend"
                                visible: page.selectedId !== "instrumental" && !ambience.usesPerTrackRoom
                                theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.leftMargin: 8; Layout.rightMargin: 8
                                fieldLabel: page.t("本轨总线发送")
                                helpText: page.t("控制当前人声轨送往共享总线混响的量。")
                                from: 0.0; to: 1.0; stepSize: 0.01; resetValue: 1.0
                                value: typeof page.selected.send === "number" ? page.selected.send : 1.0
                                valueText: Math.round(value * 100) + "%"
                                onMoved: page.controller.setTrack(page.selectedId, "send", value)
                            }
                            RowLayout {
                                objectName: "mixdownPerTrackRoomOverrideNotice"
                                visible: page.selectedId !== "instrumental" && ambience.usesPerTrackRoom
                                Layout.fillWidth: true; Layout.leftMargin: 10; Layout.rightMargin: 10; Layout.topMargin: 2; Layout.bottomMargin: 4
                                spacing: 8
                                DawControls.Small {
                                    Layout.fillWidth: true
                                    color: page.theme.warning
                                    wrapMode: Text.Wrap
                                    text: page.t("当前轨正在使用独立房间混响（覆盖总线发送）。")
                                }
                                DawControls.Tool {
                                    objectName: "mixdownResetTrackReverbToBus"
                                    leadingGlyph: "refresh"
                                    text: page.t("切回总线混响")
                                    helpText: page.t("清除当前轨独立房间覆写，恢复人声总线共享混响发送。")
                                    onClicked: page.controller.resetStudioTrackReverbToBus(page.selectedId)
                                }
                            }
                            UiDivider { theme: page.theme; Layout.fillWidth: true; Layout.topMargin: 4; Layout.bottomMargin: 4 }
                            UiSlider {
                                objectName: "mixdownMasterWidthSlider"
                                theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.leftMargin: 8; Layout.rightMargin: 8
                                fieldLabel: page.t("主总线立体声宽度")
                                helpText: page.t("调节整体混音的立体声展开度（0% 单声道检查，100% 原样，130% 宽阔副歌）。")
                                from: 0.0; to: 2.0; stepSize: 0.05; resetValue: 1.0
                                inputScale: 100
                                value: typeof page.view.width === "number" ? page.view.width : 1.0
                                valueText: Math.round(Number(page.view.width ?? 1.0) * 100) + "%"
                                onMoved: page.controller.setOption("width", value)
                            }
                            DawControls.Small {
                                Layout.fillWidth: true; Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 6
                                color: page.theme.muted
                                text: page.t("0% 单声道检查 · 100% 原样 · 130% 宽阔副歌")
                            }
                        }
                        UiGroupedSection {
                            theme: page.theme; Layout.fillWidth: true
                            title: page.t("单轨独立混响（覆盖总线）")
                            RowLayout {
                                Layout.fillWidth: true; Layout.margins: 10
                                UiSegmentedControl {
                                    theme: page.theme
                                    labels: [page.t("房间"), page.t("大厅"), page.t("板式")]
                                    currentIndex: Math.max(0, ["small","wide","plate"].indexOf(page.fx.room))
                                    onActivated: index => page.controller.setStudioTrack(page.selectedId,"room",["small","wide","plate"][index])
                                }
                                Item { Layout.fillWidth: true }
                                DawControls.Small { text: page.t("提高干湿比可为当前轨单独设定房间混响") }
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
                            DawControls.Small {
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
                        DawControls.Button {
                            leadingGlyph: "align_tracks"
                            text: page.t("自动对齐")
                            enabled: page.selectedId !== "instrumental" && !!page.selected.path
                            onClicked: page.controller.alignStudioTrack(page.selectedId)
                        }
                        DawControls.Small {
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
