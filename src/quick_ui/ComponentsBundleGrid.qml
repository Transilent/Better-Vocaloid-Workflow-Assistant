import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Flickable {
    required property var page
    objectName: "componentBundlesSection"
    clip: true
    contentWidth: width
    contentHeight: bundleGrid.implicitHeight + 12 + page.theme.shellDockOccupiedHeight
    ScrollBar.vertical: UiScrollBar { theme: page.theme }
    GridLayout {
        id: bundleGrid
        width: parent.width - 6
        columns: page.width >= 960 ? 2 : 1
        columnSpacing: 12; rowSpacing: 12
        Repeater {
            model: page.bundles
            delegate: UiCard {
                id: bundleCard
                required property var modelData
                readonly property var bundle: modelData
                readonly property bool runningThis: !!page.activeBundle.active && page.activeBundle.id === bundle.id
                objectName: "componentBundleCard_" + bundle.id
                theme: page.theme
                Layout.fillWidth: true
                Layout.alignment: Qt.AlignTop
                implicitHeight: bundleContent.implicitHeight + 28
                ColumnLayout {
                    id: bundleContent
                    anchors.fill: parent; anchors.margins: 14
                    spacing: 10
                    RowLayout {
                        Layout.fillWidth: true; spacing: 8
                        UiG2Rect {
                            radius: VwaTheme.radiusSm
                            fillColor: bundleCard.bundle.group === "language"
                                ? Qt.alpha(page.theme.accent, 0.14) : Qt.alpha(page.theme.success, 0.14)
                            implicitWidth: groupTag.implicitWidth + 12
                            implicitHeight: groupTag.implicitHeight + 6
                            Label {
                                id: groupTag
                                anchors.centerIn: parent
                                text: page.t(bundleCard.bundle.group_label)
                                color: bundleCard.bundle.group === "language" ? page.theme.accent : page.theme.success
                                font.pixelSize: page.theme.fontXs; font.bold: true
                            }
                        }
                        Label {
                            Layout.fillWidth: true
                            text: page.t(bundleCard.bundle.title)
                            color: page.theme.text; font.pixelSize: page.theme.fontTitle; font.bold: true
                            elide: Text.ElideRight
                        }
                        UiG2Rect {
                            radius: height / 2
                            fillColor: Qt.alpha(page.bundleStateColor(bundleCard.bundle), 0.14)
                            implicitWidth: bundleStatusLbl.implicitWidth + 14
                            implicitHeight: bundleStatusLbl.implicitHeight + 6
                            Label {
                                id: bundleStatusLbl
                                anchors.centerIn: parent
                                text: bundleCard.runningThis
                                    ? page.t("安装中") + " " + page.activeBundle.step + "/" + page.activeBundle.total
                                    : page.t(bundleCard.bundle.status_text)
                                color: page.bundleStateColor(bundleCard.bundle)
                                font.pixelSize: page.theme.fontXs; font.bold: true
                            }
                        }
                    }
                    ComponentsControls.Caption {
                        text: page.t(bundleCard.bundle.summary)
                        maximumLineCount: 3; elide: Text.ElideRight
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 6
                        Repeater {
                            model: bundleCard.bundle.items || []
                            delegate: ComponentsControls.Action {
                                required property var modelData
                                quiet: true
                                text: page.t(modelData.title) + " · " + page.t(modelData.status_text)
                                helpText: page.t("查看该底层组件的详细信息与校验状态。")
                                onClicked: page.inspectAtomic(modelData.id)
                            }
                        }
                    }
                    UiDivider { theme: page.theme; Layout.fillWidth: true }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 8
                        ComponentsControls.Caption {
                            Layout.fillWidth: true
                            color: bundleCard.bundle.low_space ? page.theme.warning : page.theme.muted
                            text: {
                                if (bundleCard.bundle.status === "ready")
                                    return page.t("套件内全部组件均已就绪，可直接使用。")
                                if (bundleCard.bundle.low_space)
                                    return page.t("安装空间不足，预计需预留 {0}。").replace("{0}", page.size(bundleCard.bundle.reserve_bytes))
                                if (bundleCard.bundle.can_install && bundleCard.bundle.download_bytes > 0)
                                    return page.t("还需下载 {0}（已就绪 {1} / {2} 项）")
                                        .replace("{0}", page.size(bundleCard.bundle.download_bytes))
                                        .replace("{1}", bundleCard.bundle.installed_count)
                                        .replace("{2}", bundleCard.bundle.total_count)
                                return page.t("已就绪 {0} / {1} 项")
                                    .replace("{0}", bundleCard.bundle.installed_count)
                                    .replace("{1}", bundleCard.bundle.total_count)
                            }
                        }
                        ComponentsControls.Action {
                            objectName: "installBundleButton_" + bundleCard.bundle.id
                            visible: !!bundleCard.bundle.can_install
                            primary: bundleCard.bundle.id === "hq_separation"
                            enabled: page.idle && !bundleCard.bundle.low_space
                            leadingGlyph: "plus"
                            text: bundleCard.bundle.status === "damaged" ? page.t("一键修复") : page.t("一键下齐")
                            onClicked: page.controller.installComponentBundle(bundleCard.bundle.id)
                        }
                        ComponentsControls.Action {
                            visible: !bundleCard.bundle.can_install
                            quiet: true
                            text: page.t("管理与校验")
                            onClicked: page.inspectAtomic((bundleCard.bundle.components || [])[0] || "")
                        }
                    }
                }
            }
        }
    }
}
