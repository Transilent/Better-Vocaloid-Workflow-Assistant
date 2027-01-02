import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

UiInspectorDrawer {
    required property var page
    readonly property QtObject dialogTheme: page.theme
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
    preferredWidth: 660
    onOpened: page.sources.recommendCards(page.draft.language)
    onClosed: page.sources.clearRecommendation()
    contentItem: ColumnLayout {
        spacing: 10
        UiG2Rect {
            Layout.fillWidth: true
            implicitHeight: contextRow.implicitHeight + 14
            radius: dialogTheme.radiusMd
            fillColor: dialogTheme.glassPill
            borderWidth: 1
            borderColor: dialogTheme.glassBorderSubtle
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
                PreparationControls.Choice {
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
        Label {
            objectName: "preparationRecommendationDiskWarning"
            visible: !!recommendationDialog.plan.lowDiskWarning
            Layout.fillWidth: true
            text: String(recommendationDialog.plan.lowDiskWarning || "")
            color: dialogTheme.warning
            font.pixelSize: 12
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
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
                                UiG2Rect {
                                    width: 26; height: 26
                                    radius: VwaTheme.radiusSm
                                    fillColor: recCard.modelData.recommended ? dialogTheme.glassSelected : dialogTheme.glassPill
                                    borderWidth: 1
                                    borderColor: recCard.modelData.recommended ? dialogTheme.selectedLine : dialogTheme.glassBorderSubtle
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
                                UiG2Rect {
                                    id: bsInstallBanner
                                    objectName: "recommendInstallBs_" + recCard.modelData.key
                                    visible: !recCard.modelData.bsInstalled && !!recCard.modelData.bsInstallId
                                    implicitHeight: 22
                                    implicitWidth: bsBannerRow.implicitWidth + 14
                                    radius: VwaTheme.radiusSm
                                    fillColor: bsBannerHover.hovered ? dialogTheme.accent : dialogTheme.glassSelected
                                    borderWidth: 1
                                    borderColor: dialogTheme.selectedLine
                                    HoverHandler {
                                        id: bsBannerHover
                                        enabled: !page.locked && !recommendationDialog.plan.busy
                                        cursorShape: Qt.PointingHandCursor
                                    }
                                    TapHandler {
                                        enabled: !page.locked
                                        onTapped: {
                                            const dlg = page.recommendationDialogLoader.item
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
                                PreparationControls.Action {
                                    theme: dialogTheme
                                    objectName: "installRecommendation_" + recCard.modelData.key
                                    visible: !!recCard.modelData.installId
                                    quiet: true
                                    leadingGlyph: "nav_components"
                                    text: recCard.modelData.installLabel || ""
                                    enabled: !page.locked && !recommendationDialog.plan.busy
                                    onClicked: {
                                        const dlg = page.recommendationDialogLoader.item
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
                                PreparationControls.Action {
                                    theme: dialogTheme
                                    objectName: "applyRecommendation_" + recCard.modelData.key
                                    primary: !!recCard.modelData.recommended && !recCard.modelData.alreadyMatched
                                    leadingGlyph: recCard.modelData.alreadyMatched ? "check" : "sparkles"
                                    text: recCard.modelData.alreadyMatched ? page.t("当前已采用") : page.t("应用此方案")
                                    enabled: !!recCard.modelData.canApply && !recCard.modelData.alreadyMatched
                                        && !page.locked && !recommendationDialog.plan.busy
                                    onClicked: {
                                        const dlg = page.recommendationDialogLoader.item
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
                PreparationControls.Action {
                    objectName: "saveCurrentPreparationPlan"
                    quiet: true; leadingGlyph: "plus"
                    enabled: !page.locked
                    text: page.t("将当前设置存为方案…")
                    onClicked: { recommendationDialog.openAfterClosed(() => page.savePreset.open()) }
                }
                PreparationControls.Action {
                    objectName: "resetPreparationPlansDefault"
                    quiet: true; leadingGlyph: "refresh"
                    enabled: !page.locked
                    text: page.t("恢复默认设置")
                    onClicked: { page.controller.resetPreparationOptions(); recommendationDialog.close() }
                }
            }
            PreparationControls.Caption {
                visible: customPresetsSection.customPresets.length === 0
                text: page.t("暂无自定义方案；如需复用特定格式或参数，可点击右侧按钮保存当前页面设置。")
            }
            Flow {
                visible: customPresetsSection.customPresets.length > 0
                Layout.fillWidth: true
                spacing: 6
                Repeater {
                    model: customPresetsSection.customPresets
                    delegate: PreparationControls.Action {
                        required property var modelData
                        theme: dialogTheme
                        enabled: !page.locked
                        text: modelData.name
                        onClicked: {
                            const dlg = page.recommendationDialogLoader.item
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
            PreparationControls.Caption {
                text: page.t("切换演唱语言会同步更新准备页与上方方案的歌词组件检测。")
            }
            PreparationControls.Action {
                quiet: true
                leadingGlyph: "refresh"
                text: page.t("重新检测")
                enabled: !page.locked && !recommendationDialog.plan.busy
                onClicked: page.sources.recommendCards(page.draft.language)
            }
            PreparationControls.Action {
                text: page.t("关闭")
                onClicked: recommendationDialog.close()
            }
        }
    }
}
