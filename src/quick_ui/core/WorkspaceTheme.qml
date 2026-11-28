import QtQuick

QtObject {
    property bool dark: true
    property real scale: 1
    property bool reduceMotion: false
    readonly property int panelMotionMs: reduceMotion ? 0 : 140
    readonly property color bgBase: dark ? "#0e1016" : "#e4e7ef"
    readonly property color base: bgBase
    readonly property color bgSurface: dark ? "#171a24" : "#f2f3f7"
    readonly property color surface: bgSurface
    readonly property color bgRaised: dark ? "#202433" : "#e7eaf2"
    readonly property color raised: bgRaised
    readonly property color sidebar: dark ? "#13151e" : "#dbdfe9"
    readonly property color text: dark ? "#f0f1f8" : "#141724"
    readonly property color muted: dark ? "#989cb2" : "#485066"
    readonly property color line: dark ? "#252938" : "#c0c6d6"
    readonly property color lineSubtle: dark ? "#1d202d" : "#d0d5e2"
    readonly property color highlightTop: dark ? "#14ffffff" : "#70ffffff"
    readonly property color disabledBg: dark ? "#232634" : "#d5dae6"
    readonly property color accent: dark ? "#b99cff" : "#5a3bc2"
    readonly property color accentHover: dark ? "#c8b0ff" : "#4c2fb0"
    readonly property color accentInk: dark ? "#141022" : "#ffffff"
    readonly property color accentPressed: dark ? "#9f7ee8" : "#3e2494"
    readonly property color selected: dark ? "#2b2440" : "#dbd2f6"
    readonly property color selectedLine: dark ? "#5a4685" : "#7a5ed4"
    readonly property color hover: dark ? "#272c3d" : "#dce0ec"
    readonly property color pressed: dark ? "#30364a" : "#cfd5e4"
    readonly property color success: dark ? "#56d39a" : "#16794b"
    readonly property color error: dark ? "#f87171" : "#c42b3b"
    readonly property color attention: dark ? "#f5b841" : "#a65808"
    readonly property int radiusSm: Math.round(6 * scale)
    readonly property int radiusMd: Math.round(8 * scale)
    readonly property int radiusLg: Math.max(12, Math.round(11 * scale))
    readonly property int radiusXl: Math.round(14 * scale)
    readonly property int fontXs: Math.max(12, Math.round(11 * scale))
    readonly property int fontSm: Math.max(12, Math.round(12 * scale))
    readonly property int fontBody: Math.max(12, Math.round(13 * scale))
    readonly property int fontTitle: Math.max(12, Math.round(15 * scale))
    readonly property int fontDisplay: Math.max(12, Math.round(19 * scale))
    readonly property string monoFont: "Consolas"
}
