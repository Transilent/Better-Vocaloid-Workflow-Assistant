import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property var page
    spacing: 16
    SettingsControls.Group {
        title: page.t("界面与语言")
        SettingsControls.Setting {
            title: page.t("界面语言")
            detail: page.t("重新打开软件后显示所选语言。")
            action: SettingsControls.Choice { settingsPage: page; key: "ui_language"; model: page.options(["简体中文", "English", "日本語"], ["zh-CN", "en", "ja"]) }
        }
    }
    SettingsControls.Group {
        title: page.t("外观主题")
        SettingsControls.Setting {
            title: page.t("外观模式")
            action: SettingsControls.Segments { settingsPage: page; key: "theme"; labels: ["跟随系统", "浅色", "深色"].map(page.t); values: ["system", "light", "dark"] }
        }
        SettingsControls.Setting {
            title: page.t("窗口材质")
            action: SettingsControls.Segments { settingsPage: page; key: "material"; labels: ["自动", "纯色", "半透明"].map(page.t); values: ["auto", "solid", "glass"] }
        }
        SettingsControls.Setting {
            title: page.t("主题色板")
            action: SettingsControls.Segments {
                objectName: "settingsAccentPalette"
                settingsPage: page
                key: "accent_palette"
                labels: ["冰晶棱镜", "经典鸢尾紫"].map(page.t)
                values: ["prism_frost", "iris"]
            }
        }
    }
    SettingsControls.Group {
        title: page.t("创作工具")
        SettingsControls.Setting {
            title: page.t("键盘快捷键")
            detail: page.t("按工作区查看键位，或录制自己习惯的组合。")
            action: SettingsControls.Action {
                objectName: "settingsShortcutButton"
                leadingGlyph: "sliders"
                text: page.t("管理快捷键")
                onClicked: shortcutSettings.open()
            }
        }
        SettingsControls.Setting {
            title: page.t("全局预设库")
            detail: page.t("管理准备方案、唱腔风格和混音预设。")
            action: SettingsControls.Action {
                objectName: "settingsPresetLibraryButton"
                leadingGlyph: "layers"
                text: page.t("打开预设库")
                onClicked: page.workspace.openSettingsTab("presets")
            }
        }
    }
    SettingsControls.Group {
        title: page.t("显示与动效")
        SettingsControls.Setting {
            title: page.t("界面缩放")
            action: SettingsControls.Segments { settingsPage: page;
                key: "ui_scale"
                values: [100, 110, 125].includes(page.settings.ui_scale) ? [100, 110, 125] : [100, 110, 125, page.settings.ui_scale]
                labels: values.map(value => value + "%")
            }
        }
        SettingsControls.Setting {
            title: page.t("显示「真人人声修音」工作区")
            helpText: page.t("只用虚拟歌手时，可以隐藏修音入口，简化导航。随时可在这里重新开启。")
            action: SettingsControls.Check { settingsPage: page;
                objectName: "settingsShowChorusWorkspace"
                key: "show_chorus_workspace"
                Accessible.name: page.t("显示「真人人声修音」工作区")
            }
        }
        SettingsControls.Setting { title: page.t("减少界面动画"); action: SettingsControls.Check { settingsPage: page; key: "reduce_motion"; Accessible.name: page.t("减少界面动画") } }
    }
    ShortcutSheetDialog { id: shortcutSettings; theme: page.theme; controller: page.workspace.ux; editable: true }
}
