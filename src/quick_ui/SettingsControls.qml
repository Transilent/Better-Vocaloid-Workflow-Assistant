import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts
import "core"

QtObject {
    component Group: UiGroupedSection { theme: VwaTheme; Layout.fillWidth: true }
    component Setting: UiSettingRow {
        theme: VwaTheme; Layout.fillWidth: true
        explainTruncation: true
    }
    component Choice: UiComboBox {
        required property var settingsPage
        property string key
        theme: VwaTheme
        implicitWidth: 245
        currentIndex: settingsPage.indexOf(model, settingsPage.settings[key])
        ToolTip.visible: (hovered || visualFocus) && !!currentText
        ToolTip.delay: 500
        ToolTip.text: currentText
        onActivated: settingsPage.controller.setSetting(key, currentValue)
    }
    component Segments: UiSegmentedControl {
        required property var settingsPage
        property string key
        property var values
        theme: VwaTheme
        currentIndex: Math.max(0, values.indexOf(settingsPage.settings[key]))
        onActivated: index => settingsPage.controller.setSetting(key, values[index])
    }
    component Check: UiCheckBox {
        required property var settingsPage
        property string key
        theme: VwaTheme
        checked: !!settingsPage.settings[key]
        onToggled: settingsPage.controller.setSetting(key, checked)
    }
    component Action: UiButton { theme: VwaTheme; explainTruncation: true }
    component Hint: Label {
        Layout.fillWidth: true
        Layout.leftMargin: 12
        Layout.rightMargin: 12
        color: VwaTheme.muted
        font.pixelSize: VwaTheme.fontSm
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }
}
