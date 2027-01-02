import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

// Layer 2 Liquid Glass Spotlight command & song search palette (Ctrl+K).
UiDialog {
    id: spotlightPopup
    objectName: "shellSpotlight"
    required property var shell
    required property QtObject controller
    property Item backdropSource: VwaTheme.backdropSource

    signal closeOtherOverlays()

    pageScoped: false
    x: Math.max(16, Math.round(((parent ? parent.width : shell.width) - width) / 2))
    y: Math.max(24, Math.round(((parent ? parent.height : shell.height) - height) * 0.26))
    width: Math.min(620, (parent ? parent.width : shell.width) - 48)
    padding: 12

    enter: Transition {
        enabled: !spotlightPopup.theme.reduceMotion
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 110; easing.type: Easing.OutCubic }
        NumberAnimation { property: "scale"; from: 0.97; to: 1.0; duration: 110; easing.type: Easing.OutCubic }
    }

    background: UiGlassSurface {
        theme: spotlightPopup.theme
        elevated: true
        highlighted: true
        radius: VwaTheme.radiusXl
        blurSource: spotlightPopup.visible ? spotlightPopup.backdropSource : null
        blurOffsetX: spotlightPopup.x
        blurOffsetY: spotlightPopup.y
        blurLive: spotlightPopup.opened
    }

    readonly property var actions: {
        const nav = []
        for (const group of shell.navGroups) {
            for (const row of group.pages) {
                nav.push({
                    group: shell.t("工作区"),
                    label: row.label, hint: shell.t("打开工作区"), icon: row.icon,
                    key: shell.keyLabel(({audio_mixdown:"nav_mixdown", video_mixdown:"nav_delivery"})[row.route] || "nav_" + row.route),
                    run: () => shell.go(row.route)
                })
            }
        }
        const cmds = [
            {group: shell.t("快捷命令"), label: shell.t("打开风格卡片库"), icon: "palette",
                run: () => shell.go("tuning_workshop")},
            {group: shell.t("快捷命令"), label: shell.t("新建歌曲（去准备）"), icon: "plus",
                run: () => { if (controller.songs.newSong()) shell.go("processing") }},
            {group: shell.t("快捷命令"), label: shell.t("打开本曲文件"), icon: "folder", key: shell.keyLabel("artifacts"),
                run: () => shell.toggleArtifacts()},
            {group: shell.t("快捷命令"), label: shell.t("切换深色或浅色"), icon: theme.dark ? "sun" : "moon",
                run: () => controller.support.setSetting("theme", theme.dark ? "light" : "dark")},
            {group: shell.t("快捷命令"), label: shell.t("切换玻璃或纯色材质"), icon: "sparkles",
                run: () => controller.support.setSetting("material", theme.glassEnabled ? "solid" : "auto")},
            {group: shell.t("快捷命令"), label: shell.t("折叠或展开侧边栏"), icon: "panel_left", key: shell.keyLabel("sidebar_toggle"),
                run: () => shell.toggleSidebar()},
            {group: shell.t("快捷命令"), label: shell.t("专注画布模式"), icon: "expand", key: shell.keyLabel("focus_mode"),
                run: () => shell.toggleFocusMode()},
            {group: shell.t("快捷命令"), label: shell.t("模型与组件"), icon: "nav_components", run: () => {
                if (shell.stageTool !== "components") shell.setTool("components")
            }},
            {group: shell.t("快捷命令"), label: shell.t("检查更新"), icon: "refresh", run: () => {
                controller.openSettingsTab("about")
                controller.support.checkForUpdates()
            }},
            {group: shell.t("快捷命令"), label: shell.t("切换混音 A/B"), icon: "nav_mixdown",
                run: () => {
                    shell.go("audio_mixdown")
                    shell.afterPageReady("audio_mixdown", () => {
                        Qt.callLater(() => controller.mixdown.toggleStudioBypass())
                    })
                }},
            {group: shell.t("快捷命令"), label: shell.t("跳到下一处待核对"), icon: "nav_chorus", key: shell.keyLabel("chorus_review"),
                run: () => shell.openChorusNextIssue()},
            {group: shell.t("快捷命令"), label: shell.t("安全保存当前全部进度"), icon: "save", key: "Ctrl+Shift+S",
                run: () => controller.saveAllAndFlush()},
            {group: shell.t("快捷命令"), label: shell.t("安全保存并退出"), icon: "save",
                run: () => shell.openSafeExit()},
            {group: shell.t("快捷命令"), label: shell.t("查看诊断信息"), icon: "activity",
                run: () => controller.support.showDiagnostics()},
            {group: shell.t("快捷命令"), label: shell.t("查看 2026 年度创作小记"), hint: "2026 2027 新年 recap", icon: "sparkles",
                run: () => controller.openYearRecap()},
            {group: shell.t("快捷命令"), label: shell.t("在线反馈问题"), icon: "feedback",
                run: () => controller.support.openFeedbackDialog("bug", "", "app_command")}
        ].filter(cmd => shell.showChorus || cmd.icon !== "nav_chorus")
        if (controller.songs.current.id) {
            cmds.unshift({
                group: shell.t("快捷命令"), label: shell.t("打开当前歌曲目录"), icon: "folder",
                run: () => controller.songs.openSongFolder("")
            })
        }
        const help = shell.spotlightHelpActions.map(row => Object.assign({group: shell.t("快捷命令")}, row))
        return nav.concat(cmds, help)
    }

    readonly property var matches: {
        if (!spotlightPopup.visible) return []
        const query = spotlightSearch.text.trim().toLocaleLowerCase()
        const normPath = value => String(value || "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase()
        const recentSongs = controller.songs.recent || []
        const songIndex = recentSongs.map(song => ({
            id: normPath(song.id),
            title: String(song.title || "").trim().toLowerCase()
        }))
        const songs = recentSongs.map(song => ({
            group: shell.t("最近歌曲"),
            label: song.title, hint: shell.t("最近歌曲"), icon: "music_note",
            run: () => controller.songs.switchSong(song.id)
        }))
        const kindTags = {
            tuning: shell.t("调教"),
            chorus: shell.t("修音"),
            project_convert: shell.t("互转"),
            mixdown: shell.t("混音"),
            video: shell.t("视频"),
            preparation: shell.t("准备")
        }
        const kindIcons = {
            tuning: "nav_tuning",
            chorus: "nav_chorus",
            project_convert: "nav_convert",
            mixdown: "nav_mixdown",
            video: "nav_video",
            preparation: "nav_processing"
        }
        const seenRecent = {}
        const recentFiles = []
        const uxItems = (controller.ux && controller.ux.recentItems) ? controller.ux.recentItems : []
        for (const item of uxItems) {
            if (!item || !item.path) continue
            const kind = String(item.kind || "")
            if (!shell.showChorus && kind === "chorus") continue
            const pathKey = normPath(item.path)
            const dedupeKey = pathKey + "|" + kind
            if (seenRecent[dedupeKey]) continue
            const label = String(item.title || item.fileName || item.path)
            const titleKey = label.trim().toLowerCase()
            const matchesSong = songIndex.some(song =>
                (song.id && pathKey === song.id)
                || (song.id && pathKey.startsWith(song.id + "/") && song.title && song.title === titleKey)
            )
            if (matchesSong) continue
            seenRecent[dedupeKey] = true
            const tag = kindTags[kind] || item.kindLabel || ""
            const fmt = item.fmt ? (" · " + item.fmt) : ""
            const targetPath = String(item.path)
            recentFiles.push({
                group: shell.t("最近文件"),
                label: label,
                hint: shell.t("最近文件") + (tag ? " · " + tag : "") + fmt,
                searchExtra: [item.fileName || "", item.kindLabel || "", targetPath].join(" "),
                icon: kindIcons[kind] || "folder",
                recentPath: targetPath,
                recentKind: kind,
                run: () => controller.ux.openRecentItem(targetPath, kind)
            })
        }
        return songs.concat(recentFiles, actions).filter(row =>
            (row.label + " " + (row.hint || "") + " " + (row.group || "") + " " + (row.key || "") + " " + (row.searchExtra || ""))
                .toLocaleLowerCase().includes(query))
    }

    function run(row) {
        if (!row) return
        spotlightPopup.openAfterClosed(() => row.run())
    }

    function move(step) {
        if (!matches.length) return
        spotlightList.currentIndex = (spotlightList.currentIndex + step + matches.length) % matches.length
        spotlightList.positionViewAtIndex(spotlightList.currentIndex, ListView.Contain)
    }

    onAboutToShow: {
        closeOtherOverlays()
        controller.songs.refreshRecent()
    }
    onOpened: spotlightSearch.forceActiveFocus()
    onClosed: spotlightSearch.clear()
    onMatchesChanged: if (spotlightList) spotlightList.currentIndex = matches.length ? 0 : -1

    contentItem: ColumnLayout {
        spacing: 8
        UiTextField {
            id: spotlightSearch
            objectName: "shellSpotlightSearch"
            theme: spotlightPopup.theme
            leadingGlyph: "search"
            Layout.fillWidth: true
            placeholderText: spotlightPopup.shell.t("搜索最近歌曲与快捷操作…")
            Keys.onDownPressed: event => { spotlightPopup.move(1); event.accepted = true }
            Keys.onUpPressed: event => { spotlightPopup.move(-1); event.accepted = true }
            Keys.onReturnPressed: event => { spotlightPopup.run(spotlightPopup.matches[spotlightList.currentIndex]); event.accepted = true }
            Keys.onEnterPressed: event => { spotlightPopup.run(spotlightPopup.matches[spotlightList.currentIndex]); event.accepted = true }
        }
        UiText {
            visible: !spotlightPopup.matches.length
            Layout.fillWidth: true
            Layout.margins: 10
            theme: spotlightPopup.theme
            tone: "muted"
            text: spotlightPopup.shell.t("没有找到歌曲或操作")
        }
        ListView {
            id: spotlightList
            objectName: "shellSpotlightResults"
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(344, Math.max(0, spotlightPopup.matches.length * (rowHeight + spacing) + 52))
            Layout.maximumHeight: 344
            readonly property int rowHeight: 40
            model: spotlightPopup.matches
            spacing: 2
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: UiScrollBar { theme: spotlightPopup.theme }
            section.property: "group"
            section.criteria: ViewSection.FullString
            section.delegate: Item {
                required property string section
                width: ListView.view.width
                height: 24
                UiText {
                    anchors.left: parent.left; anchors.leftMargin: 8
                    anchors.bottom: parent.bottom; anchors.bottomMargin: 3
                    theme: spotlightPopup.theme
                    role: "caption"
                    tone: "muted"
                    font.weight: Font.DemiBold
                    font.letterSpacing: 0.3
                    text: section
                }
            }
            delegate: UiButton {
                required property var modelData
                required property int index
                width: ListView.view.width
                height: spotlightList.rowHeight
                theme: spotlightPopup.theme; leftAligned: true; quiet: true
                selected: ListView.isCurrentItem
                leadingGlyph: modelData.icon
                text: modelData.label
                explainTruncation: true
                detail: modelData.hint || ""
                rightPadding: modelData.key ? 78 : 12
                onHoveredChanged: if (hovered) spotlightList.currentIndex = index
                onClicked: spotlightPopup.run(modelData)
                UiBadge {
                    visible: !!text; text: modelData.key || ""
                    theme: spotlightPopup.theme
                    anchors.right: parent.right; anchors.rightMargin: 10; anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }
}
