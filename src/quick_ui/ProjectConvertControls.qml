import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts
import "core"

QtObject {
    component Action: UiButton {
        theme: VwaTheme
        explainTruncation: true
        helpText: leadingGlyph || trailingGlyph || glyph || disclosure >= 0 ? text : ""
    }
    component Setting: UiSettingRow { theme: VwaTheme; explainTruncation: true }
    component Toggle: UiCheckBox {
        property string helpText: text
        ToolTip.visible: (hovered || visualFocus) && !!helpText
        ToolTip.delay: 500
        ToolTip.text: helpText
    }
    component Caption: Label {
        HoverHandler { id: labelHover; enabled: parent.truncated }
        ToolTip.visible: labelHover.hovered
        ToolTip.delay: 500
        ToolTip.text: text
    }
}
