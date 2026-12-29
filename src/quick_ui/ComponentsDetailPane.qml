import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Item {
    required property var page
    UiEmptyState {
        anchors.centerIn: parent
        visible: !page.current.id
        theme: page.theme; glyph: "nav_components"
        title: page.t(page.controller.loading ? "正在检查组件…" : "没有符合条件的组件")
    }
    ScrollView {
        id: details
        objectName: "componentDetail"
        anchors.fill: parent
        visible: !!page.current.id
        clip: true
        contentWidth: availableWidth
        bottomPadding: page.theme.shellDockOccupiedHeight
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        ColumnLayout {
            width: details.availableWidth - 5
            spacing: 14
            ComponentsControls.Section {
                ColumnLayout {
                    Layout.fillWidth: true; Layout.margins: 13
                    spacing: 8
                    RowLayout {
                        Layout.fillWidth: true
                        Label {
                            Layout.fillWidth: true
                            text: page.name(page.current)
                            color: page.theme.text; font.pixelSize: page.theme.fontDisplay
                            font.bold: true; wrapMode: Text.Wrap
                        }
                        UiBadge { theme: page.theme; text: page.kindText(page.current); ink: page.theme.muted }
                        UiBadge { theme: page.theme; text: page.stateText(page.current); ink: page.stateColor(page.current) }
                    }
                    ComponentsControls.Caption {
                        visible: Number(page.current.disk_bytes) > 0 || Number(page.current.download_bytes) > 0
                        font.features: ({"tnum": 1})
                        text: page.t("占用空间") + " · " + page.size(page.current.disk_bytes)
                            + (page.current.download_bytes ? "  /  " + page.t("下载大小") + " · " + page.size(page.current.download_bytes) : "")
                    }
                    ComponentsControls.Caption {
                        objectName: "componentHealthReason"
                        visible: !!page.current.detail && page.current.status !== "ready"
                        text: page.t(page.current.detail || "")
                    }
                    ComponentsControls.Caption {
                        visible: page.current.managed_kind === "builtin_core" && page.current.status !== "ready"
                            && (!page.current.can_install || page.current.status === "error")
                        text: page.current.status === "error"
                            ? page.t("请检查安装目录是否可读取，然后重新检查。")
                            : page.t("请用 VWA 安装程序修复内置组件，再返回当前工作区。")
                    }
                    Flow {
                        Layout.fillWidth: true; Layout.preferredHeight: implicitHeight
                        spacing: 6
                        ComponentsControls.Action {
                            objectName: "componentInstall"
                            visible: !!page.current.can_install && page.current.status !== "ready"
                            enabled: page.idle; primary: true; leadingGlyph: "plus"
                            text: page.current.id === "expression" ? page.t("安装或修复唱腔组件") : page.t("下载安装"); helpText: page.t("下载安装当前选择的版本。")
                            onClicked: { page.selectCurrent(); page.controller.installSelected() }
                        }
                        ComponentsControls.Action {
                            visible: page.current.managed_kind === "optional" && !!page.current.can_use
                                && !!page.current.model && !page.inUse.includes(page.current.id)
                            enabled: page.idle; primary: page.current.status === "ready"; leadingGlyph: "check"
                            text: page.t("设为默认"); helpText: page.t("在准备页默认使用这套分离方案。")
                            onClicked: { page.selectCurrent(); page.controller.setSelectedDefault() }
                        }
                        ComponentsControls.Action {
                            visible: !!page.current.can_install
                            enabled: page.idle; quiet: true; leadingGlyph: "refresh"; trailingGlyph: "chevron_down"
                            text: page.t("换线路重试"); helpText: page.t("当前下载慢或失败时换一个节点继续下，已下载进度会保留。")
                            onClicked: { page.selectCurrent(); page.sourceMenu.popup() }
                        }
                        ComponentsControls.Action {
                            objectName: "componentVerify"
                            visible: !!page.current.can_verify
                            enabled: page.idle; quiet: true; leadingGlyph: "check_circle"
                            text: page.t("检查文件是否损坏"); helpText: page.t("逐份核对组件文件是否完整。")
                            onClicked: { page.selectCurrent(); page.controller.verifySelected() }
                        }
                        ComponentsControls.Action {
                            objectName: "componentOpenDirectory"
                            visible: !!page.current.install_path
                            enabled: !!page.current.can_open; quiet: true; glyph: "folder"
                            text: page.t("打开目录"); helpText: page.t("在文件管理器中查看此组件。")
                            onClicked: page.controller.openComponentDirectory(page.current.id)
                        }
                        ComponentsControls.Action {
                            objectName: "copyComponentFailure"
                            visible: !!page.current.has_shared_failure && page.current.id !== page.operation.component
                            quiet: true; leadingGlyph: "copy"
                            text: page.t("复制报错信息（不含隐私）")
                            helpText: page.t("仅复制组件、操作阶段、错误码和所选下载源，不上传信息。")
                            onClicked: page.controller.copyComponentFailure(page.current.id)
                        }
                        ComponentsControls.Action {
                            objectName: "componentUninstall"
                            visible: !!page.current.can_remove
                            enabled: page.idle && !page.controller.preparationBusy; quiet: true; leadingGlyph: "trash"
                            text: page.t("卸载"); helpText: page.t("释放当前版本占用的空间，保留歌曲工程。")
                            onClicked: { page.removeId = page.current.id; page.removeDialog.open() }
                        }
                    }
                }
            }
            ComponentsControls.Section {
                title: page.t("用途、效果与区别")
                UiSettingRow {
                    theme: page.theme; Layout.fillWidth: true; explainTruncation: true
                    title: page.t("能做什么"); detail: page.facts[0] || ""
                }
                UiSettingRow {
                    theme: page.theme; Layout.fillWidth: true; explainTruncation: true
                    title: page.t("什么时候选它"); detail: page.facts[1] || ""
                }
            }
            ComponentsControls.Section {
                title: page.t("硬件、版本与安装")
                ColumnLayout {
                    Layout.fillWidth: true; Layout.margins: 13
                    spacing: 9
                    ComponentsControls.Caption { text: page.facts[2] || "" }
                    Loader {
                        Layout.fillWidth: true
                        active: page.current.id === "roformer" || page.current.id === "roformer_onnx"
                        visible: active
                        sourceComponent: page.current.id === "roformer" ? runtimeOptions : webGpuOptions
                        Component {
                            id: runtimeOptions
                            RoformerRuntimeBar {
                                theme: page.theme; controller: page.controller
                                health: page.current.health || ({}); idle: page.idle
                            }
                        }
                        Component {
                            id: webGpuOptions
                            RoformerOnnxBar {
                                theme: page.theme; controller: page.controller
                                health: page.current.health || ({}); idle: page.idle
                            }
                        }
                    }
                    ComponentsControls.Caption {
                        objectName: "componentDiskWarning_" + (page.current.id || "")
                        visible: !!page.current.low_space && !!page.current.can_install
                        color: page.theme.warning
                        text: page.t("安装空间不足，还剩 {0}，预计需要 {1}。")
                            .replace("{0}", page.size(page.current.free_space)).replace("{1}", page.size(page.current.reserve_space))
                    }
                    ComponentsControls.Caption {
                        objectName: "componentCheckResult"
                        readonly property var check: page.current.last_check || ({})
                        visible: page.current.id !== page.operation.component && !!page.current.can_verify
                        color: check.verified ? page.theme.success : check.state ? page.theme.warning : page.theme.muted
                        text: {
                            if (!check.state)
                                return page.t("尚未检查文件完整性")
                            const notice = check.verified ? page.t("文件完整性检查通过")
                                : check.state === "cancelled" ? page.t("已取消文件检查")
                                : page.current.managed_kind === "optional" ? page.t("有文件未通过检查，可重新下载安装")
                                : page.t("有文件未通过检查，请查看下方清单。")
                            return check.expected > 0
                                ? notice + " · " + page.t("已核对 {0} / {1} 个文件")
                                    .replace("{0}", check.checked || 0).replace("{1}", check.expected)
                                : notice
                        }
                    }
                    Repeater {
                        model: (page.current.last_check || {}).issue_rows || []
                        delegate: ComponentsControls.Caption {
                            required property var modelData
                            text: [modelData.path, page.t(modelData.reason)].filter(Boolean).join(" · ")
                            visible: page.current.id !== page.operation.component
                        }
                    }
                    ComponentsControls.Caption {
                        objectName: "componentInstallPath"
                        visible: !!page.current.install_path
                        text: page.t("安装位置") + " · " + (page.current.install_path || "")
                        elide: Text.ElideMiddle; wrapMode: Text.NoWrap
                        HoverHandler { id: pathHover }
                        ToolTip.visible: pathHover.hovered && visible; ToolTip.delay: 500
                        ToolTip.text: page.current.install_path || ""
                    }
                }
            }
        }
    }
}
