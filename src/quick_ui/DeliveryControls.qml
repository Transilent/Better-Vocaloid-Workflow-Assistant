import QtQuick
import QtQuick.Controls
import VwaTheme
import QtQuick.Layouts
import "core"

QtObject {
    component Caption: Label {
        id: caption
        property string fullPath: ""
        font.pixelSize: 12
        HoverHandler { id: captionHover; enabled: caption.truncated || !!caption.fullPath }
        ToolTip.visible: captionHover.hovered && !!ToolTip.text
        ToolTip.delay: 500
        ToolTip.text: fullPath || text
        color: VwaTheme.muted
        textFormat: Text.PlainText
    }
    component Heading: Label {
        font.pixelSize: 14
        font.weight: Font.DemiBold
        color: VwaTheme.text
    }
    component Action: UiButton {
        theme: VwaTheme
        explainTruncation: true
        helpText: leadingGlyph || trailingGlyph || glyph ? text : ""
    }
    component MediaDrop: DropArea {
        required property var page
        required property string purpose
        keys: ["text/uri-list"]
        enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && !page.busy
        onEntered: drag => drag.accepted = drag.hasUrls && page.controller.canDropMedia(purpose, drag.urls)
        onDropped: event => {
            if (event.hasUrls && page.controller.canDropMedia(purpose, event.urls)) {
                page.controller.pick(purpose, event.urls[0])
                event.acceptProposedAction()
            }
        }
    }
}
