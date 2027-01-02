import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

ColumnLayout {
    required property Item page

    function scrollToEnd() {
        if (trackList.count > 0)
            trackList.positionViewAtIndex(trackList.count - 1, ListView.End)
    }

    spacing: 6
    DawControls.Small {
        Layout.topMargin: 10
        font.features: ({"tnum": 1})
        text: page.t("轨道列表") + " (" + page.tracks.length + ")"
    }
    ListView {
        id: trackList
        objectName: "mixdownTrackDeck"
        Layout.fillWidth: true
        Layout.fillHeight: true
        model: page.controller.trackModel
        orientation: ListView.Vertical
        boundsBehavior: Flickable.StopAtBounds
        topMargin: 2; bottomMargin: 8
        spacing: 8; clip: true
        ScrollBar.vertical: UiScrollBar { theme: page.theme }
        delegate: Item {
            id: strip
            required property var rowData
            readonly property string trackId: rowData.id || ""
            objectName: "mixdownTrack_" + trackId
            property bool renaming: false
            readonly property var levels: page.lane(trackId)
            readonly property color ink: page.tone(trackId)
            readonly property bool vocal: trackId !== "instrumental"
            readonly property bool active: trackId === page.selectedId
            width: trackList.width - 8; height: 112
            UiCard {
                id: shell
                anchors.fill: parent
                theme: page.theme; highlighted: strip.active || trackDrop.containsDrag
                TapHandler { onTapped: page.select(strip.trackId) }
                Rectangle {
                    anchors.top: parent.top; anchors.left: parent.left; anchors.bottom: parent.bottom
                    anchors.margins: 4; width: 3; radius: width / 2; color: strip.ink
                }
                DropArea {
                    id: trackDrop
                    anchors.fill: parent
                    enabled: !VwaTheme.hasActiveModal
                    onDropped: drop => {
                        if (drop.hasUrls) {
                            page.select(strip.trackId)
                            page.controller.chooseSource(strip.trackId, drop.urls[0])
                        }
                    }
                }
                ColumnLayout {
                    anchors.fill: parent; anchors.margins: 8; anchors.leftMargin: 12
                    spacing: 3
                    RowLayout {
                        Layout.fillWidth: true
                        Label {
                            id: displayName
                            Layout.fillWidth: true; visible: !strip.renaming
                            text: page.title(strip.rowData)
                            textFormat: Text.PlainText
                            color: page.theme.text
                            font.pixelSize: 13; font.weight: Font.DemiBold; elide: Text.ElideRight
                            TapHandler {
                                onDoubleTapped: {
                                    strip.renaming = true
                                    rename.text = displayName.text
                                    rename.forceActiveFocus(); rename.selectAll()
                                }
                            }
                        }
                        UiTextField {
                            id: rename
                            Layout.fillWidth: true; visible: strip.renaming
                            theme: page.theme
                            onEditingFinished: {
                                if (text.trim()) page.controller.setTrack(strip.trackId, "name", text.trim())
                                strip.renaming = false
                            }
                            Keys.onEscapePressed: strip.renaming = false
                        }
                        DawControls.Button {
                            Layout.preferredWidth: strip.rowData.fileName ? 88 : implicitWidth
                            Layout.minimumWidth: strip.rowData.fileName ? 58 : implicitWidth
                            implicitHeight: 28; topPadding: 0; bottomPadding: 0
                            leadingGlyph: strip.rowData.fileName ? "" : "folder"
                            text: strip.rowData.fileName || page.t("选择音频")
                            Accessible.name: strip.rowData.fileName || page.t("选择音频")
                            ToolTip.visible: hovered || visualFocus
                            ToolTip.text: strip.rowData.path || page.t("选择音频")
                            enabled: !page.view.busy
                            onClicked: { page.select(strip.trackId); page.openFile(strip.trackId) }
                        }
                        DawControls.Tool {
                            Layout.preferredWidth: 25; leftPadding: 1; rightPadding: 1
                            text: "M"; Accessible.name: page.t("静音"); helpText: Accessible.name
                            selected: !!strip.rowData.muted; selectedTint: page.theme.muteTone
                            onClicked: page.controller.setTrack(strip.trackId, "muted", !selected)
                        }
                        DawControls.Tool {
                            Layout.preferredWidth: 25; leftPadding: 1; rightPadding: 1
                            text: "S"; Accessible.name: page.t("独奏"); helpText: Accessible.name
                            selected: !!strip.rowData.solo; selectedTint: page.theme.soloTone
                            onClicked: page.controller.setTrack(strip.trackId, "solo", !selected)
                        }
                        UiStatusDot {
                            theme: page.theme
                            state: strip.rowData.bypass ? "idle" : "ready"
                            Accessible.name: page.t(strip.rowData.bypass ? "效果关" : "效果开")
                        }
                        DawControls.Tool {
                            text: page.t("移除人声轨"); glyph: "close"
                            visible: strip.vocal && page.tracks.length > 2
                            enabled: !page.view.busy
                            Accessible.name: page.t("移除人声轨")
                            onClicked: page.controller.removeTrack(strip.trackId)
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        DawControls.Small { text: page.t("音量") }
                        UiSlider {
                            objectName: "mixdownGain_" + strip.trackId
                            theme: page.theme; Layout.fillWidth: true; compact: true
                            from: -60; to: 12; stepSize: .2; resetValue: 0
                            value: typeof strip.rowData.gain === "number" ? strip.rowData.gain : 0
                            valueText: Number(value).toFixed(1) + " dB"
                            readoutMinWidth: 57
                            Accessible.name: page.t("音量推子")
                            helpText: page.t("调节这一轨音量，双击复位，按住 Alt 微调。")
                            onMoved: page.controller.setTrack(strip.trackId, "gain", value)
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 6
                        DawControls.Small { text: page.t("电平") }
                        MixdownMeter {
                            theme: page.theme; Layout.preferredWidth: 132; Layout.minimumWidth: 120; clip: true
                            peakLeft: strip.levels.left ?? NaN
                            peakRight: strip.levels.right ?? NaN
                            accentColor: strip.ink
                            clipped: !!strip.levels.clipped
                            accessibleLabel: page.t("双声道峰值")
                            onResetRequested: page.controller.resetStudioClip(strip.trackId)
                        }
                        UiSlider {
                            objectName: "mixdownPan_" + strip.trackId
                            theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 102; compact: true
                            fieldLabel: page.t("声像")
                            readoutMinWidth: 38
                            from: -1; to: 1; stepSize: .01; resetValue: 0
                            value: typeof strip.rowData.pan === "number" ? strip.rowData.pan : 0
                            valueText: Math.abs(value) < .01 ? page.t("中") : (value < 0 ? "L" : "R") + Math.round(Math.abs(value) * 100)
                            inputScale: 100
                            inputDecimals: 0
                            inputParser: text => {
                                const s = String(text || "").trim().toUpperCase()
                                if (s === "C" || s === "中" || s === "CENTER") return 0
                                const m = s.match(/^([LR])\s*(\d+(?:\.\d+)?)$/)
                                if (m) return (m[1] === "L" ? -1 : 1) * Number(m[2]) / 100
                                const n = Number(s.replace(/%$/, ""))
                                return isFinite(n) ? n / 100 : NaN
                            }
                            onMoved: page.controller.setTrack(strip.trackId, "pan", value)
                        }
                    }
                }
            }
        }
    }
    DawControls.Button {
        Layout.fillWidth: true; Layout.rightMargin: 8; Layout.bottomMargin: 8
        text: page.t("添加人声轨"); leadingGlyph: "plus"
        enabled: !page.view.busy
        onClicked: page.add()
    }
}
