import QtQuick

QtObject {
    property bool dark: true
    property real scale: 1
    property bool reduceMotion: false
    property bool showArtwork: false
    readonly property color pageBackground: showArtwork ? "transparent" : bgBase
    readonly property int panelMotionMs: reduceMotion ? 0 : 140
    readonly property color bgBase: dark ? "#121318" : "#f3f4f8"
    readonly property color base: bgBase
    readonly property color bgSurface: dark ? "#1e2029" : "#ffffff"
    readonly property color surface: bgSurface
    readonly property color bgRaised: dark ? "#272a36" : "#f5f6fa"
    readonly property color raised: bgRaised
    readonly property color sidebar: dark ? "#181a21" : "#e9ecf3"
    readonly property color text: dark ? "#f2f3f8" : "#1d1d1f"
    readonly property color muted: dark ? "#969ab0" : "#6e6e73"
    readonly property color line: dark ? "#2d3140" : "#d4d8e3"
    readonly property color lineSubtle: dark ? "#232633" : "#e4e7ef"
    readonly property color highlightTop: dark ? "#14ffffff" : "#90ffffff"
    readonly property color disabledBg: dark ? "#232634" : "#d5dae6"
    readonly property color accent: dark ? "#b99cff" : "#5b3cc4"
    readonly property color accentHover: dark ? "#c8b0ff" : "#4d30b0"
    readonly property color accentInk: dark ? "#141022" : "#ffffff"
    readonly property color accentPressed: dark ? "#9f7ee8" : "#3e2494"
    readonly property color selected: dark ? "#2a2440" : "#ebe6fa"
    readonly property color selectedLine: dark ? "#5a4685" : "#8b70db"
    readonly property color hover: dark ? "#272c3d" : "#dce0ec"
    readonly property color pressed: dark ? "#30364a" : "#cfd5e4"
    readonly property color success: dark ? "#4fd195" : "#178050"
    readonly property color error: dark ? "#f87171" : "#c92a3b"
    readonly property color warning: dark ? "#f5b841" : "#b86509"
    readonly property color attention: warning
    readonly property color muteTone: warning
    readonly property color soloTone: dark ? "#f7d44c" : "#c48b06"
    readonly property color progressBlue: dark ? "#66acfa" : "#246bb0"
    readonly property color segmentTrack: dark ? "#15171e" : "#e5e8f0"
    readonly property color segmentThumb: dark ? "#2b2f3d" : "#ffffff"
    readonly property color accompaniment: dark ? "#6d99cc" : "#3b6ea5"
    readonly property color leadVocal: accent
    readonly property color harmony: dark ? "#4cc9b0" : "#168f78"
    readonly property color pianoWhite: dark ? "#343744" : "#ffffff"
    readonly property color pianoBlack: dark ? "#20222b" : "#dbe0ec"
    readonly property color pitchWhite: bgBase
    readonly property color pitchBlack: dark ? "#171922" : "#eceef5"
    readonly property color gridBar: dark ? "#484f66" : "#aeb6cb"
    readonly property color gridBeat: dark ? "#2d3241" : "#cdd2e0"
    readonly property color gridSub: dark ? "#222632" : "#e1e5ef"
    readonly property string uiFont: "Microsoft YaHei UI"
    readonly property int radiusSm: Math.round(6 * scale)
    readonly property int radiusMd: Math.round(8 * scale)
    readonly property int radiusLg: Math.max(12, Math.round(12 * scale))
    readonly property int radiusXl: Math.round(14 * scale)
    readonly property int fontXs: Math.max(12, Math.round(11 * scale))
    readonly property int fontSm: Math.max(12, Math.round(12 * scale))
    readonly property int fontBody: Math.max(12, Math.round(13 * scale))
    readonly property int fontTitle: Math.max(12, Math.round(14 * scale))
    readonly property int fontDisplay: Math.max(12, Math.round(18 * scale))
    readonly property string monoFont: "Consolas"
}
