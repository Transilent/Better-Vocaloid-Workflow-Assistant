import QtQuick
import "core"
import QtQuick.Controls
import VwaControls as Styled
import VwaTheme

Control {
    id: control
    enum SnapMode { NoSnap, SnapAlways, SnapOnRelease }
    property QtObject theme: VwaTheme
    property alias from: slider.from
    property alias to: slider.to
    property alias value: slider.value
    property real stepSize: 0
    property alias snapMode: slider.snapMode
    property alias live: slider.live
    property alias orientation: slider.orientation
    property alias touchDragThreshold: slider.touchDragThreshold
    property alias pressed: slider.pressed
    property alias handle: slider.handle
    readonly property real position: slider.position
    readonly property real visualPosition: slider.visualPosition
    readonly property bool horizontal: slider.horizontal
    readonly property bool vertical: slider.vertical
    signal moved()
    function valueAt(position) { return slider.valueAt(position) }
    function increase() { slider.increase() }
    function decrease() { slider.decrease() }
    property bool compact: false
    property string fieldLabel: ""
    property string valueText: ""
    property string helpText: ""
    property var hoverFormatter: null
    property bool editableReadout: !!valueText
    property bool wheelStepEnabled: true
    property real inputScale: 0
    property int inputDecimals: -1
    property int readoutMinWidth: 0
    property var inputFormatter: null
    property var inputParser: null
    property bool editingValue: false
    readonly property real effectiveScale: inputScale > 0
        ? inputScale
        : (Math.abs(from) <= 1.0001 && Math.abs(to) <= 1.0001 && from < to && valueText.trim().endsWith("%") ? 100 : 1)
    readonly property int effectiveDecimals: {
        if (inputDecimals >= 0) return inputDecimals
        const base = (stepSize > 0 ? stepSize : Math.abs(to - from) / 100) * effectiveScale
        if (base >= 1) return 0
        if (base >= 0.1) return 1
        return 2
    }
    readonly property real hoverValue: from + (to - from) * Math.max(0, Math.min(1,
        (hoverPoint.point.position.x - leftPadding - handle.width / 2) / Math.max(1, availableWidth - handle.width)))
    HoverHandler { id: hoverPoint }
    ToolTip.visible: (hoverPoint.hovered || pressed) && !readoutHover.hovered && !editingValue && !!ToolTip.text
    ToolTip.delay: hoverFormatter ? 0 : 500
    ToolTip.text: hoverFormatter ? hoverFormatter(pressed ? value : mirrored ? from + to - hoverValue : hoverValue)
        : helpText || (fieldLabel && valueText ? fieldLabel + " · " + valueText : "")
    property real resetValue: from
    readonly property real shownPosition: slider.displayVisualPosition
    font.family: theme.uiFont || "Microsoft YaHei UI"
    Accessible.name: fieldLabel

    property bool _applyingEdit: false
    property real _pendingEditValue: 0

    Binding {
        target: slider
        property: "value"
        value: control._pendingEditValue
        when: control._applyingEdit
        restoreMode: Binding.RestoreBinding
    }

    function uiText(message) {
        if (typeof quickTranslation !== "undefined" && quickTranslation)
            return quickTranslation.text(message)
        return VwaTheme.t(message)
    }

    function editValue(next, snap) {
        let target = Math.min(Math.max(from, to), Math.max(Math.min(from, to), next))
        if (snap && stepSize > 0)
            target = from + Math.round((target - from) / stepSize) * stepSize
        if (Math.abs(target - value) > 1e-10) {
            // Declarative Qt 6 Binding with RestoreBinding writes through without breaking external bindings.
            _pendingEditValue = target
            _applyingEdit = true
            moved()
            _applyingEdit = false
        }
    }

    function formatEditValue(val) {
        if (typeof inputFormatter === "function")
            return String(inputFormatter(val))
        const scaled = val * effectiveScale
        return Number(scaled).toFixed(effectiveDecimals)
    }

    function parseEditText(raw) {
        const text = String(raw || "").trim().replace(/\u2212/g, "-")
        if (!text) return NaN
        if (typeof inputParser === "function")
            return Number(inputParser(text))
        const stripped = text.replace(/\s*(?:%|dB|ms|Hz|VEL|: ?1|¢|s|半音|音分|秒)\s*$/i, "").replace(/^\+/, "")
        if (!/^-?(?:\d+\.?\d*|\.\d+)$/.test(stripped))
            return NaN
        const parsed = Number(stripped)
        return isFinite(parsed) ? parsed / effectiveScale : NaN
    }

    function beginEdit() {
        if (!enabled || !editableReadout || editingValue)
            return
        editingValue = true
        inlineInput.text = formatEditValue(value)
        inlineInput.forceActiveFocus(Qt.MouseFocusReason)
        inlineInput.selectAll()
    }

    function commitEdit(closeEditor) {
        if (!editingValue)
            return
        const parsed = parseEditText(inlineInput.text)
        if (isFinite(parsed))
            editValue(parsed, effectiveDecimals === 0 || snapMode === Slider.SnapAlways)
        if (closeEditor) {
            editingValue = false
        } else {
            inlineInput.text = formatEditValue(value)
            inlineInput.selectAll()
        }
    }

    function cancelEdit() {
        if (!editingValue)
            return
        editingValue = false
        control.forceActiveFocus(Qt.OtherFocusReason)
    }

    function stepBy(direction, fine) {
        const span = Math.abs(to - from)
        const base = stepSize > 0 ? stepSize : span / 100
        let delta = fine
            ? (stepSize > 0 && effectiveDecimals === 0 ? base : Math.max(span / 500, base * 0.2))
            : base
        if (to < from) delta = -delta
        editValue(value + direction * delta, !fine && stepSize > 0)
    }

    function handleModifierWheel(event, fine) {
        const dy = event.angleDelta.y
        const dx = event.angleDelta.x
        const delta = Math.abs(dy) >= Math.abs(dx) ? dy : dx
        if (delta === 0) {
            event.accepted = false
            return
        }
        stepBy(delta > 0 ? 1 : -1, fine)
        event.accepted = true
    }

    function reset() { editValue(resetValue, true) }

    onEnabledChanged: if (!enabled && editingValue) editingValue = false

    implicitWidth: Math.round(140 * theme.scale) + leftPadding + rightPadding
    implicitHeight: Math.round((compact ? 24 : 28) * theme.scale)
    hoverEnabled: true
    wheelEnabled: false
    focusPolicy: Qt.StrongFocus
    leftPadding: fieldLabel ? labelText.implicitWidth + (compact ? 7 : 12) : 0
    rightPadding: valueText ? Math.max(readoutMinWidth, readout.implicitWidth + 10) + (compact ? 6 : 10) : 0

    WheelHandler {
        enabled: control.enabled && control.wheelStepEnabled && !control.editingValue
        acceptedModifiers: Qt.KeyboardModifierMask
        onWheel: event => {
            if (!(event.modifiers & (Qt.ShiftModifier | Qt.AltModifier))) {
                event.accepted = false
                return
            }
            control.handleModifierWheel(event, !!(event.modifiers & Qt.AltModifier))
        }
    }
    Keys.forwardTo: [slider]
    contentItem: Item {
        Styled.Slider {
            id: slider
            anchors.fill: parent
            stepSize: control.stepSize
            font: control.font
            wheelEnabled: false
            onMoved: control.moved()
            Timer { id: resetTapWindow; interval: Qt.styleHints.mouseDoubleClickInterval }
            TapHandler {
                acceptedButtons: Qt.LeftButton
                property point previousTap
                onTapped: eventPoint => {
                    const position = eventPoint.scenePosition
                    const distance = Qt.styleHints.mouseDoubleClickDistance
                    if (resetTapWindow.running && Math.abs(position.x - previousTap.x) <= distance
                            && Math.abs(position.y - previousTap.y) <= distance) {
                        resetTapWindow.stop()
                        // The native slider finishes its release after pointer handlers.
                        Qt.callLater(control.reset)
                    } else {
                        previousTap = position
                        resetTapWindow.restart()
                    }
                }
            }
        }
        MouseArea {
            id: precisionArea
            objectName: "sliderPrecisionArea"
            anchors.fill: parent
            z: 5
            enabled: control.enabled && !control.editingValue
            acceptedButtons: Qt.LeftButton
            preventStealing: true
            property real startX: 0
            property real startY: 0
            property real startValue: 0
            property real pendingValue: control.value
            property bool fineActive: false

            onPressed: function(mouse) {
                if (!(mouse.modifiers & (Qt.ShiftModifier | Qt.AltModifier))) {
                    fineActive = false
                    mouse.accepted = false
                    return
                }
                fineActive = true
                startX = mouse.x
                startY = mouse.y
                startValue = control.value
                pendingValue = control.value
                slider.previewPosition = NaN
                slider.pressed = true
                mouse.accepted = true
            }
            onPositionChanged: function(mouse) {
                if (!fineActive || !pressed)
                    return
                const distance = control.horizontal ? (mouse.x - startX) : (startY - mouse.y)
                const length = control.horizontal ? (slider.availableWidth - slider.handle.width)
                    : (slider.availableHeight - slider.handle.height)
                const direction = control.horizontal && control.mirrored ? -1 : 1
                pendingValue = startValue
                    + direction * distance / Math.max(1, length) * (control.to - control.from) * 0.15
                if (control.live)
                    control.editValue(pendingValue, control.snapMode === Slider.SnapAlways)
                else
                    slider.previewPosition = (pendingValue - control.from) / (control.to - control.from)
            }
            onReleased: {
                if (!fineActive)
                    return
                fineActive = false
                if (!control.live || control.snapMode === Slider.SnapOnRelease)
                    control.editValue(pendingValue, control.snapMode !== Slider.NoSnap)
                slider.previewPosition = NaN
                slider.pressed = false
            }
            onCanceled: {
                if (!fineActive)
                    return
                fineActive = false
                slider.previewPosition = NaN
                slider.pressed = false
            }
        }
    }

    Text {
        id: labelText
        visible: !!text
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        text: control.fieldLabel
        font.family: control.font.family
        font.pixelSize: 13
        color: control.theme.text
        MouseArea { anchors.fill: parent; onDoubleClicked: control.reset() }
    }
    UiG2Rect {
        id: readoutBox
        objectName: "uiSliderReadout"
        visible: !!control.valueText && !control.editingValue
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        width: Math.max(control.readoutMinWidth, readout.implicitWidth + 10)
        height: Math.round((control.compact ? 20 : 22) * control.theme.scale)
        radius: control.theme.radiusSm
        fillColor: readoutHover.hovered && control.enabled && control.editableReadout
            ? (control.theme.readoutHoverBg !== undefined ? control.theme.readoutHoverBg : VwaTheme.readoutHoverBg)
            : "transparent"
        borderWidth: readoutHover.hovered && control.enabled && control.editableReadout ? 1 : 0
        borderColor: control.theme.line
        HoverHandler {
            id: readoutHover
            enabled: control.enabled && control.editableReadout
            cursorShape: Qt.IBeamCursor
        }
        ToolTip.visible: readoutHover.hovered && control.enabled && control.editableReadout
        ToolTip.delay: 450
        ToolTip.text: control.uiText("点击输入数值 · 按住 Shift/Alt 滚轮微调")
        MouseArea {
            anchors.fill: parent
            enabled: control.enabled && control.editableReadout
            acceptedButtons: Qt.LeftButton
            cursorShape: Qt.IBeamCursor
            onClicked: control.beginEdit()
        }
        Text {
            id: readout
            anchors.right: parent.right
            anchors.rightMargin: 5
            anchors.verticalCenter: parent.verticalCenter
            text: control.valueText
            font.family: control.theme.monoFont || "Consolas"
            font.pixelSize: 12
            color: readoutHover.hovered && control.enabled && control.editableReadout
                ? control.theme.text : control.theme.muted
        }
    }
    UiG2Rect {
        id: inlineEditor
        objectName: "uiSliderInlineEditor"
        visible: control.editingValue
        z: 6
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        width: Math.max(readoutBox.width, Math.round(56 * control.theme.scale))
        height: Math.round((control.compact ? 22 : 24) * control.theme.scale)
        radius: control.theme.radiusSm
        fillColor: control.theme.base
        borderWidth: 1.5
        borderColor: control.theme.accent
        TextInput {
            id: inlineInput
            objectName: "uiSliderInlineInput"
            anchors.fill: parent
            anchors.leftMargin: 5
            anchors.rightMargin: 5
            verticalAlignment: TextInput.AlignVCenter
            horizontalAlignment: TextInput.AlignRight
            selectByMouse: true
            clip: true
            color: control.theme.text
            selectionColor: control.theme.accent
            selectedTextColor: control.theme.accentInk !== undefined ? control.theme.accentInk : VwaTheme.accentInk
            font.family: control.theme.monoFont || "Consolas"
            font.pixelSize: 12
            onAccepted: control.commitEdit(true)
            onActiveFocusChanged: if (!activeFocus && control.editingValue) control.commitEdit(true)
            Keys.onPressed: event => {
                if (event.key === Qt.Key_Escape) {
                    control.cancelEdit()
                    event.accepted = true
                } else if (event.key === Qt.Key_Up || event.key === Qt.Key_Down) {
                    control.stepBy(event.key === Qt.Key_Up ? 1 : -1, !!(event.modifiers & (Qt.ShiftModifier | Qt.AltModifier)))
                    inlineInput.text = control.formatEditValue(control.value)
                    inlineInput.selectAll()
                    event.accepted = true
                }
            }
        }
    }
}
