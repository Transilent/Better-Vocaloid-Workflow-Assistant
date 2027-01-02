import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

Item {
    required property Item page
    component Section: UiInspectorSection { theme: page.theme; Layout.fillWidth: true }
    component Field: UiTextField { theme: page.theme; Layout.fillWidth: true }
    component ReviewCard: UiCard {
        id: reviewCard
        required property var modelData
        readonly property string reviewId: modelData.id
        readonly property bool auditioning: page.controller.reviewAudioPlayingId === reviewId
        objectName: "tuningReviewCard"
        theme: page.theme; Layout.fillWidth: true
        implicitHeight: cardContent.implicitHeight + 16
        highlighted: page.controller.reviewActiveId === reviewId
        ColumnLayout {
            id: cardContent
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.margins: 8; spacing: 4
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                DawControls.Small {
                    Layout.fillWidth: true
                    font.family: page.theme.monoFont
                    font.features: ({"tnum": 1})
                    color: page.theme.text
                    text: [reviewCard.modelData.timeText, reviewCard.modelData.trackName].filter(Boolean).join(" · ")
                }
                UiBadge { theme: page.theme; text: reviewCard.modelData.label }
            }
            DawControls.Small {
                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                text: [reviewCard.modelData.reason, ...reviewCard.modelData.tags].filter(Boolean).join(" · ")
            }
            Flow {
                Layout.fillWidth: true; spacing: 3
                DawControls.Tool {
                    text: page.t("定位"); enabled: reviewCard.modelData.canLocate && !page.view.busy
                    onClicked: page.controller.focusReviewItem(reviewCard.reviewId)
                }
                DawControls.Tool {
                    objectName: "tuningReviewAudio"
                    text: page.t(reviewCard.auditioning ? "停止" : "试听原唱")
                    enabled: page.controller.reviewAudioMode === "mix" ? page.controller.reviewMixAvailable : reviewCard.modelData.hasDry
                    onClicked: page.controller.toggleReviewAudio(reviewCard.reviewId)
                }
                DawControls.Tool {
                    objectName: "tuningReviewFix"
                    visible: reviewCard.modelData.canFix; enabled: !page.view.busy
                    quiet: false; primary: true; text: reviewCard.modelData.fixLabel || page.t("一键修正")
                    onClicked: page.controller.applyReviewFix(reviewCard.reviewId)
                }
                DawControls.Tool {
                    text: page.t("忽略"); enabled: !page.view.busy
                    onClicked: page.controller.dismissReviewItem(reviewCard.reviewId)
                }
            }
            DawControls.Small {
                objectName: "tuningReviewCardError"
                visible: !!(reviewCard.modelData.lastError || (reviewCard.modelData.fixBlockReason && reviewCard.modelData.fixBlockReason !== reviewCard.modelData.reason))
                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                color: page.theme.error
                text: reviewCard.modelData.lastError || reviewCard.modelData.fixBlockReason || ""
            }
            RowLayout {
                visible: reviewCard.modelData.editLyric
                Layout.fillWidth: true
                Field {
                    id: reviewLyric
                    objectName: "tuningReviewLyric"
                    text: reviewCard.modelData.lyric
                    placeholderText: page.t("修改歌词"); Accessible.name: placeholderText
                    enabled: !page.view.busy
                    onAccepted: page.controller.applyReviewLyric(reviewCard.reviewId, text)
                }
                DawControls.Tool {
                    text: page.t("保存歌词"); enabled: reviewLyric.enabled
                    onClicked: page.controller.applyReviewLyric(reviewCard.reviewId, reviewLyric.text)
                }
            }
        }
    }

    function scrollReviewCard() {
        if (!page.reviewOpen || !page.controller) return
        const active = page.controller.reviewActiveId
        const primaryIndex = primaryItems.model.findIndex(row => row.id === active)
        const secondaryIndex = secondaryItems.model.findIndex(row => row.id === active)
        const card = primaryIndex >= 0 ? primaryItems.itemAt(primaryIndex)
            : secondaryIndex >= 0 ? secondaryItems.itemAt(secondaryIndex) : null
        if (!card || !card.visible) return
        const top = card.mapToItem(reviewList, 0, 0).y
        if (top < reviewFlick.contentY || top + card.height > reviewFlick.contentY + reviewFlick.height)
            reviewFlick.contentY = Math.max(0, Math.min(top, reviewFlick.contentHeight - reviewFlick.height))
    }
    component StudioAmount: UiSlider {
        required property string channel
        property bool supported: true
        Layout.fillWidth: true
        theme: page.theme; compact: true
        from: 0; to: 1; stepSize: .01
        resetValue: channel === "strength" ? .6 : page.referenceDefaults[channel]
        value: page.studioAmounts[channel]
        valueText: supported || !page.hasProject ? Math.round(value * 100) + "%" : page.t("当前格式不支持")
    }
    component TechniqueChoice: UiComboBox {
        property string regionId: ""
        theme: page.theme
        Layout.fillWidth: true
        enabled: page.hasProject && !page.view.busy
        fieldLabel: page.t("唱腔")
        textRole: "label"; valueRole: "id"
        model: page.controller.techniques
        currentIndex: model.findIndex(row => row.id === (page.brush.technique || "none"))
        onActivated: index => {
            if (!regionId) page.controller.clearStudioReferenceEffect()
            page.controller.setBrushValue(regionId, "technique", valueAt(index))
        }
    }
    component TechniqueDetails: ColumnLayout {
        id: fields
        property bool regionEditor: false
        property string regionId: ""
        Layout.fillWidth: true
        spacing: 0
        visible: (page.brush.technique || "none") !== "none"
        UiSlider {
            objectName: fields.regionEditor ? "tuningRegionTechniqueStrength" : "tuningTechniqueStrength"
            Layout.fillWidth: true
            theme: page.theme; compact: true
            enabled: !page.view.busy
            fieldLabel: page.t("唱腔强度")
            from: 0; to: 1; stepSize: .01; resetValue: .6
            value: page.brush.technique_strength ?? .6
            valueText: Math.round(value * 100) + "%"
            onMoved: page.controller.setBrushValue(fields.regionId, "technique_strength", value)
        }
        UiCheckBox {
            objectName: fields.regionEditor ? "tuningRegionTechniquePitch" : "tuningTechniquePitch"
            theme: page.theme
            enabled: !page.view.busy
            text: page.t("唱腔音高")
            checked: !!page.brush.technique_pitch
            onToggled: page.controller.setBrushValue(fields.regionId, "technique_pitch", checked)
        }
    }
    function resetReview() { secondaryReview.expanded = false }
    function focusReview(active) {
        if (secondaryItems.model.some(row => row.id === active)) secondaryReview.expanded = true
        Qt.callLater(scrollReviewCard)
    }

    Loader {
        anchors.fill: parent
        active: page.hasProject
        visible: !page.lyrics.opened && !page.reviewOpen && !page.workspaceTab && page.detailsOpen
        sourceComponent: ScrollView {
            id: inspector
            visible: !page.lyrics.opened && !page.reviewOpen && !page.workspaceTab && page.detailsOpen
            objectName: "tuningInspectorPanel"
            contentWidth: availableWidth
            clip: true
            background: Rectangle { color: page.theme.glassChrome }
            ColumnLayout {
                width: inspector.availableWidth
                spacing: 4
                NegotiationReceiptCard {
                    id: receiptCard
                    Layout.fillWidth: true
                    theme: page.theme
                    receipt: page.view.negotiationReceipt || ({})
                    function reveal() {
                        if (!page.controller.takeNegotiationRequest()) return
                        page.lyrics.close()
                        page.detailsOpen = true
                        expanded = true
                        inspector.contentItem.contentY = 0
                    }
                    Component.onCompleted: reveal()
                    Connections {
                        target: page.controller
                        function onShowNegotiation() { receiptCard.reveal() }
                    }
                }
                Section {
                    id: multiNoteSection
                    objectName: "tuningMultiNoteInspector"
                    readonly property var summary: page.roll.selectedNotes.length > 1 ? page.controller.selectedNoteSummary() : ({count: 0})
                    visible: page.roll.selectedNotes.length > 1
                    title: page.t("已选 {0} 个音符").replace("{0}", page.roll.selectedNotes.length)
                    DawControls.Button {
                        Layout.fillWidth: true
                        quiet: true; leadingGlyph: "arrow_left"
                        text: page.t("返回整体调音")
                        onClicked: page.roll.clearSelection(true)
                    }
                    DawControls.Small {
                        Layout.fillWidth: true
                        font.features: ({"tnum": 1})
                        visible: Number(multiNoteSection.summary.count || 0) > 0
                        text: {
                            const s = multiNoteSection.summary
                            if (!s || !s.count) return ""
                            const lo = page.timeline?.pitchName(Number(s.minPitch || 60))
                            const hi = page.timeline?.pitchName(Number(s.maxPitch || 60))
                            return page.t("音域") + " " + (lo === hi ? lo : lo + "–" + hi)
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 4
                        Repeater {
                            model: [
                                {step: -12, label: "-8度"}, {step: -1, label: "-1"},
                                {step: 1, label: "+1"}, {step: 12, label: "+8度"}
                            ]
                            delegate: DawControls.Tool {
                                required property var modelData
                                Layout.fillWidth: true
                                enabled: !page.view.busy && page.roll.scoreEditable
                                text: page.t(modelData.label)
                                onClicked: page.controller.transposeSelectedNotes(modelData.step)
                            }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 4
                        DawControls.Button {
                            objectName: "tuningMergeSelectedNotes"
                            Layout.fillWidth: true
                            quiet: true
                            action: page.mergeAction
                            helpText: page.t("合并同片段内连续选中的相邻音符 (M)")
                        }
                        DawControls.Tool {
                            glyph: "refresh"
                            enabled: !page.view.busy && !!multiNoteSection.summary.hasCurve
                            text: page.t("恢复所选音符原始曲线")
                            onClicked: page.controller.restoreSelectedNotesCurve()
                        }
                        DawControls.Tool {
                            objectName: "tuningDeleteSelectedNotes"
                            glyph: "trash"
                            action: page.deleteAction
                        }
                    }
                }
                Section {
                    objectName: "tuningNoteInspector"
                    visible: !!page.note.id && page.roll.selectedNotes.length <= 1
                    title: page.t("音符属性")
                    DawControls.Button {
                        objectName: "tuningNoteBackToStyle"
                        Layout.fillWidth: true
                        quiet: true; leadingGlyph: "arrow_left"
                        text: page.t("返回整体调音")
                        onClicked: page.roll.clearSelection(true)
                    }
                    DawControls.Small {
                        Layout.fillWidth: true
                        font.features: ({"tnum": 1})
                        text: (page.timeline?.pitchName(Number(page.note.pitch || 60)) || "") + " (" + page.note.pitch + ") · "
                            + Number(page.note.start).toFixed(2) + "–" + Number(page.note.end).toFixed(2) + " s"
                    }
                    Field {
                        objectName: "tuningInspectorLyric"
                        enabled: !page.view.busy && !page.note.lyricReason
                        placeholderText: page.t("歌词")
                        text: page.note.lyric || ""
                        onEditingFinished: if (text !== page.note.lyric) page.controller.editNoteLyric(page.note.id, text)
                    }
                    Field {
                        objectName: "tuningInspectorPronunciation"
                        visible: !!page.note.pronunciationEditable
                        enabled: !page.view.busy
                        placeholderText: page.t("发音（留空使用默认发音）")
                        text: page.note.pronunciation || ""
                        onEditingFinished: {
                            if (text !== page.note.pronunciation)
                                page.controller.editNotePronunciation(page.note.id, text)
                        }
                    }
                    DawControls.Small {
                        Layout.fillWidth: true; visible: !page.note.pronunciationEditable
                        text: page.t("发音只读") + (page.note.pronunciation ? " · " + page.note.pronunciation : "")
                    }
                    DawControls.Button {
                        visible: !!page.view.sharedConflict
                        text: page.t("独立此音符组后重试")
                        onClicked: page.controller.detachSharedGroup(page.note.id)
                    }
                    Repeater {
                        model: [["core", page.t("音符属性")], ["vibrato", page.t("颤音")],
                                ["transition", page.t("音符过渡")], ["expression", page.t("表现力")]]
                        delegate: ColumnLayout {
                            id: sectionFields
                            required property var modelData
                            Layout.fillWidth: true
                            DawControls.Tool {
                                id: expandFields
                                checkable: true
                                text: (checked ? "▾ " : "▸ ") + sectionFields.modelData[1]
                            }
                            Repeater {
                                model: expandFields.checked ? (page.inspectorSelection.fields || [])
                                    .filter(f => f.group === sectionFields.modelData[0]) : []
                                delegate: ColumnLayout {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    RowLayout {
                                        DawControls.Small { Layout.fillWidth: true; text: modelData.label }
                                        UiBadge {
                                            theme: page.theme
                                            text: modelData.status === "direct" ? page.t("直接支持")
                                                : modelData.status === "approximated" ? page.t("近似映射")
                                                : page.t("当前格式不支持")
                                        }
                                    }
                                    Field {
                                        readonly property string original: modelData.value == null ? ""
                                            : modelData.kind === "phones" ? JSON.stringify(modelData.value) : String(modelData.value)
                                        visible: modelData.status !== "unsupported"
                                        enabled: !page.view.busy
                                        text: original
                                        placeholderText: modelData.key === "lyric_kind" ? "- / + / br" : modelData.label
                                        onEditingFinished: {
                                            if (text !== original && !page.controller.editNoteField(page.note.id, modelData.key, text))
                                                text = original
                                        }
                                    }
                                }
                            }
                        }
                    }
                    Repeater {
                        model: (page.note.details || []).length
                        delegate: UiSlider {
                            required property int index
                            readonly property var entry: (page.note.details || [])[index] || ({})
                            Layout.fillWidth: true
                            theme: page.theme; compact: true
                            fieldLabel: page.t(entry.label || "")
                            from: entry.minimum ?? 0; to: entry.maximum ?? 1
                            value: entry.value ?? 0
                            resetValue: entry.default !== undefined ? entry.default : (entry.value ?? 0)
                            stepSize: entry.decimals ? .1 : 1
                            valueText: value.toFixed(entry.decimals || 0) + (entry.unit || "")
                            onMoved: if (entry.key) page.controller.editNoteDetail(page.note.id, entry.key, value)
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 4
                        DawControls.Button {
                            Layout.fillWidth: true
                            leadingGlyph: "refresh"
                            enabled: !page.view.busy && !page.note.drawReason && Number(page.editStatus.pitchStrokeCount) > 0
                            text: page.t("恢复曲线")
                            helpText: page.t("恢复此音符原始音高曲线")
                            onClicked: page.controller.restoreNoteCurve(page.note.id)
                        }
                        DawControls.Tool {
                            objectName: "tuningSplitSingleNote"
                            action: page.splitAction
                            helpText: page.t("从中点拆分此音符 (S)")
                        }
                        DawControls.Tool {
                            objectName: "tuningDeleteSingleNote"
                            glyph: "trash"
                            action: page.deleteAction
                        }
                    }
                }
                Section {
                    objectName: "tuningRegionInspector"
                    visible: !page.note.id && !!page.regionInfo.id
                    title: page.t("选中局部片段")
                    DawControls.Button {
                        Layout.fillWidth: true
                        quiet: true; leadingGlyph: "arrow_left"
                        text: page.t("返回整体调音")
                        onClicked: page.roll.clearSelection(true)
                    }
                    DawControls.Small {
                        Layout.fillWidth: true
                        font.features: ({"tnum": 1})
                        text: String(page.regionInfo.trackName || "") + " · "
                            + Number(page.regionInfo.start || 0).toFixed(2) + "–"
                            + Number(page.regionInfo.end || 0).toFixed(2) + " s"
                    }
                    DawControls.Small { text: page.t("风格") }
                    UiComboBox {
                        objectName: "tuningRegionStyleCombo"
                        theme: page.theme; Layout.fillWidth: true
                        enabled: !page.view.busy
                        fieldLabel: page.t("风格")
                        textRole: "label"; valueRole: "id"; model: page.styleChoices
                        currentIndex: model.findIndex(row => row.id === (page.regionInfo.styleId || "none"))
                        displayText: currentText || page.regionInfo.label || ""
                        onActivated: index => page.controller.applyStyleToRegion(page.regionInfo.id, valueAt(index))
                    }
                    DawControls.Small { text: page.t("唱腔") }
                    TechniqueChoice { objectName: "tuningRegionTechniqueCombo"; regionId: page.regionInfo.id || "" }
                    TechniqueDetails { regionEditor: true; regionId: page.regionInfo.id || "" }
                    UiSlider {
                        objectName: "tuningRegionStrengthSlider"
                        Layout.fillWidth: true
                        theme: page.theme
                        enabled: !page.view.busy
                        visible: page.regionInfo.styleId !== "none"
                        fieldLabel: page.t("风格强度")
                        from: 0; to: 1; stepSize: .01; resetValue: .6
                        value: typeof page.regionInfo.strength === "number" ? page.regionInfo.strength : .6
                        valueText: Math.round(value * 100) + "%"
                        onMoved: page.controller.setBrushValue(page.regionInfo.id, "strength", value)
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 6
                        DawControls.Button {
                            Layout.fillWidth: true
                            leadingGlyph: "sparkles"
                            enabled: !page.view.busy
                            text: page.t("套用当前笔刷")
                            helpText: page.t("用右侧整体设置的唱腔风格和强度覆写该片段。")
                            onClicked: page.controller.updateRegion(page.regionInfo.id)
                        }
                        DawControls.Tool {
                            glyph: "trash"
                            enabled: !page.view.busy
                            text: page.t("删除片段")
                            onClicked: page.controller.removeSelectedRegion()
                        }
                    }
                }
                ColumnLayout {
                    visible: !page.note.id && !page.regionInfo.id
                    Layout.fillWidth: true; Layout.margins: 10
                    spacing: 10
                    UiSegmentedControl {
                        objectName: "tuningStudioModeSegment"
                        theme: page.theme; Layout.fillWidth: true
                        enabled: !page.view.busy
                        labels: [page.t("照原唱模仿"), page.t("套用风格")]
                        currentIndex: page.referencePanel ? 0 : 1
                        onActivated: index => page.controller.setStudioPanelMode(index === 0 ? "reference" : "style")
                    }
                    UiCard {
                        objectName: "tuningReferenceCard"
                        visible: page.referencePanel
                        theme: page.theme; Layout.fillWidth: true
                        implicitHeight: referenceBody.implicitHeight + 20
                        borderColor: referenceDrop.containsDrag ? page.theme.accent : page.theme.glassBorderSubtle
                        ColumnLayout {
                            id: referenceBody
                            anchors.fill: parent; anchors.margins: 10
                            spacing: 6
                            RowLayout {
                                Layout.fillWidth: true
                                UiIcon {
                                    glyph: "music_note"; tint: page.theme.accent
                                    Layout.preferredWidth: 16; Layout.preferredHeight: 16
                                }
                                DawControls.Small {
                                    Layout.fillWidth: true
                                    color: page.theme.text; font.weight: Font.DemiBold
                                    text: page.t("参考原唱干声")
                                }
                            }
                            DawControls.Small {
                                objectName: "tuningReferenceFilename"
                                visible: page.hasReference
                                Layout.fillWidth: true
                                color: page.theme.text; font.pixelSize: 14
                                text: page.fileName(page.controller.studioReference)
                            }
                            DawControls.Small {
                                objectName: "tuningReferenceSource"
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap; elide: Text.ElideNone
                                text: page.hasReference
                                    ? (page.controller.studioReferenceFromPreparation ? page.t("来自准备任务") : page.t("本地载入"))
                                    : page.t("将原唱干声拖到这里（WAV、MP3 或 FLAC）。")
                            }
                            RowLayout {
                                visible: page.hasReference
                                Layout.fillWidth: true
                                DawControls.Button {
                                    objectName: "tuningReplaceReference"
                                    Layout.fillWidth: true
                                    quiet: true
                                    enabled: !page.view.busy && !page.referenceReason
                                    text: page.t("更换")
                                    onClicked: page.referencePicker.open()
                                }
                                DawControls.Button {
                                    objectName: "tuningClearReference"
                                    Layout.fillWidth: true
                                    quiet: true
                                    enabled: !page.view.busy
                                    text: page.t("移除")
                                    onClicked: page.controller.setStudioReference("")
                                }
                            }
                            DawControls.Button {
                                objectName: "tuningChooseReference"
                                visible: !page.hasReference
                                Layout.fillWidth: true
                                primary: true; leadingGlyph: "folder"
                                enabled: page.hasProject && !page.view.busy && !page.referenceReason
                                text: page.t("选择原唱干声…")
                                onClicked: page.referencePicker.open()
                            }
                            DawControls.Button {
                                objectName: "tuningUsePreparedVocal"
                                visible: !page.hasReference && (page.controller.studioHasPreparedLead || !!page.vocal)
                                Layout.fillWidth: true
                                quiet: true
                                enabled: page.hasProject && !page.view.busy && !page.referenceReason
                                text: page.t("使用本曲主唱干声")
                                onClicked: {
                                    if (page.controller.studioHasPreparedLead)
                                        page.controller.useStudioPreparedLead()
                                    else if (page.vocal)
                                        page.controller.setStudioReference(page.vocal.url)
                                }
                            }
                        }
                        DropArea {
                            id: referenceDrop
                            objectName: "tuningReferenceDrop"
                            anchors.fill: parent
                            enabled: !VwaTheme.hasActiveModal && page.hasProject && !page.view.busy && !page.referenceReason
                            onEntered: drag => drag.accepted = drag.hasUrls && page.controller.canDropStudioReference(drag.urls)
                            onDropped: drop => {
                                if (drop.hasUrls && page.controller.canDropStudioReference(drop.urls)) {
                                    const file = drop.urls[0]
                                    drop.acceptProposedAction()
                                    Qt.callLater(() => page.controller.setStudioReference(file))
                                }
                            }
                        }
                    }
                    DawControls.Button {
                        objectName: "tuningPreparedStyle"
                        visible: page.referencePanel && (page.preparedStyle.available === true || (page.hasProject && page.hasReference))
                        Layout.fillWidth: true
                        quiet: true; leadingGlyph: "sparkles"
                        enabled: !page.view.busy && !page.studio.preparedStyleAction.busy
                        text: page.t("把这首原唱收藏为风格…")
                        onClicked: {
                            if (page.preparedStyle.available)
                                page.preparedStyleDialogLoader.ensure().showProfile(page.preparedStyle)
                            else if (page.controller.styleBoard.addStudioReference())
                                page.openLibrary()
                        }
                    }
                    DawControls.Small {
                        objectName: "tuningReferenceUnavailable"
                        visible: page.referencePanel && page.hasProject && !!page.referenceReason
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap; elide: Text.ElideNone
                        text: page.t("当前格式不支持参考模仿") + " · " + page.referenceReason
                    }
                    ColumnLayout {
                        visible: page.referencePanel && page.hasProject && !page.referenceReason
                        Layout.fillWidth: true; spacing: 5
                        DawControls.Small {
                            objectName: "tuningReferenceStatus"
                            Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                            color: page.hasReference ? page.theme.accent : page.theme.muted
                            text: page.referenceActive && page.hasReference ? page.t("正在使用参考模仿")
                                : page.hasReference
                                    ? (page.controller.studioPreparedReferenceRetained
                                        ? page.t("已载入原唱干声 · 拖动下方滑块将重新生成模仿曲线（保留手绘）")
                                        : page.t("已载入干声，可启用模仿或直接调整滑块。"))
                                    : page.t("选择原唱干声后可调整以下模仿强度。")
                        }
                        DawControls.Button {
                            objectName: "tuningToggleReferenceEffect"
                            visible: page.hasReference
                            Layout.fillWidth: true
                            enabled: !page.view.busy
                            quiet: page.referenceActive
                            text: page.referenceActive ? page.t("清除参考效果") : page.t("启用参考模仿")
                            onClicked: {
                                if (page.referenceActive)
                                    page.controller.clearStudioReferenceEffect()
                                else
                                    page.controller.setStudioModeKey("reference")
                            }
                        }
                        Repeater {
                            model: [{key:"loudness", label:"响度/力度"}, {key:"tension", label:"张力"},
                                    {key:"breathiness", label:"气声"}, {key:"voicing", label:"实声比例"}]
                            delegate: StudioAmount {
                                required property var modelData
                                objectName: "tuningReferenceAmount_" + channel
                                channel: modelData.key
                                fieldLabel: page.t(modelData.label)
                                supported: page.referenceControls.includes(channel === "loudness" ? "dynamics" : channel)
                                enabled: page.hasReference && !page.view.busy && supported
                                onMoved: page.controller.setStudioReferenceAmount(channel, value)
                            }
                        }
                        DawControls.Button {
                            objectName: "tuningResetReferenceAmounts"
                            quiet: true; leadingGlyph: "refresh"
                            enabled: page.hasReference && !page.view.busy
                            text: page.t("恢复默认强度")
                            onClicked: page.controller.resetStudioReferenceAmounts()
                        }
                        UiInspectorSection {
                            objectName: "tuningReferenceDetails"
                            Layout.fillWidth: true
                            theme: page.theme
                            title: page.t("进阶细节（实验）")
                            expanded: false
                            visible: page.controller.studioReferenceDetails.length > 0
                            Repeater {
                                model: [
                                    {key: "stabilize_pitch_intonation", name: "tuningStabilizePitch",
                                        label: page.t("修正原唱微跑调（保留滑音颤音）")},
                                    {key: "reference_phoneme_timing", name: "tuningPhonemeTiming",
                                        label: page.t("模仿原唱咬字快慢")},
                                    {key: "reference_mouth_opening", name: "tuningMouthOpening",
                                        label: page.t("模仿原唱开口度（SV2）")},
                                    {key: "reference_auto_breath", name: "tuningAutoBreath",
                                        label: page.t("自动插入句间换气（br）")},
                                    {key: "reference_falsetto", name: "tuningFalsetto",
                                        label: page.t("模仿原唱真假声（ACEP）")}
                                ]
                                delegate: UiCheckBox {
                                    required property var modelData
                                    readonly property bool intonation: modelData.key === "stabilize_pitch_intonation"
                                    objectName: modelData.name
                                    Layout.fillWidth: true
                                    theme: page.theme
                                    visible: page.controller.studioReferenceDetails.includes(modelData.key)
                                    enabled: page.hasReference && !page.view.busy
                                        && (!intonation || page.controller.studioCanRebuildReferencePitch)
                                    text: modelData.label
                                    checked: page.view[modelData.key] ?? intonation
                                    onToggled: page.controller.setStudioReferenceDetail(modelData.key, checked)
                                }
                            }
                        }
                    }
                    ColumnLayout {
                        visible: !page.referencePanel
                        Layout.fillWidth: true; spacing: 6
                        DawControls.Small { color: page.theme.text; text: page.t("唱腔风格") }
                        UiComboBox {
                            objectName: "tuningStyleCombo"
                            theme: page.theme; Layout.fillWidth: true
                            enabled: page.hasProject && !page.view.busy
                            fieldLabel: page.t("唱腔风格")
                            textRole: "label"; valueRole: "id"; model: page.styleChoices
                            currentIndex: model.findIndex(row => row.id === page.controller.studioStyle)
                            displayText: currentText || page.brush.recipeName || page.t(page.controller.studioStyle)
                            onActivated: index => page.controller.applyStudioStyle(valueAt(index))
                        }
                        DawControls.Small { color: page.theme.text; text: page.t("叠加特色唱腔（可选）") }
                        TechniqueChoice {
                            objectName: "tuningTechniqueCombo"
                            fieldLabel: page.t("叠加特色唱腔（可选）")
                        }
                        DawControls.Small {
                            Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                            text: page.t("可叠加在上方风格之上，用于戏腔或转音点缀。")
                        }
                        TechniqueDetails {}
                        DawControls.Small {
                            objectName: "tuningStyleScope"
                            Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                            visible: page.hasProject
                            text: page.t("全曲 · {0} 条演唱轨").replace("{0}", page.styleTargets.filter(Boolean).length)
                                + (page.marked ? "\n" + page.t("选区 · {0} 条演唱轨 · {1}–{2} s")
                                    .replace("{0}", page.selectedTrackCount)
                                    .replace("{1}", page.selection.start.toFixed(2)).replace("{2}", page.selection.end.toFixed(2)) : "")
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 6
                            DawControls.Button {
                                objectName: "tuningApplyStyleSong"
                                Layout.fillWidth: true
                                primary: true
                                enabled: page.hasProject && !page.view.busy && (page.hasBrush || page.hasTargetRegions)
                                text: page.hasBrush ? page.t("套用到全曲") : page.t("清除所选轨风格")
                                helpText: page.hasBrush
                                    ? page.t("替换所选演唱轨的全曲风格和唱腔，包括已有片段。可以撤销。")
                                    : page.t("移除所选演唱轨的风格片段。可以撤销。")
                                onClicked: {
                                    page.controller.clearStudioReferenceEffect()
                                    page.controller.applyStyleToSong()
                                }
                            }
                            DawControls.Button {
                                objectName: "tuningApplyStyleSelection"
                                Layout.fillWidth: true
                                enabled: page.hasProject && page.hasBrush && page.marked && page.selectedTrackCount > 0 && !page.view.busy
                                text: page.t("套用到选区")
                                helpText: page.t("只对当前选中时间段生成片段，同轨重叠自动覆盖。")
                                onClicked: {
                                    page.controller.clearStudioReferenceEffect()
                                    page.controller.addRegion()
                                }
                            }
                        }
                        DawControls.Small {
                            Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                            text: page.t("用「框选风格」在钢琴卷帘拖出选区。")
                        }
                        Repeater {
                            model: [{key:"strength", label:"风格强度"}, {key:"loudness", label:"动态力度"},
                                    {key:"tension", label:"张力"}, {key:"breathiness", label:"气声"}]
                            delegate: StudioAmount {
                                required property var modelData
                                objectName: "tuningStyleAmount_" + channel
                                channel: modelData.key
                                fieldLabel: page.t(modelData.label)
                                supported: channel === "tension" ? !!page.view.supportsTension
                                    : channel === "breathiness" ? !!page.view.supportsBreathiness : true
                                enabled: page.hasProject && !page.view.busy && supported
                                    && (channel !== "strength" || page.controller.studioStyle !== "none")
                                onMoved: {
                                    page.controller.clearStudioReferenceEffect()
                                    page.controller.setStudioAmount(channel, value)
                                }
                            }
                        }
                    }
                }
                Section {
                    visible: !page.note.id && !page.regionInfo.id && !page.referencePanel && page.hasProject
                    title: page.t("局部片段") + " (" + page.controller.regions.length + ")"
                    expanded: page.controller.regions.length > 0
                    RowLayout {
                        Layout.fillWidth: true; spacing: 6
                        DawControls.Button {
                            Layout.fillWidth: true; enabled: page.marked && !page.view.busy
                            leadingGlyph: "plus"; quiet: true
                            text: page.t("当前选区设为片段")
                            onClicked: page.controller.addRegion()
                        }
                        DawControls.Tool {
                            visible: page.controller.regions.length > 0
                            glyph: "trash"; enabled: !page.view.busy
                            text: page.t("清空")
                            onClicked: page.controller.clearRegions()
                        }
                    }
                    Repeater {
                        model: page.controller.regions
                        delegate: RowLayout {
                            required property var modelData
                            Layout.fillWidth: true
                            UiCheckBox {
                                theme: page.theme; checked: modelData.enabled
                                Accessible.name: page.t("启用片段")
                                onToggled: page.controller.enableRegion(modelData.id, checked)
                            }
                            DawControls.Tool {
                                Layout.fillWidth: true
                                leftAligned: true
                                selected: modelData.id === page.selection.regionId
                                text: Number(modelData.start).toFixed(1) + "–" + Number(modelData.end).toFixed(1) + "s · "
                                    + (modelData.label || "") + " · " + modelData.trackName
                                onClicked: page.controller.editRegion(modelData.id)
                            }
                            DawControls.Tool { glyph: "close"; text: page.t("移除片段"); onClicked: page.controller.removeRegion(modelData.id) }
                        }
                    }
                }
                DawControls.Button {
                    objectName: "tuningOpenStyleLibrary"
                    visible: !page.note.id && !page.regionInfo.id && !page.referencePanel
                    Layout.fillWidth: true; Layout.margins: 10
                    quiet: true; leadingGlyph: "palette"; trailingGlyph: "arrow_right"
                    text: page.t("打开风格卡片库")
                    onClicked: page.openLibrary()
                }
                DawControls.Small {
                    Layout.fillWidth: true; Layout.leftMargin: 10; Layout.rightMargin: 10
                    visible: !!page.controller.studioNotice
                    text: page.controller.studioNotice
                    elide: Text.ElideNone; wrapMode: Text.Wrap
                }
            }
        }
    }
    Rectangle {
        anchors.fill: parent
        objectName: "tuningReviewPanel"
        visible: page.reviewOpen && !page.lyrics.opened
        color: page.theme.glassChrome
        ColumnLayout {
            anchors.fill: parent; spacing: 6
            RowLayout {
                Layout.fillWidth: true; Layout.margins: 8
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 2
                    Label {
                        text: page.t("待核对清单"); color: page.theme.text
                        font.weight: Font.DemiBold
                    }
                    DawControls.Small {
                        text: page.t("已处理 {0} / {1}").replace("{0}", page.reviewProgress.resolved)
                            .replace("{1}", page.reviewProgress.total)
                    }
                }
                DawControls.Tool { text: page.t("返回核对与灌词"); onClicked: page.controller.setReviewPanelOpen(false) }
            }
            Flow {
                Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8; spacing: 3
                Repeater {
                    model: [
                        {key: "all", label: page.t("全部")}, {key: "pitch", label: page.t("音高")},
                        {key: "split_ghost", label: page.t("碎音与切分")},
                        {key: "lyric_gap", label: page.t("漏音与词")},
                        {key: "tone_clash", label: page.t("倒字协音")}
                    ]
                    delegate: DawControls.Tool {
                        required property var modelData
                        objectName: "reviewFilter_" + modelData.key
                        selected: page.controller.reviewCategoryFilter === modelData.key
                        text: modelData.label
                        onClicked: page.controller.setReviewCategoryFilter(modelData.key)
                    }
                }
            }
            Flow {
                Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8; spacing: 3
                visible: page.controller.reviewMixAvailable || page.reviewProgress.autoGhostCount > 0
                DawControls.Tool {
                    visible: page.controller.reviewMixAvailable
                    text: page.t("干声"); selected: page.controller.reviewAudioMode === "dry"
                    onClicked: page.controller.setReviewAudioMode("dry")
                }
                DawControls.Tool {
                    visible: page.controller.reviewMixAvailable
                    text: page.t("原曲"); selected: page.controller.reviewAudioMode === "mix"
                    onClicked: page.controller.setReviewAudioMode("mix")
                }
                DawControls.Tool {
                    visible: page.reviewProgress.autoGhostCount > 0; enabled: !page.view.busy
                    text: page.t("清理误识别碎音（{0}）").replace("{0}", page.reviewProgress.autoGhostCount)
                    onClicked: page.controller.cleanAllHighConfidenceGhosts()
                }
            }
            UiG2Rect {
                objectName: "tuningToneRescueBar"
                visible: (page.reviewProgress.toneRescueCount || 0) > 0
                Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8
                Layout.preferredHeight: toneRescueCol.implicitHeight + 12
                radius: VwaTheme.radiusSm
                fillColor: page.theme.bgRaised
                borderWidth: 1
                borderColor: page.theme.glassBorder
                ColumnLayout {
                    id: toneRescueCol
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.margins: 6; spacing: 6
                    RowLayout {
                        Layout.fillWidth: true; spacing: 6
                        DawControls.Small {
                            text: page.t("救字力度")
                            color: page.theme.text
                        }
                        UiSegmentedControl {
                            objectName: "tuningToneRescueIntensity"
                            Layout.fillWidth: true
                            theme: page.theme
                            labels: [page.t("轻"), page.t("标准"), page.t("强")]
                            currentIndex: Math.max(0, ["light", "standard", "strong"].indexOf(page.controller.toneRescueIntensity || "standard"))
                            onActivated: index => page.controller.setToneRescueIntensity(["light", "standard", "strong"][index] || "standard")
                        }
                    }
                    DawControls.Button {
                        objectName: "tuningBatchToneRescue"
                        Layout.fillWidth: true
                        primary: true
                        enabled: !page.view.busy
                        text: page.t("一键曲线救字（{0}）").replace("{0}", page.reviewProgress.toneRescueCount || 0)
                        onClicked: page.controller.rescueAllToneClashes(page.controller.toneRescueIntensity || "standard")
                    }
                }
            }
            UiG2Rect {
                visible: !!page.controller.reviewNotice
                Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8
                Layout.preferredHeight: reviewNoticeCaption.implicitHeight + 10
                radius: VwaTheme.radiusSm
                fillColor: page.theme.bgRaised
                DawControls.Small {
                    id: reviewNoticeCaption
                    anchors.fill: parent; anchors.margins: 5
                    color: page.theme.warning
                    text: page.controller.reviewNotice; wrapMode: Text.Wrap; elide: Text.ElideNone
                }
            }
            UiDivider { theme: page.theme; Layout.fillWidth: true }
            ScrollView {
                Layout.fillWidth: true; Layout.fillHeight: true
                clip: true; contentWidth: availableWidth
                Flickable {
                    id: reviewFlick
                    contentWidth: width; contentHeight: reviewList.implicitHeight + 12
                    boundsBehavior: Flickable.StopAtBounds
                    ColumnLayout {
                        id: reviewList
                        x: 8; y: 4; width: Math.max(0, reviewFlick.width - 20); spacing: 6
                        DawControls.Small {
                            Layout.fillWidth: true
                            visible: !page.reviewItems.length
                            text: page.t("当前筛选下没有待核对的音符。")
                            wrapMode: Text.Wrap; elide: Text.ElideNone
                        }
                        DawControls.Small {
                            Layout.fillWidth: true
                            visible: primaryItems.model.length === 0 && secondaryItems.model.length > 0
                            text: page.t("高优先项已全部处理，以下为次要提示。")
                            wrapMode: Text.Wrap; elide: Text.ElideNone
                        }
                        Repeater {
                            id: primaryItems
                            model: page.reviewOpen ? page.reviewItems.filter(row => row.tier === "high") : []
                            delegate: ReviewCard {}
                        }
                        Section {
                            id: secondaryReview
                            objectName: "tuningSecondaryReview"
                            visible: secondaryItems.model.length > 0
                            title: page.t("次要提示（{0}）").replace("{0}", secondaryItems.model.length)
                            expanded: (primaryItems.model.length === 0 && secondaryItems.model.length > 0)
                                || secondaryItems.model.some(row => row.id === page.controller.reviewActiveId)
                            Repeater {
                                id: secondaryItems
                                model: page.reviewOpen ? page.reviewItems.filter(row => row.tier === "secondary") : []
                                delegate: ReviewCard {}
                            }
                        }
                        Section {
                            id: scoreAuditSection
                            objectName: "tuningScoreAuditSection"
                            readonly property var audit: page.controller.scoreAudit || ({})
                            readonly property var auditFindings: audit.findings || []
                            title: page.t("工程结构体检")
                            expanded: !!scoreAuditSection.audit.scanned
                            RowLayout {
                                Layout.fillWidth: true; spacing: 6
                                DawControls.Button {
                                    objectName: "tuningRunScoreAudit"
                                    Layout.fillWidth: true
                                    quiet: !scoreAuditSection.audit.scanned
                                    enabled: page.hasProject && !page.view.busy
                                    text: page.t("扫描工程结构")
                                    onClicked: page.controller.runScoreAudit()
                                }
                                DawControls.Tool {
                                    objectName: "tuningCleanMicroNotes"
                                    visible: Number(scoreAuditSection.audit.cleanableMicroCount || 0) > 0
                                    enabled: !page.view.busy
                                    text: page.t("清理空碎音（{0}）").replace("{0}", Number(scoreAuditSection.audit.cleanableMicroCount || 0))
                                    onClicked: page.controller.applyScoreAuditFix("clean_micro_notes")
                                }
                            }
                            Flow {
                                visible: !!scoreAuditSection.audit.scanned
                                Layout.fillWidth: true; spacing: 4
                                UiBadge {
                                    theme: page.theme
                                    visible: !!scoreAuditSection.audit.estimatedKey
                                    text: page.t("估算调性 ") + String(scoreAuditSection.audit.estimatedKey || "")
                                }
                                UiBadge {
                                    theme: page.theme
                                    text: Number(scoreAuditSection.audit.totalFindings || 0) > 0
                                        ? page.t("发现 {0} 处结构提示").replace("{0}", Number(scoreAuditSection.audit.totalFindings || 0))
                                        : page.t("工程结构健康")
                                }
                            }
                            Repeater {
                                model: scoreAuditSection.auditFindings
                                delegate: RowLayout {
                                    required property var modelData
                                    objectName: "tuningScoreAuditRow"
                                    Layout.fillWidth: true; spacing: 4
                                    DawControls.Tool {
                                        Layout.fillWidth: true; leftAligned: true
                                        enabled: !!modelData.canLocate
                                        text: [modelData.timeText, modelData.label, modelData.reason].filter(Boolean).join(" · ")
                                        onClicked: page.focusNote(modelData)
                                    }
                                    DawControls.Tool {
                                        objectName: "tuningScoreAuditFix"
                                        visible: !!modelData.canFix
                                        enabled: !page.view.busy
                                        primary: true
                                        text: modelData.fixLabel || page.t("修复")
                                        onClicked: page.controller.applyScoreAuditFix(modelData.findingId)
                                    }
                                }
                            }
                        }
                        Section {
                            objectName: "tuningIssuesList"
                            visible: page.protectionIssues.rows.length > 0
                            title: page.t("编辑保护")
                            Repeater {
                                model: page.protectionIssues.rows
                                delegate: DawControls.Tool {
                                    required property var modelData
                                    objectName: "tuningIssueRow"
                                    Layout.fillWidth: true; leftAligned: true
                                    text: [(modelData.lyric || page.t("无歌词音符")), modelData.reason].join(" · ")
                                    onClicked: page.focusNote(modelData)
                                }
                            }
                            DawControls.Small {
                                Layout.fillWidth: true; wrapMode: Text.Wrap
                                visible: page.protectionIssues.truncated
                                text: page.t("还有更多问题。处理当前清单后可重新检查。")
                            }
                        }
                        DawControls.Small {
                            Layout.fillWidth: true; wrapMode: Text.Wrap
                            visible: !!page.reviewProgress.truncated
                            text: page.t("准备报告仅保留了优先级最高的核对项。")
                        }
                    }
                }
            }
            UiDivider { theme: page.theme; Layout.fillWidth: true }
            DawControls.Small {
                Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8
                wrapMode: Text.Wrap
                text: page.t("待核对项为可选提示，无需全部处理即可直接导出。")
            }
            DawControls.Button {
                objectName: "tuningReviewExport"
                Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8; Layout.bottomMargin: 8
                enabled: page.hasProject && !page.view.busy
                primary: true; leadingGlyph: "export_file"
                text: page.t("导出工程")
                onClicked: page.exportProject()
            }
        }
    }
}
