pragma Singleton

import QtQuick

QtObject {
    property int activeModalCount: 0
    readonly property bool hasActiveModal: activeModalCount > 0
    property int activePageModalCount: 0
    readonly property bool hasPageScopedModal: activePageModalCount > 0
    property var _activeModals: []
    property int activeOverlayCount: 0
    readonly property bool hasActiveOverlay: activeOverlayCount > 0
    property var _activeOverlays: []
    property var _drawers: []
    // Reserve the widest sheet through its exit animation. Width bindings
    // follow window and scale changes without accumulating pixel deltas.
    readonly property real activeDrawerWidth: _drawers.reduce(
        (width, sheet) => sheet ? Math.max(width, sheet.width) : width, 0)

    function registerDrawer(sheet) {
        if (sheet && !_drawers.includes(sheet))
            _drawers = _drawers.concat([sheet])
    }

    function unregisterDrawer(sheet) {
        _drawers = _drawers.filter(item => item && item !== sheet)
    }

    // Follow visual parents so reparented docks inherit the island's finish.
    function insideGlass(item) {
        const owners = activeModalCount || activeOverlayCount
            ? _activeModals.concat(_activeOverlays) : []
        for (let node = item; node; node = node.parent) {
            if (node.glassHost === true || node.isGlassTier === true
                    || owners.some(owner => owner && owner.contentItem === node))
                return true
        }
        return false
    }

    function matteMenu(host) {
        return hasActiveModal || hasActiveOverlay || insideGlass(host)
    }

    property Item shellDockSlot: null
    property Item activeBottomDock: null
    property var _bottomDocks: []
    property real shellDockOccupiedHeight: 0
    signal closePageModalsRequested()

    function _syncModalCounts() {
        activeModalCount = _activeModals.length
        activePageModalCount = _activeModals.filter(m => m && m.pageScoped === true).length
    }

    function registerModal(owner) {
        if (owner && !_activeModals.includes(owner)) {
            _activeModals.push(owner)
            _syncModalCounts()
        }
    }

    function unregisterModal(owner) {
        const index = _activeModals.indexOf(owner)
        if (index >= 0) {
            _activeModals.splice(index, 1)
            _syncModalCounts()
        }
    }

    function registerOverlay(owner) {
        if (owner && !_activeOverlays.includes(owner)) {
            _activeOverlays.push(owner)
            activeOverlayCount = _activeOverlays.length
        }
    }

    function unregisterOverlay(owner) {
        const index = _activeOverlays.indexOf(owner)
        if (index >= 0) {
            _activeOverlays.splice(index, 1)
            activeOverlayCount = _activeOverlays.length
        }
    }

    function _syncActiveBottomDock() {
        let picked = null
        for (let i = _bottomDocks.length - 1; i >= 0; --i) {
            const candidate = _bottomDocks[i]
            if (candidate) {
                picked = candidate
                break
            }
        }
        activeBottomDock = picked
    }

    function registerBottomDock(dock) {
        if (!dock) return
        const index = _bottomDocks.indexOf(dock)
        if (index >= 0) _bottomDocks.splice(index, 1)
        _bottomDocks.push(dock)
        _syncActiveBottomDock()
    }

    function unregisterBottomDock(dock) {
        const index = _bottomDocks.indexOf(dock)
        if (index >= 0) {
            _bottomDocks.splice(index, 1)
            _syncActiveBottomDock()
        }
    }

    property bool dark: true
    property real scale: 1
    property bool reduceMotion: false
    property bool showArtwork: false
    property string materialMode: "auto"
    property string accentPalette: "prism_frost"
    property bool hardwareEffects: true
    property var translator: null
    property Item backdropSource: null
    readonly property bool prismFrost: accentPalette !== "iris"

    // Canonical QML i18n helper (falls back cleanly in standalone component tests).
    function t(message) {
        if (!message) return ""
        if (translator && typeof translator.text === "function")
            return translator.text(message)
        return String(message)
    }

    // A+B Fusion: Studio Slate architecture (70% A) + restrained frosted glass controls/overlays (30% B)
    readonly property bool glassEnabled: materialMode !== "solid"
    readonly property bool richGlass: materialMode === "glass"
    readonly property bool backdropBlurEnabled: glassEnabled && hardwareEffects && !reduceMotion
    readonly property real glassStrength: materialMode === "glass" ? 1.0 : (materialMode === "auto" ? 0.72 : 0.0)

    readonly property color pageBackground: showArtwork ? "transparent" : bgBase
    readonly property int panelMotionMs: reduceMotion ? 0 : 140

    // Core Studio Surface Ladder (A: Obsidian Dark / Porcelain Light)
    readonly property color bgBase: dark ? "#0e1015" : "#f5f6fa"
    readonly property color base: bgBase
    readonly property color bgSurface: dark ? "#171a23" : "#ffffff"
    readonly property color surface: bgSurface
    readonly property color bgRaised: dark ? "#202432" : "#ffffff"
    readonly property color raised: bgRaised
    readonly property color sidebar: dark ? "#12151d" : "#eef0f6"

    // Typography & Line Hierarchy
    readonly property color text: dark ? "#f3f4f9" : "#16181f"
    readonly property color muted: dark ? "#9499b0" : "#64697a"
    readonly property color line: dark ? "#2b3040" : "#d9dde8"
    readonly property color lineSubtle: dark ? "#212533" : "#e7eaf2"
    readonly property color highlightTop: dark ? "#22ffffff" : "#d8ffffff"
    readonly property color disabledBg: dark ? "#212430" : "#dde1ec"

    // Brand Accent (Prism Frost default / Classic Studio Iris-Violet)
    readonly property color accent: prismFrost
        ? (dark ? "#74d8ff" : "#0369a1")
        : (dark ? "#a78bfa" : "#6344d4")
    readonly property color accentDeep: prismFrost
        ? (dark ? "#4ebeed" : "#075985")
        : (dark ? "#8c6cf2" : "#5133bf")
    readonly property color accentHover: prismFrost
        ? (dark ? "#96e3ff" : "#025b8c")
        : (dark ? "#bca6ff" : "#5335c2")
    readonly property color accentInk: prismFrost
        ? (dark ? "#081420" : "#ffffff")
        : (dark ? "#110d1f" : "#ffffff")
    readonly property color accentPressed: prismFrost
        ? (dark ? "#3fb2e3" : "#0c4a6e")
        : (dark ? "#8e6ef0" : "#4328a6")
    readonly property color selected: prismFrost
        ? (dark ? "#1c2638" : "#e0f2fe")
        : (dark ? "#241f3a" : "#efeafd")
    readonly property color selectedLine: prismFrost
        ? (dark ? Qt.rgba(1, 1, 1, 0.22) : "#38a3d8")
        : (dark ? "#6b56a8" : "#9982e6")
    readonly property color hover: dark ? "#242938" : "#e8ebf4"
    readonly property color pressed: dark ? "#2c3144" : "#dce0ed"

    // Prism rim & atmospheric radial glow tokens
    readonly property color rimPrismStart: prismFrost ? "#d2a2ff" : "#c4a8ff"
    readonly property color rimPrismMid: prismFrost ? "#7ce4ff" : "#9ab8ff"
    readonly property color rimPrismEnd: prismFrost ? "#8fa2ff" : "#8e7ef7"
    readonly property color skylineStart: prismFrost ? "#e6a8f8" : "#c8a8ff"
    readonly property color skylineMidA: prismFrost ? "#7ae4ff" : "#9b84f7"
    readonly property color skylineMidB: prismFrost ? "#72b4ff" : "#9b84f7"
    readonly property color skylineEnd: prismFrost ? "#8392ff" : "#7698f8"
    readonly property color ambientGlowA: prismFrost
        ? Qt.rgba(0.56, 0.42, 0.96, 1.0)
        : Qt.rgba(0.47, 0.34, 0.94, 1.0)
    readonly property color ambientGlowB: prismFrost
        ? Qt.rgba(0.24, 0.78, 0.96, 1.0)
        : Qt.rgba(0.20, 0.58, 0.94, 1.0)
    readonly property color ambientGlowC: prismFrost
        ? Qt.rgba(0.48, 0.50, 0.96, 1.0)
        : Qt.rgba(0.42, 0.30, 0.88, 1.0)

    // Glass Optical Tokens (Luminous translucent glass that lets ambient light breathe through)
    readonly property color glassSurface: glassEnabled
        ? (dark ? Qt.rgba(0.19, 0.22, 0.30, richGlass ? 0.36 : 0.50)
                : Qt.rgba(1, 1, 1, richGlass ? 0.62 : 0.78))
        : bgSurface
    readonly property color glassElevated: glassEnabled
        ? (dark ? Qt.rgba(0.15, 0.18, 0.26, richGlass ? 0.68 : 0.80)
                : Qt.rgba(1, 1, 1, richGlass ? 0.78 : 0.90))
        : bgRaised
    readonly property color glassChrome: glassEnabled
        ? (dark ? Qt.rgba(0.13, 0.16, 0.22, richGlass ? 0.52 : 0.68)
                : Qt.rgba(0.98, 0.985, 1.0, richGlass ? 0.66 : 0.82))
        : bgSurface
    readonly property color glassSidebar: glassEnabled
        ? (dark ? Qt.rgba(0.11, 0.13, 0.19, richGlass ? 0.54 : 0.70)
                : Qt.rgba(0.96, 0.97, 0.99, richGlass ? 0.66 : 0.82))
        : sidebar
    readonly property color glassControl: glassEnabled
        ? (dark ? Qt.rgba(1.0, 1.0, 1.0, richGlass ? 0.058 : 0.062)
                : Qt.rgba(1, 1, 1, richGlass ? 0.74 : 0.88))
        : bgRaised
    readonly property color glassControlHover: glassEnabled
        ? (dark ? Qt.rgba(1.0, 1.0, 1.0, richGlass ? 0.115 : 0.11)
                : Qt.rgba(1, 1, 1, 0.96))
        : hover
    readonly property color glassControlPressed: glassEnabled
        ? (dark ? Qt.rgba(0.08, 0.10, 0.15, 0.58)
                : Qt.rgba(0.92, 0.94, 0.98, 0.94))
        : pressed
    readonly property color glassPill: glassEnabled
        ? (dark ? Qt.rgba(0.22, 0.25, 0.35, richGlass ? 0.38 : 0.48)
                : Qt.rgba(1, 1, 1, richGlass ? 0.64 : 0.78))
        : bgRaised
    readonly property color glassSelected: glassEnabled
        ? (dark ? (prismFrost ? Qt.rgba(1.0, 1.0, 1.0, 0.105)
                              : Qt.rgba(0.58, 0.46, 0.96, richGlass ? 0.24 : 0.19))
                : (prismFrost ? Qt.rgba(0.06, 0.56, 0.88, richGlass ? 0.14 : 0.11)
                              : Qt.rgba(0.39, 0.27, 0.83, richGlass ? 0.14 : 0.11)))
        : selected
    readonly property color glassBorder: glassEnabled
        ? (dark ? Qt.rgba(1, 1, 1, richGlass ? 0.11 : 0.085)
                : Qt.rgba(0.12, 0.15, 0.28, 0.085))
        : line
    readonly property color glassBorderSubtle: glassEnabled
        ? (dark ? Qt.rgba(1, 1, 1, 0.055) : Qt.rgba(0.12, 0.15, 0.28, 0.055))
        : lineSubtle
    readonly property color glassDivider: glassEnabled
        ? (dark ? Qt.rgba(1, 1, 1, 0.052) : Qt.rgba(0.12, 0.15, 0.28, 0.065))
        : lineSubtle
    readonly property color glassSpecular: dark
        ? Qt.rgba(1, 1, 1, glassEnabled ? (richGlass ? 0.22 : 0.16) : 0.10)
        : Qt.rgba(1, 1, 1, glassEnabled ? 0.95 : 0.75)
    readonly property color glassSheenTop: glassEnabled
        ? (dark ? Qt.rgba(1, 1, 1, richGlass ? 0.042 : 0.028) : Qt.rgba(1, 1, 1, 0.42))
        : "transparent"
    readonly property color glassSheenBottom: glassEnabled
        ? (dark ? "transparent" : Qt.rgba(0.55, 0.58, 0.74, 0.015))
        : "transparent"
    readonly property color glassShadow: dark ? Qt.rgba(0, 0, 0, 0.42) : Qt.rgba(0.10, 0.13, 0.24, 0.085)
    readonly property color glassShadowSoft: dark ? Qt.rgba(0, 0, 0, 0.22) : Qt.rgba(0.10, 0.13, 0.24, 0.05)
    readonly property color glassAccentGlow: Qt.rgba(accent.r, accent.g, accent.b, dark ? 0.22 : 0.16)

    // Layer 1 Clear Frosted Surface Ladder (luminous cool-slate glass in dark mode)
    readonly property color surfaceRecessed: dark
        ? Qt.rgba(0.095, 0.112, 0.158, glassEnabled ? 0.54 : 0.88)
        : Qt.rgba(0.08, 0.11, 0.22, glassEnabled ? 0.04 : 0.055)
    readonly property color surfaceCard: glassEnabled
        ? (dark ? Qt.rgba(0.160, 0.184, 0.246, richGlass ? 0.54 : 0.58)
                : Qt.rgba(1.0, 1.0, 1.0, richGlass ? 0.84 : 0.92))
        : bgSurface
    readonly property color surfaceElevated: glassEnabled
        ? (dark ? Qt.rgba(0.175, 0.200, 0.266, richGlass ? 0.72 : 0.78)
                : Qt.rgba(1.0, 1.0, 1.0, richGlass ? 0.92 : 0.96))
        : bgRaised
    readonly property color surfaceBorder: dark
        ? Qt.rgba(1, 1, 1, glassEnabled ? 0.14 : 0.10)
        : Qt.rgba(0.10, 0.13, 0.25, glassEnabled ? 0.09 : 0.12)
    readonly property color surfaceBorderSubtle: dark
        ? Qt.rgba(1, 1, 1, glassEnabled ? 0.11 : 0.07)
        : Qt.rgba(0.10, 0.13, 0.25, glassEnabled ? 0.06 : 0.08)

    // Unified Liquid Glass Optical Tokens (shared light direction & refraction profile)
    readonly property point glassLightDir: Qt.point(-0.52, -0.85)
    readonly property real glassLensHeight: richGlass ? 8.2 : 6.6
    readonly property real glassLensAmplitude: richGlass ? 5.2 : 3.8
    readonly property real glassChromaStrength: richGlass ? 0.56 : 0.40
    readonly property real glassRimStrength: dark
        ? (richGlass ? 0.54 : 0.42)
        : (richGlass ? 0.90 : 0.78)
    readonly property real glassSurfaceVibrancy: dark
        ? (richGlass ? 1.45 : 1.35)
        : (richGlass ? 1.18 : 1.10)
    readonly property real glassSurfaceLensHeight: richGlass ? 14.0 : 10.5
    readonly property real glassSurfaceLensAmplitude: richGlass ? 6.5 : 4.2

    // Semantic & DAW Track Palette
    readonly property color success: dark ? "#4fd195" : "#15804f"
    readonly property color error: dark ? "#f87171" : "#c92a3b"
    readonly property color warning: dark ? "#f5b841" : "#b86509"
    readonly property color warningFill: dark ? "#f5b841" : "#f5c43d"
    readonly property color warningHover: dark ? "#f8c75e" : "#ebb524"
    readonly property color warningPressed: dark ? "#dfa12a" : "#d9a216"
    readonly property color warningInk: "#1d1404"
    readonly property color warningGlow: dark ? Qt.rgba(0.96, 0.72, 0.25, 0.26) : Qt.rgba(0.92, 0.68, 0.12, 0.24)
    readonly property color attention: warning
    readonly property color muteTone: warning
    readonly property color soloTone: dark ? "#f7d44c" : "#c48b06"
    readonly property color progressBlue: dark ? "#60a5fa" : "#246bb0"
    readonly property color segmentTrack: glassEnabled
        ? (dark ? Qt.rgba(0.06, 0.07, 0.10, 0.62) : Qt.rgba(0.12, 0.15, 0.26, 0.065))
        : (dark ? "#13151c" : "#e5e8f0")
    readonly property color segmentThumb: glassEnabled
        ? (dark ? Qt.rgba(0.22, 0.25, 0.34, 0.88) : Qt.rgba(1, 1, 1, 0.96))
        : (dark ? "#2b2f3d" : "#ffffff")
    readonly property color accompaniment: dark ? "#6d99cc" : "#3b6ea5"
    readonly property color leadVocal: accent
    readonly property color harmony: prismFrost
        ? (dark ? "#b38bfa" : "#6b46c1")
        : (dark ? "#4cc9b0" : "#168f78")
    readonly property color pitchHarmonyProtected: dark ? "#38bdf8" : "#0369a1"
    readonly property color warmGold: dark ? "#f5c982" : "#b8741e"
    readonly property color pianoWhite: dark ? "#323643" : "#ffffff"
    readonly property color pianoBlack: dark ? "#1d2029" : "#dbe0ec"
    readonly property color pitchWhite: bgBase
    readonly property color pitchBlack: dark ? "#151821" : "#eceef5"
    readonly property color gridBar: dark ? "#454c63" : "#aeb6cb"
    readonly property color gridBeat: dark ? "#2b3040" : "#cdd2e0"
    readonly property color gridSub: dark ? "#202431" : "#e1e5ef"

    // Menu, Popup, Overlay & Control Tokens
    readonly property color menuBg: dark ? "#1a1e2a" : "#ffffff"
    readonly property color menuButtonBg: dark ? "#232838" : "#f5f6fa"
    readonly property color menuSurface: dark ? Qt.rgba(0.105, 0.122, 0.169, 0.98) : Qt.rgba(1.0, 1.0, 1.0, 0.99)
    readonly property color menuBorder: dark ? "#38405a" : "#cfd5e4"
    readonly property color menuHighlight: dark ? "#2d3348" : selected
    readonly property color menuHighlightText: dark ? "#ffffff" : accentDeep
    readonly property color menuHighlightBorder: Qt.rgba(accent.r, accent.g, accent.b, dark ? 0.35 : 0.28)
    readonly property color menuShadow: dark ? Qt.rgba(0, 0, 0, 0.56) : Qt.rgba(0.10, 0.13, 0.24, 0.14)
    readonly property color menuSeparator: dark ? "#2f3548" : "#d9dde8"
    readonly property color modalScrim: dark ? "#7606080e" : "#3c121626"
    readonly property color dropScrim: dark ? "#990e1016" : "#99e4e7ef"
    readonly property color progressTrack: dark ? "#242838" : "#cbd0de"
    readonly property color regionInk: "#ffffff"
    readonly property color pitchHalo: dark ? "#103333" : "#f5fffc"
    readonly property color numericFill: glassEnabled ? glassControl : bgRaised
    readonly property int numericHeight: Math.round(32 * scale)
    readonly property color readoutHoverBg: dark ? "#1fffffff" : "#12000000"
    readonly property color warningSelectedBorder: dark ? "#fff3c4" : "#8a5a00"
    readonly property color controlThumb: dark ? "#eef0f8" : "#ffffff"

    // Timeline Pitch Curve & EQ Spectrum Tokens
    readonly property color curveReference: dark ? "#ead59d" : "#896424"
    readonly property color curveOriginal: dark ? "#b9bfd1" : "#666d80"
    readonly property color curveCurrent: accent
    readonly property color curveDrawn: prismFrost
        ? (dark ? "#d59cff" : "#8b46d9")
        : (dark ? "#5cebdd" : "#007c75")
    readonly property color curveMidi: dark ? "#57dca1" : "#167a53"
    readonly property color eqPreSpectrum: dark ? "#e7b671" : "#925318"
    readonly property color eqPostSpectrum: dark ? "#63d5d9" : "#00747d"
    readonly property color eqCanvasBg: dark ? "#1b1d27" : bgBase
    readonly property var trackPalette: ["#4e9af1", "#e0715b", "#51ad72", "#b179d6", "#d2a347", "#42aeb3"]

    // Typography & Concentric Radii
    readonly property string uiFont: "Microsoft YaHei UI"
    // A four-pixel inset steps down exactly one tier at the design scale.
    readonly property int radiusXs: Math.max(2, Math.round(3 * scale))
    readonly property int radiusSm: Math.round(6 * scale)
    readonly property int radiusMd: Math.round(10 * scale)
    readonly property int radiusLg: Math.round(14 * scale)
    readonly property int radiusXl: Math.round(18 * scale)
    readonly property int fontXs: Math.max(11, Math.round(11 * scale))
    readonly property int fontSm: Math.max(12, Math.round(12 * scale))
    readonly property int fontBody: Math.max(12, Math.round(13 * scale))
    readonly property int fontTitle: Math.max(14, Math.round(15 * scale))
    readonly property int fontDisplay: Math.max(18, Math.round(20 * scale))
    readonly property string monoFont: "Consolas"
}
