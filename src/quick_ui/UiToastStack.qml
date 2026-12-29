import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Item {
    id: stack
    objectName: "uiToastStack"
    property QtObject theme: VwaTheme
    required property QtObject controller
    property Item blurSource: null
    readonly property int maxVisible: 3
    readonly property int defaultDurationMs: 2800
    readonly property int alertDurationMs: 4600

    parent: Overlay.overlay ? Overlay.overlay : null
    anchors.top: parent ? parent.top : undefined
    anchors.right: parent ? parent.right : undefined
    anchors.topMargin: Math.round(52 * theme.scale)
    anchors.rightMargin: Math.round(16 * theme.scale)
    width: Math.min(parent ? parent.width - Math.round(32 * theme.scale) : 340, Math.round(340 * theme.scale))
    height: column.implicitHeight
    z: 10000

    ListModel {
        id: toastModel
        objectName: "uiToastModel"
    }

    property int nextId: 1

    function push(message, kind, actionLabel, actionId) {
        const text = String(message || "").trim()
        if (!text)
            return
        const tone = String(kind || "info")
        while (toastModel.count >= maxVisible)
            toastModel.remove(0)
        const isAlert = tone === "warning" || tone === "error" || !!actionLabel
        toastModel.append({
            toastId: nextId++,
            message: text,
            kind: tone,
            actionLabel: actionLabel || "",
            actionId: actionId || "",
            durationMs: isAlert ? alertDurationMs : defaultDurationMs,
            expiresAt: Date.now() + (isAlert ? alertDurationMs : defaultDurationMs),
            hovered: false
        })
        sweepTimer.restart()
    }

    function dismiss(toastId) {
        for (let i = 0; i < toastModel.count; ++i) {
            if (toastModel.get(i).toastId === toastId) {
                toastModel.remove(i)
                return
            }
        }
    }

    function accentFor(kind) {
        if (kind === "success")
            return theme.success
        if (kind === "warning")
            return theme.attention
        if (kind === "error")
            return theme.error
        return theme.accent
    }

    Timer {
        id: sweepTimer
        interval: 250
        repeat: true
        running: toastModel.count > 0
        onTriggered: {
            const now = Date.now()
            for (let i = toastModel.count - 1; i >= 0; --i) {
                const entry = toastModel.get(i)
                if (entry.hovered) {
                    toastModel.setProperty(i, "expiresAt", now + 900)
                } else if (entry.expiresAt <= now) {
                    toastModel.remove(i)
                }
            }
        }
    }

    Connections {
        target: stack.controller
        ignoreUnknownSignals: true
        function onToastActionRequested(message, kind, actionLabel, actionId) {
            for (let i = toastModel.count - 1; i >= 0; --i)
                if (toastModel.get(i).actionId) toastModel.remove(i)
            stack.push(message, kind, actionLabel, actionId)
        }
        function onToastRequested(message, kind) {
            stack.push(message, kind)
        }
    }

    Column {
        id: column
        width: parent.width
        spacing: Math.round(8 * stack.theme.scale)
        move: Transition {
            enabled: !stack.theme.reduceMotion
            NumberAnimation { properties: "y"; duration: 160; easing.type: Easing.OutCubic }
        }

        Repeater {
            model: toastModel
            delegate: Item {
                id: toastItem
                required property int index
                required property int toastId
                required property string message
                required property string kind
                required property string actionLabel
                required property string actionId
                required property int durationMs
                width: column.width
                height: row.implicitHeight + Math.round(18 * stack.theme.scale)
                opacity: 1
                scale: 1
                property real _dropY: 0
                transform: Translate { y: toastItem._dropY }

                HoverHandler {
                    id: toastHover
                    onHoveredChanged: {
                        if (toastItem.index >= 0 && toastItem.index < toastModel.count)
                            toastModel.setProperty(toastItem.index, "hovered", hovered)
                    }
                }

                NumberAnimation on _dropY {
                    from: -10; to: 0
                    duration: stack.theme.reduceMotion ? 0 : 165
                    easing.type: Easing.OutCubic
                    running: !stack.theme.reduceMotion
                }
                NumberAnimation on opacity {
                    from: 0; to: 1
                    duration: stack.theme.reduceMotion ? 0 : 140
                    easing.type: Easing.OutCubic
                    running: !stack.theme.reduceMotion
                }
                NumberAnimation on scale {
                    from: 0.94; to: 1.0
                    duration: stack.theme.reduceMotion ? 0 : 185
                    easing.type: Easing.OutBack
                    easing.overshoot: 1.12
                    running: !stack.theme.reduceMotion
                }

                UiGlassSurface {
                    anchors.fill: parent
                    theme: stack.theme
                    elevated: true
                    highlighted: kind === "error" || kind === "warning"
                    radius: stack.theme.radiusLg
                    blurSource: toastItem.visible ? stack.blurSource : null
                    blurOffsetX: stack.x + toastItem.x
                    blurOffsetY: stack.y + toastItem.y
                    blurLive: toastItem.visible
                }

                // Subtle bottom countdown light filament (pauses while hovered)
                Rectangle {
                    anchors.left: parent.left
                    anchors.bottom: parent.bottom
                    anchors.leftMargin: Math.round(12 * stack.theme.scale)
                    anchors.bottomMargin: 1.5
                    height: 1.5
                    radius: 0.75
                    opacity: toastHover.hovered ? 0.85 : 0.55
                    color: stack.accentFor(kind)
                    property real remainingFrac: 1.0
                    width: Math.max(0, (parent.width - Math.round(24 * stack.theme.scale)) * remainingFrac)
                    NumberAnimation on remainingFrac {
                        id: countdownAnim
                        from: 1.0; to: 0.0
                        duration: Math.max(800, toastItem.durationMs)
                        running: !stack.theme.reduceMotion
                        paused: toastHover.hovered
                    }
                }

                Rectangle {
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    anchors.margins: Math.round(5 * stack.theme.scale)
                    width: Math.round(3 * stack.theme.scale)
                    radius: Math.round(2 * stack.theme.scale)
                    color: stack.accentFor(kind)
                }

                RowLayout {
                    id: row
                    anchors.fill: parent
                    anchors.leftMargin: Math.round(14 * stack.theme.scale)
                    anchors.rightMargin: Math.round(10 * stack.theme.scale)
                    spacing: Math.round(8 * stack.theme.scale)

                    Label {
                        Layout.fillWidth: true
                        text: message
                        color: stack.theme.text
                        font.pixelSize: stack.theme.fontSm
                        wrapMode: Text.WordWrap
                        textFormat: Text.PlainText
                    }
                    UiButton {
                        theme: stack.theme
                        visible: !!toastItem.actionId
                        text: toastItem.actionLabel
                        onClicked: {
                            const key = toastItem.actionId
                            stack.dismiss(toastItem.toastId)
                            stack.controller.triggerToastAction(key)
                        }
                    }
                    UiButton {
                        theme: stack.theme
                        quiet: true
                        text: qsTr("关闭提示")
                        glyph: "close"
                        implicitHeight: Math.round(22 * stack.theme.scale)
                        leftPadding: Math.round(6 * stack.theme.scale)
                        rightPadding: Math.round(6 * stack.theme.scale)
                        onClicked: stack.dismiss(toastId)
                    }
                }
            }
        }
    }
}
