import QtQuick
import QtQuick.Controls

Slider {
    id: control
    required property QtObject theme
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
    property bool _valueOverrideActive: false
    property real _overrideValue: 0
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
    Binding {
        target: control
        property: "value"
        value: control._overrideValue
        when: control._valueOverrideActive
        restoreMode: Binding.RestoreBinding
    }
    HoverHandler { id: hoverPoint }
    ToolTip.visible: (hoverPoint.hovered || pressed) && !readoutHover.hovered && !editingValue && !!ToolTip.text
    ToolTip.delay: hoverFormatter ? 0 : 500
    ToolTip.text: hoverFormatter ? hoverFormatter(pressed ? value : mirrored ? from + to - hoverValue : hoverValue)
        : helpText || (fieldLabel && valueText ? fieldLabel + " · " + valueText : "")
    property real resetValue: from
    readonly property real shownPosition: pointer.pressed && !live && isFinite(pointer.pending)
        ? (mirrored ? 1 - pointer.pending : pointer.pending) : visualPosition
    font.family: theme.uiFont || "Microsoft YaHei UI"
    Accessible.name: fieldLabel

    function uiText(message) {
        return typeof quickTranslation !== "undefined" && quickTranslation ? quickTranslation.text(message) : message
    }

    function editValue(next, snap) {
        let target = Math.min(Math.max(from, to), Math.max(Math.min(from, to), next))
        if (snap && stepSize > 0)
            target = from + Math.round((target - from) / stepSize) * stepSize
        if (Math.abs(target - value) > 1e-10) {
            const wasOverriding = _valueOverrideActive
            _overrideValue = target
            _valueOverrideActive = true
            moved()
            if (!wasOverriding && !pointer.pressed)
                _valueOverrideActive = false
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

    implicitHeight: Math.round((compact ? 24 : 28) * theme.scale)
    hoverEnabled: true
    wheelEnabled: false
    focusPolicy: Qt.StrongFocus
    leftPadding: fieldLabel ? labelText.implicitWidth + (compact ? 7 : 12) : 0
    rightPadding: valueText ? Math.max(readoutMinWidth, readout.implicitWidth + 10) + (compact ? 6 : 10) : 0

    WheelHandler {
        enabled: control.enabled && control.wheelStepEnabled && !control.editingValue
        acceptedModifiers: Qt.ShiftModifier
        onWheel: event => control.handleModifierWheel(event, false)
    }
    WheelHandler {
        enabled: control.enabled && control.wheelStepEnabled && !control.editingValue
        acceptedModifiers: Qt.AltModifier
        onWheel: event => control.handleModifierWheel(event, true)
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
    Rectangle {
        id: readoutBox
        objectName: "uiSliderReadout"
        visible: !!control.valueText && !control.editingValue
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        width: Math.max(control.readoutMinWidth, readout.implicitWidth + 10)
        height: Math.round((control.compact ? 20 : 22) * control.theme.scale)
        radius: 4
        color: readoutHover.hovered && control.enabled && control.editableReadout
            ? (control.theme.dark ? "#1fffffff" : "#12000000") : "transparent"
        border.width: readoutHover.hovered && control.enabled && control.editableReadout ? 1 : 0
        border.color: control.theme.line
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
    Rectangle {
        id: inlineEditor
        objectName: "uiSliderInlineEditor"
        visible: control.editingValue
        z: 6
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        width: Math.max(readoutBox.width, Math.round(56 * control.theme.scale))
        height: Math.round((control.compact ? 22 : 24) * control.theme.scale)
        radius: 4
        color: control.theme.base
        border.width: 1.5
        border.color: control.theme.accent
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
            selectedTextColor: control.theme.accentInk !== undefined ? control.theme.accentInk : "#ffffff"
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
    MouseArea {
        id: pointer
        x: control.leftPadding
        width: control.availableWidth
        height: control.height
        z: 2
        acceptedButtons: Qt.LeftButton
        preventStealing: true
        property bool precise
        property real startX
        property real startPosition
        property real pending: NaN

        function positionFor(x) {
            const radius = control.handle.width / 2
            const distance = Math.max(1, width - 2 * radius)
            if (precise)
                return Math.max(0, Math.min(1, startPosition
                    + (control.mirrored ? -1 : 1) * (x - startX) / distance * .15))
            const position = Math.max(0, Math.min(1, (x - radius) / distance))
            return control.mirrored ? 1 - position : position
        }

        function setPointerPosition(x) {
            pending = positionFor(x)
            if (control.live)
                control.editValue(control.from + pending * (control.to - control.from),
                    control.snapMode === Slider.SnapAlways)
        }

        onPressed: mouse => {
            precise = !!(mouse.modifiers & (Qt.AltModifier | Qt.ShiftModifier))
            startX = mouse.x
            startPosition = control.position
            pending = startPosition
            control._overrideValue = control.value
            control._valueOverrideActive = true
            control.forceActiveFocus(Qt.MouseFocusReason)
            control.pressed = true
            if (!precise)
                setPointerPosition(mouse.x)
        }
        onPositionChanged: mouse => { if (pressed && control.pressed) setPointerPosition(mouse.x) }
        onReleased: {
            if (control.pressed && (!control.live || control.snapMode === Slider.SnapOnRelease))
                control.editValue(control.from + pending * (control.to - control.from),
                    control.snapMode !== Slider.NoSnap)
            pending = NaN
            control.pressed = false
            control._valueOverrideActive = false
        }
        onCanceled: {
            pending = NaN
            control.pressed = false
            control._valueOverrideActive = false
        }
        onDoubleClicked: {
            pending = NaN
            control.reset()
            control.pressed = false
            control._valueOverrideActive = false
        }
    }

    background: Rectangle {
        x: control.leftPadding
        y: control.topPadding + (control.availableHeight - height) / 2
        width: control.availableWidth
        height: Math.round((control.hovered || control.pressed ? 6 : 4) * control.theme.scale)
        radius: height / 2
        color: control.theme.dark ? Qt.rgba(0.18, 0.21, 0.30, 0.85) : Qt.rgba(0.14, 0.17, 0.28, 0.14)
        border.width: 1
        border.color: control.theme.glassBorderSubtle !== undefined ? control.theme.glassBorderSubtle : "transparent"
        Behavior on height {
            enabled: !control.theme.reduceMotion
            NumberAnimation { duration: 90; easing.type: Easing.OutCubic }
        }
        Rectangle {
            width: parent.width * control.shownPosition
            height: parent.height
            radius: parent.radius
            color: control.enabled ? control.theme.accent : control.theme.muted
            opacity: control.enabled ? 1.0 : 0.35
            Rectangle {
                visible: control.enabled && width > 8
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                height: 1
                radius: 0.5
                color: Qt.rgba(1, 1, 1, 0.32)
            }
        }
    }

    handle: Item {
        x: control.leftPadding + control.shownPosition * Math.max(0, control.availableWidth - width)
        y: control.topPadding + (control.availableHeight - height) / 2
        width: Math.round(16 * control.theme.scale)
        height: width

        Rectangle {
            anchors.centerIn: parent
            width: Math.round((control.pressed ? 24 : control.hovered || control.visualFocus ? 21 : 0) * control.theme.scale)
            height: width
            radius: width / 2
            color: control.theme.accent
            opacity: control.enabled ? (control.pressed ? 0.28 : 0.16) : 0
            Behavior on width {
                enabled: !control.theme.reduceMotion
                NumberAnimation { duration: 100; easing.type: Easing.OutCubic }
            }
        }
        // Subtle bead drop shadow
        Rectangle {
            anchors.centerIn: parent
            anchors.verticalCenterOffset: 1
            width: Math.round((control.pressed ? 15 : control.hovered ? 14 : 13) * control.theme.scale)
            height: width
            radius: width / 2
            color: control.theme.glassShadowSoft !== undefined ? control.theme.glassShadowSoft : "#22000000"
        }
        Rectangle {
            anchors.centerIn: parent
            width: Math.round((control.pressed ? 15 : control.hovered ? 14 : 13) * control.theme.scale)
            height: width
            radius: width / 2
            gradient: Gradient {
                GradientStop { position: 0.0; color: control.enabled ? "#ffffff" : control.theme.muted }
                GradientStop { position: 1.0; color: control.enabled ? (control.theme.dark ? "#d9d4f2" : "#eceef6") : control.theme.muted }
            }
            border.width: control.visualFocus ? 2 : 1.5
            border.color: control.enabled ? control.theme.accent : control.theme.line
            opacity: control.enabled ? 1.0 : 0.55
            Behavior on width {
                enabled: !control.theme.reduceMotion
                NumberAnimation { duration: 90; easing.type: Easing.OutCubic }
            }
        }
    }
}
