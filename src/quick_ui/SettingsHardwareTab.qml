import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property var page
    objectName: "settingsHardware"
    spacing: 16
    SettingsControls.Group {
        title: page.t("音频输出")
        SettingsControls.Setting {
            title: page.t("输出设备")
            action: RowLayout {
                implicitWidth: 360
                UiComboBox {
                    theme: page.theme
                    Layout.fillWidth: true
                    model: page.workspace.ux.audioOutputDevices
                    valueRole: "name"
                    currentIndex: indexOfValue(page.workspace.ux.selectedAudioOutputDevice)
                    ToolTip.visible: (hovered || visualFocus) && !!currentText
                    ToolTip.delay: 500
                    ToolTip.text: currentText
                    onActivated: page.workspace.ux.selectAudioOutputDevice(currentValue)
                }
                SettingsControls.Action {
                    objectName: "settingsRefreshAudioDevices"
                    glyph: "refresh"
                    quiet: true
                    padding: 0
                    implicitWidth: 32
                    implicitHeight: 32
                    text: page.t("刷新音频设备")
                    helpText: page.t("重新扫描本机音频输出设备列表。")
                    Accessible.name: page.t("刷新音频设备")
                    onClicked: page.workspace.ux.refreshAudioDevices()
                }
                SettingsControls.Action {
                    text: page.t("测试发声"); leadingGlyph: "play"
                    helpText: page.t("在当前输出设备上播放测试音。")
                    onClicked: page.controller.testAudioOutput()
                }
            }
        }
        SettingsControls.Setting {
            title: page.t("缓冲档位")
            action: SettingsControls.Choice { settingsPage: page;
                objectName: "settingsAudioBufferProfile"
                key: "audio_buffer_profile"
                model: page.options(["低延迟", "标准（推荐）", "稳健防卡顿"], ["low", "balanced", "safe"])
            }
        }
        SettingsControls.Setting {
            title: page.t("WASAPI 独占模式")
            helpText: page.t("降低播放延迟；开启期间其他软件可能暂时无声，不可用时自动回退共享模式。")
            action: SettingsControls.Check { settingsPage: page;
                objectName: "settingsAudioExclusiveMode"
                key: "audio_exclusive_mode"
            }
        }
    }
    SettingsControls.Group {
        title: page.t("显卡与算力")
        SettingsControls.Setting {
            title: page.t("显卡加速")
            detail: page.t("已识别的分离设备") + " · " + page.workspace.shellStatus.accelerator
                + (page.workspace.shellStatus.acceleratorGpu && page.workspace.shellStatus.acceleratorGpuName
                   ? " (" + page.workspace.shellStatus.acceleratorGpuName + ")" : "")
            action: SettingsControls.Choice { settingsPage: page;
                key: "gpu_backend"
                model: page.options(["自动推荐", "NVIDIA CUDA", "WebGPU（跨品牌显卡）", "DirectML", "仅使用 CPU"],
                                    ["auto", "cuda", "webgpu", "dml", "cpu"])
            }
        }
        SettingsControls.Setting {
            title: page.t("DirectML / WebGPU 指定显卡")
            detail: page.t("双显卡笔记本可手动指定独立显卡，避免默认使用核显。")
            action: SettingsControls.Choice { settingsPage: page;
                objectName: "settingsGpuAdapter"
                key: "dml_adapter"
                model: page.controller.gpuAdapters
            }
        }
        SettingsControls.Setting {
            title: page.t("CPU 并行线程")
            action: SettingsControls.Choice { settingsPage: page; key: "cpu_threads"; model: page.options(["自动", "2", "4", "8", "12", "16"], [0, 2, 4, 8, 12, 16]) }
        }
        SettingsControls.Setting {
            title: page.t("界面渲染方式")
            detail: page.controller.renderFallbackActive
                ? page.t("检测到多次启动渲染异常，当前已自动切换为软件兼容渲染。")
                : page.t("仅在画面闪烁或黑屏时修改，重启生效。")
            action: RowLayout {
                spacing: 6
                SettingsControls.Action {
                    objectName: "settingsResetRenderFallbackButton"
                    visible: !!page.controller.renderFallbackActive
                    text: page.t("重试硬件加速")
                    onClicked: page.controller.resetRenderFallback()
                }
                SettingsControls.Choice { settingsPage: page; key: "render_backend"; model: page.options(["自动", "Direct3D 11", "OpenGL", "软件兼容渲染"],
                                                                     ["auto", "d3d11", "opengl", "software"]) }
            }
        }
    }
}
