import QtQuick
import QtQuick.Controls
import QtQuick.Shapes
import VwaTheme

Button {
    id: control
    property QtObject theme: VwaTheme
    property bool onGlass: false
    readonly property bool flatFinish: onGlass || VwaTheme.insideGlass(parent)
    property bool selected: false
    property color selectedTint: "transparent"
    property bool primary: false
    property bool warning: false
    property bool destructive: false
    property bool quiet: false
    property bool borderlessSelected: false
    property bool liquidSelected: false
    property bool leftAligned: false
    property int disclosure: -1   // -1: ordinary action; 0/1: collapsed/expanded.
    // Only familiar operations use a standalone pictogram. text still names
    // the command for focus, tools and assistive technology.
    property string glyph: ""
    // Optional leading vector icon shown alongside text (e.g. sidebar navigation & tabs).
    property string leadingGlyph: ""
    property bool stackedIcon: false
    property int leadingIconSize: 0
    property bool fixedLeadingSize: false
    property real stackedLabelSize: 10.5
    property string detail: ""
    property bool centerDetail: false
    property string trailingGlyph: ""
    property bool navIndicator: false
    property string helpText: ""
    property bool explainTruncation: false

    font.family: theme.uiFont || "Microsoft YaHei UI"
    font.pixelSize: Math.max(12, Math.round(13 * theme.scale))
    font.weight: selected || primary || warning ? Font.DemiBold : Font.Normal
    leftPadding: Math.round(11 * theme.scale)
    rightPadding: leftPadding
    topPadding: Math.round(7 * theme.scale)
    bottomPadding: topPadding
    implicitHeight: Math.max(Math.round(34 * theme.scale), implicitContentHeight + topPadding + bottomPadding)
    focusPolicy: Qt.StrongFocus
    hoverEnabled: true
    Accessible.name: text
    Accessible.description: detail
    ToolTip.visible: (hovered || visualFocus) && !!ToolTip.text
    ToolTip.delay: 500
    ToolTip.text: helpText || (glyph ? text
        : explainTruncation && (label.truncated || sublabel.truncated) ? [text, detail].filter(Boolean).join("\n") : "")
    scale: down && !theme.reduceMotion ? 0.975 : 1.0
    Behavior on scale {
        enabled: !control.theme.reduceMotion
        NumberAnimation {
            duration: control.down ? 65 : 165
            easing.type: control.down ? Easing.OutCubic : Easing.OutBack
            easing.overshoot: 1.18
        }
    }

    background: UiG2Rect {
        id: btnBg
        radius: control.glyph && width === height ? width / 2 : control.theme.radiusMd
        readonly property bool isGlassSurface: !control.flatFinish && !!control.theme.glassEnabled
        readonly property color baseFill: !control.enabled && (control.primary || control.warning) ? (control.theme.disabledBg || control.theme.raised)
            : control.destructive && control.enabled ? Qt.darker(control.theme.error, control.down ? 1.24 : control.hovered ? 1.10 : 1.0)
            : control.warning && control.enabled ? (control.down ? (control.theme.warningPressed || Qt.darker(control.theme.warning, 1.14))
                : control.hovered ? (control.theme.warningHover || Qt.lighter(control.theme.warning, 1.08))
                : (control.theme.warningFill || control.theme.warning))
            : control.primary ? (control.down ? control.theme.accentPressed : control.hovered ? (control.theme.accentHover || control.theme.accent) : control.theme.accent)
            : control.selected && control.liquidSelected ? "transparent"
            : control.selected && control.selectedTint.a > 0 ? Qt.rgba(control.selectedTint.r, control.selectedTint.g, control.selectedTint.b, .22)
            : control.selected ? (isGlassSurface && control.theme.glassSelected !== undefined ? control.theme.glassSelected : control.theme.selected)
            : control.down ? (isGlassSurface && control.theme.glassControlPressed !== undefined ? control.theme.glassControlPressed : control.theme.pressed)
            : control.hovered ? (isGlassSurface && control.theme.glassControlHover !== undefined ? control.theme.glassControlHover : control.theme.hover)
            : control.quiet ? "transparent"
            : (isGlassSurface && control.theme.glassControl !== undefined ? control.theme.glassControl : control.theme.raised)
        fillColor: baseFill
        borderWidth: control.visualFocus ? 2 : control.flatFinish ? 0
            : control.warning && control.enabled ? (control.selected ? 2 : 1)
            : control.primary || control.destructive ? (isGlassSurface ? 1 : 0)
            : (control.selected && control.liquidSelected) ? 0
            : (control.selected && !control.borderlessSelected) || (!control.quiet && !control.selected) ? 1
            : (control.selected && control.borderlessSelected && isGlassSurface ? 1 : 0)
        borderColor: control.visualFocus ? control.theme.accent
            : control.warning && control.enabled ? (control.selected
                ? (control.theme.warningSelectedBorder !== undefined ? control.theme.warningSelectedBorder : VwaTheme.warningSelectedBorder)
                : (control.theme.dark ? Qt.rgba(1, 0.96, 0.80, 0.34) : Qt.rgba(0.48, 0.30, 0.0, 0.32)))
            : control.primary ? (control.theme.dark ? Qt.rgba(1, 1, 1, 0.20) : Qt.rgba(1, 1, 1, 0.28))
            : control.destructive ? Qt.rgba(1, 1, 1, 0.16)
            : control.selected && control.selectedTint.a > 0 ? control.selectedTint
            : control.selected ? (control.borderlessSelected
                ? (control.theme.dark
                    ? (control.theme.prismFrost ? Qt.rgba(1, 1, 1, 0.22) : Qt.rgba(0.68, 0.56, 1.0, 0.28))
                    : Qt.rgba(control.theme.accent.r, control.theme.accent.g, control.theme.accent.b, 0.22))
                : (control.theme.dark && btnBg.isGlassSurface && control.theme.prismFrost
                    ? Qt.rgba(1, 1, 1, 0.22) : control.theme.selectedLine))
            : (control.theme.dark && btnBg.isGlassSurface
                ? Qt.rgba(1, 1, 1, control.hovered ? 0.16 : 0.10)
                : (isGlassSurface && control.theme.glassBorder !== undefined ? control.theme.glassBorder : control.theme.line))
        opacity: control.enabled ? 1 : (control.primary || control.warning ? 0.72 : 0.55)
        Behavior on fillColor {
            enabled: !control.theme.reduceMotion && !control.down
            ColorAnimation { duration: 110 }
        }
        Behavior on borderColor {
            enabled: !control.theme.reduceMotion && !control.down
            ColorAnimation { duration: 120 }
        }
        // Subtle outer soft glow for primary/warning/selected buttons & light-mode glass contact shadow
        UiG2Rect {
            visible: !control.flatFinish && control.enabled && !control.down && (control.primary || control.warning
                || (control.theme.dark && btnBg.isGlassSurface && control.selected && !control.liquidSelected)
                || (!control.theme.dark && !control.quiet && !control.selected && btnBg.isGlassSurface))
            z: -1
            anchors.fill: parent
            anchors.leftMargin: (control.primary || control.warning) ? -1 : 0
            anchors.rightMargin: (control.primary || control.warning) ? -1 : 0
            anchors.topMargin: 1
            anchors.bottomMargin: (control.primary || control.warning) ? -2 : -1
            radius: parent.radius + 1
            fillColor: control.warning
                ? (control.theme.warningGlow !== undefined ? control.theme.warningGlow : Qt.rgba(0.96, 0.72, 0.25, 0.24))
                : control.primary
                ? (control.theme.glassAccentGlow !== undefined ? control.theme.glassAccentGlow : Qt.rgba(control.theme.accent.r, control.theme.accent.g, control.theme.accent.b, 0.18))
                : control.selected
                ? (control.theme.prismFrost ? Qt.rgba(0.48, 0.84, 1.0, 0.10)
                    : Qt.rgba(control.theme.accent.r, control.theme.accent.g, control.theme.accent.b, 0.15))
                : (control.theme.glassShadowSoft !== undefined ? control.theme.glassShadowSoft : "transparent")
            opacity: control.hovered ? 1.0 : 0.72
            Behavior on opacity {
                enabled: !control.theme.reduceMotion
                NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
            }
        }
        // Prism Frost selected glass wash (smooth opacity fade on chip/nav selection)
        UiG2Rect {
            readonly property bool activeWash: control.enabled && control.theme.dark && btnBg.isGlassSurface
                && control.theme.prismFrost && control.selected && !control.liquidSelected
                && !control.primary && !control.warning
            opacity: activeWash ? 1.0 : 0.0
            visible: opacity > 0.01
            Behavior on opacity {
                enabled: !control.theme.reduceMotion
                NumberAnimation { duration: 130; easing.type: Easing.OutCubic }
            }
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, parent.radius - 1)
            fillGradient: LinearGradient {
                x2: btnBg.width
                GradientStop { position: 0.0; color: Qt.rgba(0.74, 0.66, 1.0, 0.11) }
                GradientStop { position: 0.55; color: Qt.rgba(1.0, 1.0, 1.0, 0.07) }
                GradientStop { position: 1.0; color: Qt.rgba(0.42, 0.85, 1.0, 0.10) }
            }
        }
        // Pointer-following subtle glass specular shimmer (zero idle cost: active only while hovered)
        UiG2Rect {
            id: pointerSpecular
            radius: btnBg.radius
            inset: 1
            anchors.fill: parent
            visible: control.enabled && pointerHover.hovered && btnBg.isGlassSurface
                && !control.theme.reduceMotion && !control.down
                && (control.primary || control.selected || !control.quiet)
                && width > 20 && height > 12
            fillGradient: RadialGradient {
                centerX: pointerHover.point.position.x
                centerY: pointerHover.point.position.y
                focalX: centerX
                focalY: centerY
                centerRadius: Math.max(46, Math.min(btnBg.width * 0.65, 120))
                GradientStop {
                    position: 0.0
                    color: control.theme.dark
                        ? Qt.rgba(0.92, 0.96, 1.0, control.primary ? 0.14 : 0.085)
                        : Qt.rgba(1.0, 1.0, 1.0, control.primary ? 0.22 : 0.34)
                }
                GradientStop { position: 1.0; color: "transparent" }
            }
        }
        // Tapered specular top catch-light on Prism Frost selected buttons
        Rectangle {
            readonly property bool activeRim: control.enabled && control.theme.dark && btnBg.isGlassSurface
                && control.theme.prismFrost && control.selected && !control.liquidSelected
                && !control.primary && !control.warning
            opacity: activeRim ? 1.0 : 0.0
            visible: opacity > 0.01
            Behavior on opacity {
                enabled: !control.theme.reduceMotion
                NumberAnimation { duration: 130; easing.type: Easing.OutCubic }
            }
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: Math.max(8, parent.radius)
            anchors.rightMargin: Math.max(8, parent.radius)
            anchors.topMargin: 1
            height: 1.2
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: "transparent" }
                GradientStop { position: 0.25; color: Qt.rgba(0.84, 0.72, 1.0, 0.60) }
                GradientStop { position: 0.55; color: Qt.rgba(1, 1, 1, 0.65) }
                GradientStop { position: 0.82; color: Qt.rgba(0.48, 0.88, 1.0, 0.60) }
                GradientStop { position: 1.0; color: "transparent" }
            }
        }
        // Subtle vertical optical glass sheen
        UiG2Rect {
            visible: control.enabled && !control.down && btnBg.isGlassSurface && !(control.selected && control.liquidSelected) && (control.primary || control.warning || !control.quiet || control.selected || control.hovered)
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, parent.radius - 1)
            fillGradient: LinearGradient {
                y2: btnBg.height
                GradientStop {
                    position: 0.0
                    color: (control.primary || control.warning) ? Qt.rgba(1, 1, 1, control.theme.dark ? 0.18 : 0.24)
                        : (control.theme.glassSheenTop !== undefined ? control.theme.glassSheenTop : "transparent")
                }
                GradientStop { position: 0.52; color: "transparent" }
                GradientStop {
                    position: 1.0
                    color: (control.primary || control.warning) ? Qt.rgba(0, 0, 0, 0.10)
                        : (control.theme.glassSheenBottom !== undefined ? control.theme.glassSheenBottom : "transparent")
                }
            }
        }
        Rectangle {
            visible: control.navIndicator && control.selected
            x: 3
            anchors.verticalCenter: parent.verticalCenter
            width: 3
            height: Math.max(10, parent.height - 16)
            radius: 1.5
            color: control.theme.accent
            Rectangle {
                visible: control.theme.dark && btnBg.isGlassSurface && control.theme.prismFrost
                anchors.fill: parent
                radius: parent.radius
                gradient: Gradient {
                    GradientStop { position: 0.0; color: "#c89eff" }
                    GradientStop { position: 0.55; color: "#6ee2ff" }
                    GradientStop { position: 1.0; color: "#809cff" }
                }
            }
            Rectangle {
                visible: control.theme.dark && btnBg.isGlassSurface && control.theme.prismFrost
                z: -1
                anchors.centerIn: parent
                width: 9; height: parent.height + 6; radius: width / 2
                color: Qt.rgba(0.48, 0.86, 1.0, 0.24)
            }
        }
        // Crisp 1px top specular highlight
        Rectangle {
            visible: !control.flatFinish && control.enabled && !control.down && !(control.selected && control.liquidSelected)
                && !(control.selected && control.theme.dark && btnBg.isGlassSurface && control.theme.prismFrost)
                && (control.primary || control.warning || (!control.quiet && !control.selected) || (control.selected && btnBg.isGlassSurface))
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: Math.min(parent.radius, parent.width / 3)
            anchors.rightMargin: Math.min(parent.radius, parent.width / 3)
            anchors.topMargin: 1
            height: 1
            color: (control.primary || control.warning) ? Qt.rgba(1, 1, 1, 0.36)
                : (control.theme.glassSpecular !== undefined ? control.theme.glassSpecular : (control.theme.highlightTop || "transparent"))
        }
    }
    contentItem: Item {
        readonly property int iconSize: Math.round(18 * control.theme.scale)
        readonly property int leadingSize: Math.round((control.leadingIconSize > 0 ? control.leadingIconSize
            : (control.stackedIcon ? 16 : 15)) * (control.fixedLeadingSize ? 1 : control.theme.scale))
        readonly property int leadingGap: Math.round((control.leadingIconSize >= 17 ? 9 : 6) * control.theme.scale)
        readonly property bool hasLeading: control.glyph.length === 0 && control.leadingGlyph.length > 0
        readonly property int disclosureInset: control.disclosure >= 0 ? Math.round(21 * control.theme.scale) : 0
        readonly property int textLeftInset: disclosureInset + (hasLeading && !control.stackedIcon ? leadingSize + leadingGap : 0)
        readonly property int tail: control.trailingGlyph ? 18 : 0
        readonly property bool centeredLeadingGroup: hasLeading && !control.stackedIcon && !control.leftAligned
            && control.disclosure < 0 && !control.detail && tail === 0
        readonly property int centeredGroupLeft: centeredLeadingGroup
            ? Math.max(0, Math.round((width - Math.min(width, leadingSize + leadingGap + label.implicitWidth)) / 2))
            : disclosureInset
        implicitWidth: control.glyph.length > 0 ? iconSize
            : (hasLeading && control.stackedIcon ? Math.max(leadingSize, label.implicitWidth)
                : Math.max(label.implicitWidth, sublabel.implicitWidth) + textLeftInset + tail)
        implicitHeight: control.glyph.length > 0 ? Math.round(18 * control.theme.scale)
            : (hasLeading && control.stackedIcon ? leadingSize + Math.round(2 * control.theme.scale) + label.implicitHeight
                : Math.max(label.implicitHeight + (control.detail ? sublabel.implicitHeight : 0), hasLeading ? leadingSize : 0))
        readonly property color ink: control.destructive && control.enabled ? (control.theme.dark ? "#201316" : "#ffffff")
            : control.warning && control.enabled
            ? (control.theme.warningInk !== undefined ? control.theme.warningInk : "#1d1404")
            : (control.primary && control.enabled)
            ? (control.theme.accentInk !== undefined ? control.theme.accentInk : (control.theme.dark ? "#141022" : "#ffffff"))
            : control.theme.text
        readonly property color leadingInk: (control.destructive || control.warning) && control.enabled ? ink
            : (control.primary && control.enabled)
            ? (control.theme.accentInk !== undefined ? control.theme.accentInk : (control.theme.dark ? "#141022" : "#ffffff"))
            : control.selected ? control.theme.accent
            : control.hovered ? control.theme.text : control.theme.muted
        opacity: control.enabled ? 1 : 0.45
        Loader {
            id: leadingIcon
            objectName: control.leadingGlyph.length > 0 ? "leadingIcon_" + control.leadingGlyph : ""
            active: parent.hasLeading
            x: (control.stackedIcon ? Math.round((parent.width - width) / 2) : parent.centeredGroupLeft)
                + (control.navIndicator && control.hovered && !control.selected && !control.theme.reduceMotion ? 1.5 : 0)
            Behavior on x {
                enabled: control.navIndicator && !control.theme.reduceMotion
                NumberAnimation { duration: 110; easing.type: Easing.OutCubic }
            }
            y: control.stackedIcon ? Math.round((parent.height - (parent.leadingSize + Math.round(2 * control.theme.scale) + label.implicitHeight)) / 2)
                : Math.round((parent.height - height) / 2)
            width: parent.leadingSize
            height: parent.leadingSize
            sourceComponent: UiGlyph {
                glyph: control.leadingGlyph
                tint: control.contentItem.leadingInk
                active: control.selected || control.primary
            }
        }
        Text {
            id: label
            objectName: "uiButtonLabel"
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: control.stackedIcon && parent.hasLeading ? leadingIcon.bottom : parent.top
            anchors.topMargin: control.stackedIcon && parent.hasLeading ? Math.round(2 * control.theme.scale) : 0
            anchors.bottom: control.stackedIcon && parent.hasLeading ? undefined
                : (control.detail ? sublabel.top : parent.bottom)
            anchors.rightMargin: parent.tail
            anchors.leftMargin: parent.centeredLeadingGroup
                ? (parent.centeredGroupLeft + parent.leadingSize + parent.leadingGap) : parent.textLeftInset
            visible: control.glyph.length === 0
            text: control.text
            font.family: control.font.family
            font.pixelSize: control.stackedIcon && parent.hasLeading ? control.stackedLabelSize : control.font.pixelSize
            font.weight: control.font.weight
            color: parent.ink
            horizontalAlignment: control.stackedIcon && parent.hasLeading ? Text.AlignHCenter
                : (control.leftAligned || parent.centeredLeadingGroup ? Text.AlignLeft : Text.AlignHCenter)
            verticalAlignment: control.detail ? Text.AlignBottom : Text.AlignVCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }
        Text {
            id: sublabel
            anchors.left: label.left
            anchors.right: label.right
            anchors.bottom: parent.bottom
            anchors.bottomMargin: control.centerDetail && visible
                ? Math.max(0, (parent.height - label.implicitHeight - implicitHeight) / 2) : 0
            text: control.detail
            visible: !!text
            font.family: control.font.family
            font.pixelSize: 11
            color: control.theme.muted
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }
        Loader {
            active: parent.tail > 0
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            width: 14
            height: 14
            sourceComponent: UiGlyph {
                glyph: control.trailingGlyph
                tint: (control.primary || control.warning || control.destructive) && control.enabled
                    ? control.contentItem.ink : control.theme.muted
            }
        }
        Loader {
            anchors.centerIn: parent
            width: parent.implicitWidth
            height: parent.implicitHeight
            active: control.glyph.length > 0
            sourceComponent: UiGlyph {
                glyph: control.glyph
                tint: control.contentItem.ink
                active: control.selected || control.primary
            }
        }
        Loader {
            objectName: control.disclosure >= 0 ? "disclosureIndicator" : ""
            active: control.disclosure >= 0
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            width: Math.round(14 * control.theme.scale)
            height: width
            rotation: control.disclosure === 1 ? 90 : 0
            Behavior on rotation {
                enabled: !control.theme.reduceMotion
                NumberAnimation { duration: 100; easing.type: Easing.OutCubic }
            }
            sourceComponent: UiGlyph { glyph: "chevron"; tint: control.theme.muted }
        }
    }
    HoverHandler {
        id: pointerHover
        enabled: control.enabled
        cursorShape: Qt.PointingHandCursor
    }
}
