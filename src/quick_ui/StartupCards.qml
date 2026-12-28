import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Item {
    id: cards
    required property QtObject theme
    required property QtObject controller
    readonly property var update: updateCard.visible ? controller.support.startup : ({})
    readonly property bool updateActionable: !!cards.update.apply_ready
        || (cards.update.update_state !== "failed"
            && !!(cards.update.can_update || cards.update.can_full_migrate))
    property bool updateQueued: false
    property bool openingManual: false
    function drainQueuedUpdate() {
        if (cards.updateQueued && !cards.openingManual && !cards.theme.hasActiveModal && !cards.theme.hasActiveOverlay && !guide.visible) {
            cards.updateQueued = false
            Qt.callLater(cards.openUpdate)
        }
    }
    Connections {
        target: cards.theme
        function onHasActiveModalChanged() { cards.drainQueuedUpdate() }
        function onHasActiveOverlayChanged() { cards.drainQueuedUpdate() }
    }
    function t(value) { return controller.text(value) }
    function openGuide() { if (!guide.visible) guide.open() }
    function openUpdate() {
        if ((cards.theme.hasActiveModal || cards.theme.hasActiveOverlay || guide.visible || cards.openingManual) && !updateCard.visible)
            updateQueued = true
        else if (!updateCard.visible)
            updateCard.open()
    }

    UiPopover {
        id: guide
        pageScoped: false
        objectName: "quickWelcomeGuide"
        theme: cards.theme
        width: Math.min(720, parent ? parent.width - 48 : 720)
        title: cards.t("欢迎使用 VWA")
        property bool choseScene: false
        property bool handoffToManual: false
        onAboutToShow: {
            choseScene = false
            handoffToManual = false
        }
        onClosed: {
            if (!handoffToManual) cards.openingManual = false
            cards.controller.finishQuickGuide(choseScene)
            if (!handoffToManual) cards.drainQueuedUpdate()
        }
        contentItem: ColumnLayout {
            spacing: 12
            Label {
                Layout.fillWidth: true
                text: cards.t("从今天要做的事开始。")
                color: cards.theme.muted
            }
            GridLayout {
                Layout.fillWidth: true
                columns: 2
                columnSpacing: 8
                rowSpacing: 8
                Repeater {
                    model: {
                        const rows = [
                            {label:"我要扒谱 / 翻调", detail:"分离干声并生成 SynthV / OpenUtau / VOCALOID 工程。", icon:"nav_processing", route:"processing"},
                            {label:"我要调教虚拟歌手", detail:"打开 SVP / USTX / VPR 工程，套用风格或模仿原唱。", icon:"nav_tuning", route:"tuning"},
                            {label:"我要混音与出视频", detail:"平衡人声与伴奏，导出成品并制作 PV 视频。", icon:"nav_mixdown", route:"audio_mixdown"}
                        ]
                        const showChorus = !cards.controller || !cards.controller.support || !cards.controller.support.settings || cards.controller.support.settings.show_chorus_workspace !== false
                        if (showChorus) {
                            rows.splice(2, 0, {label:"我要修真人录音", detail:"修复干声的音准、节奏与音量，去爆音和喷麦。", icon:"nav_chorus", route:"chorus"})
                        }
                        return rows
                    }
                    delegate: UiButton {
                        required property var modelData
                        theme: cards.theme
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        Layout.minimumWidth: 0
                        Layout.preferredHeight: 68
                        leftAligned: true
                        centerDetail: true
                        leadingGlyph: modelData.icon
                        text: cards.t(modelData.label)
                        detail: cards.t(modelData.detail)
                        onClicked: {
                            guide.choseScene = true
                            guide.close()
                            cards.controller.navigate(modelData.route)
                        }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                UiButton {
                    theme: cards.theme; quiet: true
                    leadingGlyph: "help_circle"
                    text: cards.t("查看使用指南")
                    onClicked: {
                        guide.handoffToManual = true
                        cards.openingManual = true
                        guide.openAfterClosed(() => {
                            cards.controller.showUserManual()
                            cards.openingManual = false
                        })
                    }
                }
                UiButton {
                    theme: cards.theme; quiet: true
                    text: cards.t("复制交流 QQ 群号") + " · " + String(cards.controller.support.qqGroup || "")
                    onClicked: cards.controller.support.copyCommunity()
                }
                Item { Layout.fillWidth: true }
                UiButton { theme: cards.theme; primary: true; text: cards.t("开始创作"); onClicked: guide.close() }
            }
        }
    }
    UiPopover {
        id: updateCard
        pageScoped: false
        objectName: "quickUpdateReminder"
        theme: cards.theme
        width: Math.min(495, parent ? parent.width - 48 : 495)
        title: cards.t("发现新版本")
        property bool actionTaken: false
        onAboutToShow: actionTaken = false
        onClosed: if (!actionTaken) cards.controller.support.deferUpdate(86400)
        contentItem: ColumnLayout {
            spacing: 10
            Label {
                Layout.fillWidth: true
                text: cards.t("可以在设置中查看更新内容。") + " " + (cards.update.version || "")
                color: cards.theme.text
                wrapMode: Text.Wrap
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                UiButton {
                    objectName: "updateRemindTomorrow"
                    theme: cards.theme
                    text: cards.t("明天提醒")
                    onClicked: { updateCard.actionTaken = true; cards.controller.support.deferUpdate(86400); updateCard.close() }
                }
                UiButton {
                    objectName: "updateOpenSettings"
                    theme: cards.theme
                    primary: !cards.updateActionable
                    text: cards.t("查看更新")
                    onClicked: { updateCard.actionTaken = true; cards.controller.support.dismissUpdate(); updateCard.close(); cards.controller.openSettingsTab("about") }
                }
                UiButton {
                    objectName: "updateDirectAction"
                    theme: cards.theme; primary: true
                    visible: cards.updateActionable
                    enabled: !cards.controller.support.workBusy
                    text: cards.update.apply_ready ? cards.t("立即重启并安装")
                        : cards.update.can_update ? cards.t("下载更新")
                        : cards.t("一键下载并自动迁移")
                    onClicked: {
                        const up = cards.update
                        updateCard.actionTaken = true
                        cards.controller.support.dismissUpdate()
                        updateCard.close()
                        cards.controller.openSettingsTab("about")
                        if (up.apply_ready) cards.controller.support.applyUpdate()
                        else if (up.can_update) cards.controller.support.downloadUpdate()
                        else if (up.can_full_migrate) cards.controller.support.startFullMigration()
                    }
                }
            }
        }
    }
}
