import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    id: popover
    property QtObject theme: VwaTheme
    property string title: ""
    property string subtitle: ""
    property bool pageScoped: true
    property bool showCloseButton: title.length > 0
    property Item blurSource: null
    property real blurOffsetX: x
    property real blurOffsetY: y
    property string inlineError: ""
    property string primaryText: ""
    property string secondaryText: ""
    property bool primaryEnabled: true
    property var _afterClosedAction: null
    property bool _settled: false
    property bool _useAnchor: false
    property real _anchorX: 0
    property real _anchorY: 0

    signal primaryTriggered()
    signal secondaryTriggered()
    signal accepted()
    signal rejected()

    onVisibleChanged: {
        if (visible) VwaTheme.registerOverlay(popover)
        else VwaTheme.unregisterOverlay(popover)
    }
    Component.onDestruction: VwaTheme.unregisterOverlay(popover)

    onAboutToShow: _settled = false

    function accept() {
        _settled = true
        accepted()
        close()
    }
    function reject() {
        _settled = true
        rejected()
        close()
    }
    function openAfterClosed(callback) {
        if (visible) {
            _afterClosedAction = callback
            close()
        } else if (callback) {
            Qt.callLater(callback)
        }
    }

    readonly property Connections pageConnections: Connections {
        target: VwaTheme
        enabled: popover.pageScoped
        function onClosePageModalsRequested() {
            popover._afterClosedAction = null
            if (popover.visible) popover.close()
        }
    }

    onClosed: {
        _useAnchor = false
        if (!_settled) {
            _settled = true
            rejected()
        }
        if (inlineError) inlineError = ""
        if (_afterClosedAction) {
            const action = _afterClosedAction
            _afterClosedAction = null
            Qt.callLater(action)
        }
    }

    parent: Overlay.overlay
    modal: false
    dim: false
    focus: true
    margins: Math.round(10 * theme.scale)
    padding: Math.round(16 * theme.scale)
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    readonly property real _centeredX: parent
        ? Math.max(margins, Math.min(Math.round((parent.width - width) / 2), parent.width - width - margins))
        : 0
    readonly property real _centeredY: parent
        ? Math.max(margins, Math.min(Math.round((parent.height - height) / 2), parent.height - height - margins))
        : 0
    x: _useAnchor ? _anchorX : _centeredX
    y: _useAnchor ? _anchorY : _centeredY
    height: parent ? Math.min(implicitHeight, Math.max(120, parent.height - 2 * margins)) : implicitHeight

    readonly property int headerGap: headerBar.visible ? Math.round(10 * theme.scale) : 0
    topPadding: padding + (headerBar.visible ? headerBar.implicitHeight + headerGap : 0)
    readonly property int actionGap: actionArea.implicitHeight > 0 ? Math.round(10 * theme.scale) : 0
    bottomPadding: padding + actionGap + actionArea.implicitHeight

    function openAt(anchor, dx, dy) {
        if (!anchor || !parent) {
            _useAnchor = false
            open()
            return
        }
        const point = anchor.mapToItem(parent, dx || 0, dy === undefined ? anchor.height : dy)
        const w = Math.max(width, implicitWidth)
        const h = Math.max(height, implicitHeight)
        _anchorX = Math.max(margins, Math.min(point.x, parent.width - w - margins))
        _anchorY = Math.max(margins, Math.min(point.y, parent.height - h - margins))
        _useAnchor = true
        open()
    }

    enter: Transition {
        enabled: !popover.theme.reduceMotion
        ParallelAnimation {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 130; easing.type: Easing.OutCubic }
            NumberAnimation { property: "scale"; from: 0.96; to: 1.0; duration: 155; easing.type: Easing.OutBack; easing.overshoot: 1.08 }
        }
    }
    exit: Transition {
        enabled: !popover.theme.reduceMotion
        ParallelAnimation {
            NumberAnimation { property: "opacity"; from: 1; to: 0; duration: 95; easing.type: Easing.InCubic }
            NumberAnimation { property: "scale"; from: 1.0; to: 0.96; duration: 95; easing.type: Easing.InCubic }
        }
    }

    readonly property ColumnLayout headerBar: ColumnLayout {
        parent: popover.background
        visible: popover.title.length > 0 || popover.subtitle.length > 0
        x: popover.leftPadding
        y: popover.padding
        width: popover.availableWidth
        spacing: Math.round(4 * popover.theme.scale)
        RowLayout {
            Layout.fillWidth: true
            spacing: Math.round(8 * popover.theme.scale)
            UiText {
                Layout.fillWidth: true
                theme: popover.theme
                role: "title"
                text: popover.title
                elide: Text.ElideRight
                visible: text.length > 0
            }
            AbstractButton {
                id: closeBtn
                visible: popover.showCloseButton
                implicitWidth: Math.round(28 * popover.theme.scale)
                implicitHeight: Math.round(28 * popover.theme.scale)
                hoverEnabled: true
                background: Rectangle {
                    radius: popover.theme.radiusSm
                    color: closeBtn.down ? popover.theme.pressed
                        : closeBtn.hovered ? popover.theme.hover : "transparent"
                }
                contentItem: UiText {
                    theme: popover.theme
                    text: "×"
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    tone: closeBtn.hovered ? "primary" : "muted"
                }
                onClicked: popover.reject()
            }
        }
        UiText {
            Layout.fillWidth: true
            visible: popover.subtitle.length > 0
            theme: popover.theme
            role: "caption"
            tone: "muted"
            text: popover.subtitle
            wrapMode: Text.Wrap
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.topMargin: Math.round(4 * popover.theme.scale)
            implicitHeight: 1
            Layout.preferredHeight: 1
            color: popover.theme.glassEnabled ? "transparent"
                : (popover.theme.lineSubtle !== undefined ? popover.theme.lineSubtle : popover.theme.line)
            Rectangle {
                anchors.fill: parent
                visible: popover.theme.glassEnabled
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.00; color: "transparent" }
                    GradientStop { position: 0.12; color: popover.theme.glassDivider }
                    GradientStop { position: 0.50; color: popover.theme.glassBorderSubtle }
                    GradientStop { position: 0.88; color: popover.theme.glassDivider }
                    GradientStop { position: 1.00; color: "transparent" }
                }
            }
        }
    }

    readonly property ColumnLayout actionArea: ColumnLayout {
        parent: popover.background
        x: popover.leftPadding
        width: popover.availableWidth
        y: popover.contentItem ? popover.contentItem.y + popover.contentItem.height + popover.actionGap : popover.topPadding
        spacing: Math.round(8 * popover.theme.scale)
        UiText {
            objectName: "popoverInlineError"
            Layout.fillWidth: true
            visible: !!text
            theme: popover.theme
            tone: "error"
            text: popover.inlineError
            wrapMode: Text.Wrap
        }
        RowLayout {
            visible: !!popover.primaryText || !!popover.secondaryText
            Layout.fillWidth: true
            Item { Layout.fillWidth: true }
            AbstractButton {
                id: secondaryBtn
                visible: !!popover.secondaryText
                hoverEnabled: true
                leftPadding: Math.round(14 * popover.theme.scale)
                rightPadding: Math.round(14 * popover.theme.scale)
                topPadding: Math.round(6 * popover.theme.scale)
                bottomPadding: Math.round(6 * popover.theme.scale)
                implicitHeight: Math.round(32 * popover.theme.scale)
                scale: down && !popover.theme.reduceMotion ? 0.975 : 1.0
                Behavior on scale {
                    enabled: !popover.theme.reduceMotion
                    NumberAnimation {
                        duration: secondaryBtn.down ? 65 : 155
                        easing.type: secondaryBtn.down ? Easing.OutCubic : Easing.OutBack
                        easing.overshoot: 1.15
                    }
                }
                background: Rectangle {
                    radius: popover.theme.radiusMd
                    color: secondaryBtn.down
                        ? (popover.theme.glassEnabled ? popover.theme.glassControlPressed : popover.theme.pressed)
                        : secondaryBtn.hovered
                        ? (popover.theme.glassEnabled ? popover.theme.glassControlHover : popover.theme.hover)
                        : (popover.theme.glassEnabled ? popover.theme.glassControl : popover.theme.surface)
                    border.width: 1
                    border.color: popover.theme.glassEnabled
                        ? (popover.theme.dark ? Qt.rgba(1, 1, 1, secondaryBtn.hovered ? 0.16 : 0.10) : popover.theme.glassBorder)
                        : popover.theme.line
                    Behavior on color {
                        enabled: !popover.theme.reduceMotion && !secondaryBtn.down
                        ColorAnimation { duration: 110 }
                    }
                    Rectangle {
                        visible: popover.theme.glassEnabled
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                        height: 1
                        opacity: popover.theme.dark ? 0.45 : 0.85
                        color: popover.theme.glassSpecular
                    }
                }
                contentItem: UiText {
                    theme: popover.theme
                    text: popover.secondaryText
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
                onClicked: popover.secondaryTriggered()
            }
            AbstractButton {
                id: primaryBtn
                objectName: "popoverPrimaryAction"
                visible: !!popover.primaryText
                enabled: popover.primaryEnabled
                hoverEnabled: true
                leftPadding: Math.round(14 * popover.theme.scale)
                rightPadding: Math.round(14 * popover.theme.scale)
                topPadding: Math.round(6 * popover.theme.scale)
                bottomPadding: Math.round(6 * popover.theme.scale)
                implicitHeight: Math.round(32 * popover.theme.scale)
                opacity: enabled ? 1.0 : 0.48
                scale: down && !popover.theme.reduceMotion ? 0.975 : 1.0
                Behavior on scale {
                    enabled: !popover.theme.reduceMotion
                    NumberAnimation {
                        duration: primaryBtn.down ? 65 : 155
                        easing.type: primaryBtn.down ? Easing.OutCubic : Easing.OutBack
                        easing.overshoot: 1.15
                    }
                }
                background: Rectangle {
                    radius: popover.theme.radiusMd
                    color: primaryBtn.down ? popover.theme.accentPressed
                        : primaryBtn.hovered ? popover.theme.accentHover : popover.theme.accent
                    border.width: popover.theme.glassEnabled ? 1 : 0
                    border.color: popover.theme.dark ? Qt.rgba(1, 1, 1, 0.22) : Qt.rgba(1, 1, 1, 0.28)
                    Behavior on color {
                        enabled: !popover.theme.reduceMotion && !primaryBtn.down
                        ColorAnimation { duration: 110 }
                    }
                    Rectangle {
                        visible: primaryBtn.enabled && !primaryBtn.down && popover.theme.glassEnabled
                        z: -1
                        anchors.fill: parent
                        anchors.leftMargin: -1; anchors.rightMargin: -1
                        anchors.topMargin: 1; anchors.bottomMargin: -2
                        radius: parent.radius + 1
                        color: popover.theme.glassAccentGlow
                        opacity: primaryBtn.hovered ? 1.0 : 0.72
                    }
                    Rectangle {
                        visible: popover.theme.glassEnabled
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                        height: 1
                        opacity: popover.theme.dark ? 0.65 : 0.85
                        color: popover.theme.glassSpecular
                    }
                }
                contentItem: UiText {
                    theme: popover.theme
                    text: popover.primaryText
                    color: popover.theme.accentInk !== undefined ? popover.theme.accentInk : popover.theme.base
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
                onClicked: popover.primaryTriggered()
            }
        }
    }

    background: UiSurface {
        theme: popover.theme
        tier: "glass"
        elevated: true
        radius: popover.theme.radiusLg !== undefined ? popover.theme.radiusLg : Math.round(14 * popover.theme.scale)
        blurSource: popover.visible ? popover.blurSource : null
        blurOffsetX: popover.blurOffsetX
        blurOffsetY: popover.blurOffsetY
    }
}
