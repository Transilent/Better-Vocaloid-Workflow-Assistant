import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

ColumnLayout {
    required property Item page
    property alias timeline: timelineLoader.item
    property alias searchField: lyricSearch
    property alias auditionBalance: balance.value
    component Field: UiTextField { theme: page.theme; Layout.fillWidth: true }

    visible: page.workspaceTab === 0 || (!page.hasProject && !page.distilling)
    Layout.fillWidth: true; Layout.fillHeight: true; spacing: 0
    Rectangle {
        objectName: "tuningToolbar"
        visible: page.hasProject
        Layout.fillWidth: true
        Layout.preferredHeight: topStripRow.implicitHeight + 8
        color: page.theme.glassChrome
        RowLayout {
            id: topStripRow
            anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8; anchors.topMargin: 4; anchors.bottomMargin: 4
            spacing: 8
            TimelineViewportStrip {
                objectName: "tuningViewportStrip"
                Layout.fillWidth: true
                theme: page.theme
                leadingInset: Math.min(page.roll.plotLeft, 92)
                trailingInset: 4
                timelineStart: page.roll.origin
                timelineDuration: page.hasProject ? page.roll.fullSpan : 0
                viewportStart: page.roll.visibleStart
                viewportSpan: page.roll.visibleSpan
                onViewportRequested: (start, span) => page.controller.setViewport(start, span)
                playheadPosition: page.playhead < 0 ? NaN : page.playhead
                markers: [].concat(...page.phraseRows.map(p => [{start: p.start, end: p.end,
                    kind: p.number === page.directory.activeIndex ? "active_phrase" : "phrase"}]
                    .concat(p.issues.map(item => ({start: item.start, end: item.end, kind: "issue"})))))
            }
            DawControls.Tool {
                objectName: "tuningCheckIssues"
                leftPadding: 9; rightPadding: 9
                leadingGlyph: "issues"
                warning: page.hasProject && page.controller.issueCount > 0
                quiet: !(page.hasProject && page.controller.issueCount > 0)
                text: page.controller.issueCount > 0
                    ? page.t("待核对 ({0})").replace("{0}", page.controller.issueCount) : page.t("核对")
                helpText: page.t("查看音符与编辑问题，点击即可定位。")
                selected: page.reviewOpen && page.inspectorOpen
                enabled: page.hasProject && !page.view.busy
                onClicked: page.toggleReview()
            }
            DawControls.Tool {
                objectName: "tuningDetails"
                leftPadding: 8; rightPadding: 8
                quiet: !(page.detailsOpen && page.inspectorOpen && !page.reviewOpen)
                selected: (page.detailsOpen && page.inspectorOpen && !page.reviewOpen)
                text: page.t("详情")
                helpText: page.t("查看当前音符属性、准备页风格档案与详细参数。")
                enabled: page.hasProject
                onClicked: page.toggleDetails()
            }
        }
    }
    UiDivider { visible: page.hasProject; theme: page.theme; Layout.fillWidth: true }
    Item {
        Layout.fillWidth: true; Layout.fillHeight: true
        Loader {
            id: timelineLoader
            anchors.fill: parent
            active: page.hasProject
            // Delay compiling the score editor as well as constructing it.
            Component.onCompleted: setSource(Qt.resolvedUrl("TuningTimeline.qml"), {
                phrase: Qt.binding(() => page.currentPhrase),
                pageActive: Qt.binding(() => page.pageActive),
                editActions: {split: page.splitAction, merge: page.mergeAction, deleteNotes: page.deleteAction, openQuantize: page.openQuantize},
                theme: page.theme, controller: page.controller,
                view: Qt.binding(() => page.view),
                tracks: Qt.binding(() => page.tracks),
                notes: [], // ProjectNotes supplies the score directly.
                regions: Qt.binding(() => page.controller.regions.filter(row => row.enabled)),
                reviewMarkers: Qt.binding(() => page.controller.reviewMarkers),
                reviewActiveId: Qt.binding(() => page.controller.reviewActiveId),
                reviewTimelineEnd: Qt.binding(() => page.controller.reviewTimelineEnd),
                showPlayhead: false, enableAudioTransport: false,
                compact: Qt.binding(() => timelineLoader.width < 640),
                inspectionTime: Number.NaN
            })
        }
        TuningEmptyLauncher {
            visible: !page.hasProject
            anchors.fill: parent
            controller: page.controller
            theme: page.theme
            projectFiles: page.projectFiles
            dragging: projectDrop.containsDrag
            onOpenProjectRequested: page.projectPicker.open()
            onChooseProjectRequested: url => page.controller.chooseProject(url)
            onNavigateRequested: route => page.studio.navigate(route)
            onOpenLibraryRequested: page.openLibrary()
        }
        DropArea {
            id: projectDrop
            objectName: "tuningProjectDrop"
            anchors.fill: parent
            enabled: !VwaTheme.hasActiveModal && !page.hasProject && !page.view.busy
            onEntered: drag => drag.accepted = drag.hasUrls && page.controller.canDropProject(drag.urls)
            onDropped: drop => {
                if (drop.hasUrls && page.controller.canDropProject(drop.urls)) {
                    drop.acceptProposedAction()
                    page.controller.chooseProject(drop.urls[0])
                }
            }
        }
        UiG2Rect {
            visible: page.searchOpen
            anchors.right: parent.right; anchors.top: parent.top
            anchors.margins: 12
            width: 272; height: 42; radius: page.theme.radiusLg; z: 10
            fillColor: page.theme.glassEnabled ? page.theme.glassElevated : page.theme.bgSurface
            borderWidth: 1
            borderColor: page.theme.glassBorder
            Rectangle {
                visible: page.theme.glassEnabled
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                height: 1; color: page.theme.glassSpecular
            }
            RowLayout {
                anchors.fill: parent; anchors.margins: 4
                Field {
                    id: lyricSearch
                    objectName: "tuningLyricSearch"
                    leadingGlyph: "search"
                    placeholderText: page.t("输入歌词，回车查找下一处")
                    text: page.view.query || ""
                    onTextEdited: page.controller.setQuery(text)
                    onAccepted: page.controller.stepLyricMatch(1)
                    Keys.onEscapePressed: event => { page.closeSearch(); event.accepted = true }
                }
                DawControls.Tool { text: page.t("关闭搜词"); glyph: "close"; onClicked: page.closeSearch() }
            }
        }
        UiG2Rect {
            id: quantizePanel
            objectName: "tuningQuantizePanel"
            visible: page.hasProject && page.quantizeOpen && page.roll.scoreEditable
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: 12
            width: Math.min(348, Math.max(260, parent.width - 24))
            implicitHeight: quantizeCol.implicitHeight + 24
            radius: page.theme.radiusLg
            z: 11
            fillColor: page.theme.glassEnabled ? page.theme.glassElevated : page.theme.bgSurface
            borderWidth: 1
            borderColor: page.theme.glassBorder
            property int division: 16
            property string targetMode: "onset"
            property real strength: 1.0
            property real swing: 0.0
            property bool wholeTrack: page.roll.selectedNotes.length === 0
            Connections {
                target: page.roll
                function onSelectedNotesChanged() {
                    if (page.roll.selectedNotes.length === 0)
                        quantizePanel.wholeTrack = true
                    else if (page.quantizeOpen)
                        quantizePanel.wholeTrack = false
                }
            }
            Rectangle {
                visible: page.theme.glassEnabled
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                height: 1; color: page.theme.glassSpecular
            }
            ColumnLayout {
                id: quantizeCol
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.margins: 12
                spacing: 10
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Label {
                        text: page.t("音符量化")
                        color: page.theme.text
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                    }
                    DawControls.Small {
                        Layout.fillWidth: true
                        text: page.t("Ctrl+Z 可随时撤销")
                    }
                    DawControls.Tool {
                        objectName: "tuningQuantizeClose"
                        text: page.t("关闭")
                        glyph: "close"
                        onClicked: page.closeQuantize()
                    }
                }
                UiSegmentedControl {
                    objectName: "tuningQuantizeScope"
                    Layout.fillWidth: true
                    theme: page.theme
                    labels: [
                        page.roll.selectedNotes.length > 0
                            ? page.t("已选音符 ({0})").replace("{0}", page.roll.selectedNotes.length)
                            : page.t("已选音符"),
                        page.t("当前整轨")
                    ]
                    currentIndex: (quantizePanel.wholeTrack || page.roll.selectedNotes.length === 0) ? 1 : 0
                    onActivated: index => {
                        if (index === 0 && page.roll.selectedNotes.length === 0)
                            return
                        quantizePanel.wholeTrack = (index === 1)
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 4
                    DawControls.Small { text: page.t("节拍网格") }
                    Flow {
                        objectName: "tuningQuantizeGridRow"
                        Layout.fillWidth: true
                        spacing: 4
                        Repeater {
                            model: [
                                {label: "1/4", value: 4},
                                {label: "1/8", value: 8},
                                {label: "1/8T", value: 12},
                                {label: "1/16", value: 16},
                                {label: "1/16T", value: 24},
                                {label: "1/32", value: 32},
                                {label: "1/64", value: 64}
                            ]
                            delegate: DawControls.Tool {
                                required property var modelData
                                text: modelData.label
                                selected: quantizePanel.division === modelData.value
                                quiet: !selected
                                onClicked: quantizePanel.division = modelData.value
                            }
                        }
                    }
                }
                UiSegmentedControl {
                    objectName: "tuningQuantizeTarget"
                    Layout.fillWidth: true
                    theme: page.theme
                    labels: [page.t("对齐起点"), page.t("起点+时长"), page.t("仅结束"), page.t("仅时长")]
                    currentIndex: Math.max(0, ["onset", "both", "end", "duration"].indexOf(quantizePanel.targetMode))
                    onActivated: index => quantizePanel.targetMode = ["onset", "both", "end", "duration"][index] || "onset"
                }
                UiSlider {
                    objectName: "tuningQuantizeStrength"
                    Layout.fillWidth: true
                    theme: page.theme
                    compact: true
                    fieldLabel: page.t("量化力度")
                    from: 0.1; to: 1.0; stepSize: 0.05; resetValue: 1.0
                    value: quantizePanel.strength
                    valueText: Math.round(value * 100) + "%"
                    onMoved: quantizePanel.strength = value
                }
                UiSlider {
                    objectName: "tuningQuantizeSwing"
                    Layout.fillWidth: true
                    theme: page.theme
                    compact: true
                    fieldLabel: page.t("摇摆度")
                    from: -0.5; to: 0.5; stepSize: 0.05; resetValue: 0.0
                    value: quantizePanel.swing
                    valueText: (value > 0 ? "+" : "") + Math.round(value * 100) + "%"
                    onMoved: quantizePanel.swing = value
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Item { Layout.fillWidth: true }
                    DawControls.Button {
                        objectName: "tuningQuantizeApply"
                        primary: true
                        enabled: !page.view.busy && page.roll.scoreEditable
                        text: (quantizePanel.wholeTrack || page.roll.selectedNotes.length === 0)
                            ? page.t("量化整轨")
                            : page.t("量化已选 ({0})").replace("{0}", page.roll.selectedNotes.length)
                        onClicked: page.controller.quantizeNotes(
                            quantizePanel.division,
                            quantizePanel.strength,
                            quantizePanel.targetMode,
                            quantizePanel.wholeTrack || page.roll.selectedNotes.length === 0,
                            quantizePanel.swing
                        )
                    }
                }
            }
        }
    }
    Rectangle {
        visible: page.hasProject && !page.reviewOpen && !!page.controller.reviewNotice
        Layout.fillWidth: true
        Layout.preferredHeight: noticeBarRow.implicitHeight + 10
        color: page.theme.bgRaised
        RowLayout {
            id: noticeBarRow
            anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10; spacing: 8
            UiIcon { glyph: "info_circle"; tint: page.theme.accent; implicitWidth: 14; implicitHeight: 14 }
            DawControls.Small { Layout.fillWidth: true; color: page.theme.text; text: page.controller.reviewNotice; wrapMode: Text.Wrap }
        }
    }
    Rectangle {
        visible: page.hasProject && page.suggestions.length > 0 && !page.reviewOpen
        Layout.fillWidth: true
        Layout.preferredHeight: suggestion.implicitHeight + 10
        color: page.theme.bgRaised
        RowLayout {
            id: suggestion
            anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10; spacing: 6
            readonly property var finding: page.suggestions[0] || ({})
            UiStatusDot { theme: page.theme; state: "warning" }
            DawControls.Small { Layout.fillWidth: true; color: page.theme.text; text: suggestion.finding.reason || ""; wrapMode: Text.Wrap }
            DawControls.Tool {
                visible: !!suggestion.finding.canFix
                text: suggestion.finding.fixLabel || ""
                onClicked: page.controller.applyReviewFix(suggestion.finding.id)
            }
            DawControls.Tool {
                visible: !!suggestion.finding.editLyric
                text: page.t("修改歌词")
                onClicked: page.roll.openLyric(page.controller.focusReviewItem(suggestion.finding.id) || page.controller.currentSelectionNote())
            }
            DawControls.Tool { text: page.t("忽略"); onClicked: page.controller.dismissReviewItem(suggestion.finding.id) }
        }
    }
    UiDivider { visible: page.hasProject; theme: page.theme; Layout.fillWidth: true }
    Rectangle {
        visible: page.hasProject
        Layout.fillWidth: true
        Layout.preferredHeight: bottomControlFlow.implicitHeight + 12
        color: page.theme.glassChrome
        Flow {
            id: bottomControlFlow
            anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: 10; anchors.rightMargin: 10
            spacing: 6
            DawControls.Button {
                objectName: "playPhrase"
                primary: true
                leadingGlyph: page.controller.reviewAudioPlayingId ? "pause" : "play"
                text: page.controller.reviewAudioPlayingId ? page.t("停止") : page.t("播放")
                helpText: page.t("播放或停止当前乐句 (Space)")
                onClicked: page.playAction.trigger()
            }
            DawControls.Tool {
                glyph: "loop"
                selected: page.auditionLoop
                helpText: page.t("循环播放当前乐句")
                onClicked: { page.auditionLoop = !page.auditionLoop; page.controller.stopReviewAudio() }
            }
            UiSegmentedControl {
                theme: page.theme
                labels: [page.t("仅原唱"), page.t("原唱+轻钢琴"), page.t("仅钢琴")]
                currentIndex: page.auditionMode
                onActivated: i => {
                    page.controller.stopReviewAudio()
                    if (i !== 2 && !page.directory.hasReferenceAudio) {
                        page.referencePicker.open()
                        return
                    }
                    page.auditionMode = i
                }
            }
            UiSlider {
                id: balance
                visible: page.auditionMode === 1 && page.directory.hasReferenceAudio
                width: 88
                compact: true; theme: page.theme
                from: 0; to: 1; value: 0.25; stepSize: 0.01
                valueText: Math.round(value * 100) + "%"
            }
            DawControls.Tool {
                visible: page.auditionMode !== 2 && page.directory.hasReferenceAudio && page.controller.reviewMixAvailable
                text: page.controller.reviewAudioMode === "dry" ? page.t("干声") : page.t("混音")
                onClicked: page.controller.setReviewAudioMode(page.controller.reviewAudioMode === "dry" ? "mix" : "dry")
            }
            DawControls.Tool {
                visible: !page.directory.hasReferenceAudio
                leadingGlyph: "plus"
                text: page.t("绑定原唱")
                helpText: page.t("选择原唱音频以启用「原唱+轻钢琴」对照与原唱音高吸附")
                onClicked: page.referencePicker.open()
            }
            DawControls.Small {
                visible: page.roll.selectedNotes.length === 0 && bottomControlFlow.width >= 600
                height: 28
                verticalAlignment: Text.AlignVCenter
                text: "  " + page.t("点选音符可编辑 · 双击空白补音符")
                elide: Text.ElideRight
            }
            Row {
                visible: page.roll.selectedNotes.length > 0
                spacing: 4
                DawControls.Tool { leadingGlyph: "trash"; text: page.t("删"); helpText: page.t("删除选中音符 (Del)"); enabled: page.deleteAction.enabled; onClicked: page.deleteAction.trigger() }
                DawControls.Tool { leadingGlyph: "link"; text: page.t("合"); helpText: page.t("与下一音符合并 (M)"); enabled: page.mergeAction.enabled; onClicked: page.mergeAction.trigger() }
                DawControls.Tool { text: page.t("切"); helpText: page.t("在光标处切开 (S)"); enabled: page.splitAction.enabled; onClicked: page.splitAction.trigger() }
                DawControls.Tool { text: "-12"; helpText: page.t("降八度"); enabled: page.splitAction.enabled; onClicked: page.directory.action("-12") }
                DawControls.Tool { text: "+12"; helpText: page.t("升八度"); enabled: page.splitAction.enabled; onClicked: page.directory.action("12") }
                DawControls.Tool {
                    leadingGlyph: "target"
                    text: page.t("吸原唱")
                    helpText: page.directory.hasReferenceAudio ? page.t("吸附到原唱调内音高 (A)") : page.t("请先绑定原唱音频")
                    enabled: page.splitAction.enabled && page.directory.hasReferenceAudio
                    onClicked: page.directory.action("snap")
                }
            }
            DawControls.Tool {
                objectName: "tuningQuantizeToggle"
                visible: page.roll.scoreEditable
                selected: page.quantizeOpen
                quiet: !page.quantizeOpen
                text: page.t("量化")
                helpText: page.t("将选中音符或当前整轨按节拍网格量化 (Q)")
                enabled: !page.view.busy
                onClicked: page.quantizeOpen ? page.closeQuantize() : page.openQuantize()
            }
        }
    }
}
