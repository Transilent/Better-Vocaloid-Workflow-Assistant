import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts
import "core"

QtObject {
    component PresetButton: UiButton {
        required property var owner
        theme: owner.theme
        objectName: visible ? "preparationPresetButton" : ""
        leadingGlyph: "sparkles"
        leftPadding: Math.round(13 * theme.scale)
        rightPadding: Math.round(13 * theme.scale)
        enabled: !owner.locked
        text: owner.t("快捷预设")
        helpText: owner.t("按本机硬件一键选用快速/均衡/精细预设，或保存与切换常用配置。")
        onClicked: owner.recommendationDialogLoader.ensure().open()
    }
    component Group: UiGroupedSection { theme: VwaTheme; Layout.fillWidth: true }
    component Setting: UiSettingRow {
        theme: VwaTheme; Layout.fillWidth: true
        explainTruncation: true
    }
    component Action: UiButton {
        theme: VwaTheme
        explainTruncation: true
        helpText: leadingGlyph || trailingGlyph || disclosure >= 0 ? text : ""
    }
    component Caption: Label {
        id: caption
        property string fullText: ""
        Layout.fillWidth: true
        HoverHandler { id: captionHover; enabled: caption.truncated || !!caption.fullText }
        ToolTip.visible: captionHover.hovered && !!ToolTip.text
        ToolTip.delay: 500
        ToolTip.text: fullText || text
        color: VwaTheme.muted
        font.pixelSize: 12
        elide: Text.ElideRight
        textFormat: Text.PlainText
    }
    component Choice: UiComboBox {
        theme: VwaTheme; implicitWidth: 245
        ToolTip.visible: (hovered || visualFocus) && !!currentText
        ToolTip.delay: 500
        ToolTip.text: fieldLabel ? fieldLabel + " · " + currentText : currentText
    }
    component Toggle: UiCheckBox {
        property string helpText: text || Accessible.name
        ToolTip.visible: (hovered || visualFocus) && !!helpText
        ToolTip.delay: 500
        ToolTip.text: helpText
    }
}
