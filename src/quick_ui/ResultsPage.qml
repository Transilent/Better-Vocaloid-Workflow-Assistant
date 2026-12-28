import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Item {
    id: page
    objectName: "resultsPage"
    required property QtObject theme
    required property QtObject controller
    readonly property QtObject history: controller ? controller.history : null
    readonly property var detail: controller ? controller.taskDetail : ({})
    readonly property var diagnostics: detail.preparationDiagnostics || ({})
    readonly property var preparedStyle: controller ? controller.taskStyleProfile : ({})
    readonly property string selected: controller ? controller.selectedTaskId : ""
    readonly property var current: controller ? controller.songs.current : ({})
    readonly property var selectedRow: history ? history.selectedRow : ({})
    readonly property var measured: history ? history.selectedSize : ({})
    readonly property var bulkTotals: {
        const observed = history ? history.sizeRevision : 0
        return history && checked.length ? history.totals(checked) : ({})
    }
    readonly property var detailGroups: history ? history.groups : []
    readonly property var preparation: controller ? controller.preparationTask : ({})
    readonly property var active: controller
        ? controller.activeOperations.find(item => item.job === selected
            || (item.kind === "preparation" && preparation.job === selected)) || ({})
        : ({})
    readonly property bool busy: controller && (controller.handoffBusy || controller.taskMutationBusy || controller.workBusy)
    readonly property bool isRunning: !!active.id || detail.state === "running"
    readonly property bool isFailed: ["failed", "interrupted"].indexOf(detail.state) >= 0
    readonly property bool isResumableStopped: ["paused", "cancelled", "partial"].indexOf(detail.state) >= 0
    readonly property var statusKeys: ["all", "running", "done", "failed"]
    readonly property bool filtered: !!controller.taskQuery || !["", "all"].includes(controller.taskStateFilter)
    property var checked: []
    property string order: "recent"
    onVisibleChanged: if (!visible) checked = []
    readonly property int railWidth: Math.min(350, Math.max(225, Math.round(width * .29)))

    function sizeText(bytes) {
        if (bytes === undefined) return qsTr("正在计算")
        if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(2) + " GB"
        if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MB"
        const kb = Math.round(bytes / 1024)
        return bytes > 0 && kb === 0 ? "< 1 KB" : kb + " KB"
    }
    function saving(bytes) { return bytes > 0 ? " (-" + sizeText(bytes) + ")" : "" }
    function mark(job, enabled) {
        checked = enabled ? checked.concat([job]) : checked.filter(id => id !== job)
    }
    function openRename() {
        if (!page.selected) return
        renameLoader.job = page.selected
        renameLoader.initialTitle = page.detail.title || ""
        if (renameLoader.item)
            renameLoader.item.openFor(renameLoader.job, renameLoader.initialTitle)
        else
            renameLoader.active = true
    }
    function openDetailsLog() {
        detailsLogLoader.body = page.history ? page.history.log() : ""
        if (detailsLogLoader.item)
            detailsLogLoader.item.openWith(detailsLogLoader.body)
        else
            detailsLogLoader.active = true
    }
    function openLinkFile() {
        if (!page.selected) return
        linkFileLoader.job = page.selected
        if (linkFileLoader.item) {
            linkFileLoader.item.job = linkFileLoader.job
            linkFileLoader.item.open()
        } else {
            linkFileLoader.active = true
        }
    }
    function confirmCleanup(ids, cacheOnly) {
        const paths = ids.slice()
        const total = history.totals(ids)
        cleanupLoader.paths = paths
        cleanupLoader.cacheOnly = cacheOnly
        cleanupLoader.total = total
        if (cleanupLoader.item)
            cleanupLoader.item.openCleanup(paths, cacheOnly, total)
        else
            cleanupLoader.active = true
    }
    function openPreparedStyle() {
        if (!page.preparedStyle.available) return
        preparedStyleLoader.profile = page.preparedStyle
        if (preparedStyleLoader.item)
            preparedStyleLoader.item.showProfile(preparedStyleLoader.profile)
        else
            preparedStyleLoader.active = true
    }
    function openRegisterFolder() {
        if (registerFolderLoader.item)
            registerFolderLoader.item.open()
        else
            registerFolderLoader.active = true
    }

    MasterDetailScaffold {
        anchors.fill: parent
        theme: page.theme
        masterWidth: page.railWidth
        headerContent: Item {
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 16; anchors.rightMargin: 16
                spacing: 10
                ResultsControls.Heading { text: qsTr("历史工程"); font.pixelSize: 18 }
                UiTextField {
                    objectName: "taskSearch"
                    theme: page.theme
                    leadingGlyph: "search"
                    Layout.fillWidth: true
                    Layout.preferredWidth: 240
                    Layout.minimumWidth: 115
                    placeholderText: qsTr("搜歌名或 BV 号…")
                    text: page.controller ? page.controller.taskQuery : ""
                    onTextEdited: { page.checked = []; page.controller.setTaskQuery(text) }
                }
                UiSegmentedControl {
                    objectName: "taskStateFilter"
                    theme: page.theme
                    labels: [qsTr("全部"), qsTr("运行中"), qsTr("已完成"), qsTr("报错")]
                    currentIndex: page.controller ? Math.max(0, page.statusKeys.indexOf(page.controller.taskStateFilter)) : 0
                    onActivated: index => { page.checked = []; page.controller.setTaskStateFilter(page.statusKeys[index]) }
                }
                UiComboBox {
                    objectName: "taskSort"
                    theme: page.theme
                    ToolTip.visible: (hovered || visualFocus) && !!currentText
                    ToolTip.delay: 500
                    ToolTip.text: currentText
                    Layout.preferredWidth: 170
                    fieldLabel: qsTr("排序")
                    model: [
                        {value: "recent", label: qsTr("按最近修改")},
                        {value: "size", label: qsTr("按占用空间从大到小")},
                        {value: "title", label: qsTr("按歌名排序")}
                    ]
                    currentIndex: ["recent", "size", "title"].indexOf(page.order)
                    onActivated: { page.order = currentValue; page.history.sort(currentValue) }
                }
                ResultsControls.Action {
                    objectName: "registerExternalJobFolder"
                    leadingGlyph: "folder"
                    text: qsTr("导入已有目录…")
                    quiet: true
                    onClicked: page.openRegisterFolder()
                }
                ResultsControls.Action {
                    glyph: "refresh"
                    text: qsTr("刷新历史工程")
                    quiet: true
                    onClicked: page.history.refresh()
                }
            }
        }
        masterContent: ResultsTaskList { id: tasks; page: page }
        detailContent: ResultsDetailPane { page: page; taskCount: tasks.count }
    }
    Loader {
        id: preparedStyleLoader
        objectName: "resultsPreparedStyleLoader"
        active: false
        property var profile: ({})
        sourceComponent: preparedStyleComponent
        onLoaded: if (item) item.showProfile(profile)
    }
    Component {
        id: preparedStyleComponent
        PreparedStyleDialog {
            id: preparedStyleDialog
            theme: page.theme
            actions: page.controller
        }
    }

    Loader {
        id: linkFileLoader
        objectName: "resultsLinkFileLoader"
        active: false
        property string job: ""
        sourceComponent: linkFileComponent
        onLoaded: if (item) {
            item.job = job
            item.open()
        }
    }
    Component {
        id: linkFileComponent
        VwaFileDialog {
            id: linkFile
            objectName: "resultsLinkFileDialog"
            property string job: ""
            title: qsTr("关联外部文件")
            captureContext: () => job
            onChosen: f => page.history.link(f, chosenContext)
        }
    }

    Loader {
        id: renameLoader
        objectName: "resultsRenameLoader"
        active: false
        property string job: ""
        property string initialTitle: ""
        sourceComponent: renameComponent
        onLoaded: if (item) item.openFor(job, initialTitle)
    }
    Component {
        id: renameComponent
        UiPopover {
            id: rename
            objectName: "resultsRenameDialog"
            property string job: ""
            theme: page.theme
            width: 390
            title: qsTr("重命名工程")
            function openFor(targetJob, initialTitle) {
                job = targetJob
                inlineError = ""
                renameField.text = initialTitle
                open()
                renameField.forceActiveFocus()
                renameField.selectAll()
            }
            function save() {
                const nextName = renameField.text.trim()
                if (!nextName) {
                    inlineError = qsTr("请输入新的歌名。")
                    return
                }
                if (page.busy) {
                    inlineError = qsTr("当前有后台处理正在进行，请等待完成后再重命名。")
                    return
                }
                if (page.selected !== job) {
                    inlineError = qsTr("当前选中的工程已变更，请重新打开重命名。")
                    return
                }
                if (page.history.rename(job, nextName)) {
                    inlineError = ""
                    close()
                } else {
                    inlineError = qsTr("当前有后台处理正在进行，请等待完成后再重命名。")
                }
            }
            contentItem: ColumnLayout {
                spacing: 10
                UiTextField {
                    id: renameField
                    Layout.fillWidth: true
                    theme: page.theme
                    maximumLength: 120
                    placeholderText: qsTr("歌名")
                    onAccepted: rename.save()
                }
                RowLayout {
                    Layout.fillWidth: true
                    Item { Layout.fillWidth: true }
                    ResultsControls.Action { text: qsTr("取消"); onClicked: rename.close() }
                    ResultsControls.Action {
                        text: qsTr("保存歌名")
                        primary: true
                        enabled: !page.busy && !!renameField.text.trim() && page.selected === rename.job
                        onClicked: rename.save()
                    }
                }
            }
        }
    }

    Loader {
        id: detailsLogLoader
        objectName: "resultsDetailsLogLoader"
        active: false
        property string body: ""
        sourceComponent: detailsLogComponent
        onLoaded: if (item) item.openWith(body)
    }
    Component {
        id: detailsLogComponent
        UiInspectorDrawer {
            id: detailsLog
            objectName: "resultsDetailsLogDialog"
            theme: page.theme
            title: qsTr("处理日志")
            preferredWidth: 580
            property string body: ""
            function openWith(text) {
                body = text
                open()
            }
            contentItem: ColumnLayout {
                spacing: 10
                ScrollView {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    contentWidth: availableWidth
                    clip: true
                    UiTextArea {
                        id: detailsLogArea
                        theme: page.theme
                        text: detailsLog.body
                        readOnly: true
                        wrapMode: TextEdit.WrapAnywhere
                        color: page.theme.text
                        font.family: page.theme.monoFont
                        font.pixelSize: 12
                    }
                }
                RowLayout {
                    Layout.alignment: Qt.AlignRight
                    spacing: 8
                    ResultsControls.Action {
                        objectName: "copyDetailsLog"
                        quiet: true; leadingGlyph: "copy"
                        text: qsTr("复制日志")
                        enabled: detailsLogArea.length > 0
                        onClicked: {
                            detailsLogArea.selectAll()
                            detailsLogArea.copy()
                            detailsLogArea.deselect()
                        }
                    }
                    ResultsControls.Action {
                        text: qsTr("关闭")
                        onClicked: detailsLog.close()
                    }
                }
            }
        }
    }

    Loader {
        id: cleanupLoader
        objectName: "resultsCleanupLoader"
        active: false
        property var paths: []
        property var total: ({})
        property bool cacheOnly: true
        sourceComponent: cleanupComponent
        onLoaded: if (item) item.openCleanup(paths, cacheOnly, total)
    }
    Component {
        id: cleanupComponent
        UiDialog {
            id: cleanup
            objectName: "resultsCleanupDialog"
            theme: page.theme
            width: Math.min(620, page.width - 30)
            property var paths: []
            property var clearablePaths: []
            property var total: ({})
            property bool cacheOnly: true
            property string preflightError: ""
            title: cacheOnly ? qsTr("清除中间缓存") : qsTr("确认删除工程目录")
            function openCleanup(pathList, onlyCache, totals) {
                paths = pathList.slice()
                cacheOnly = onlyCache
                total = totals
                acknowledge.checked = false
                const check = page.history ? page.history.preflightClear(paths, cacheOnly) : ({ok: true, error: "", clearable: paths})
                preflightError = check.ok ? "" : (check.error || "")
                clearablePaths = check.clearable || []
                open()
            }
            onClosed: { acknowledge.checked = false; preflightError = "" }
            contentItem: ColumnLayout {
                spacing: 10
                ResultsControls.TextNote {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: cleanup.cacheOnly
                        ? qsTr("将清除可重新生成的缓存。虚拟歌手工程、混音成品、交付成品和工程设置都会保留。")
                        : qsTr("下列目录中的素材、成品和工程设置都将永久删除。")
                }
                ResultsControls.Heading {
                    text: qsTr("可释放 %1").arg(page.sizeText(cleanup.cacheOnly ? cleanup.total.cache : cleanup.total.bytes))
                    color: cleanup.cacheOnly ? page.theme.text : page.theme.error
                }
                ScrollView {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(110, folderList.implicitHeight + 8)
                    clip: true
                    contentWidth: availableWidth
                    Text {
                        id: folderList
                        width: parent.width
                        text: cleanup.paths.join("\n")
                        textFormat: Text.PlainText
                        color: page.theme.text
                        font.pixelSize: 12
                        wrapMode: Text.WrapAnywhere
                    }
                }
                Rectangle {
                    objectName: "resultsCleanupInlineError"
                    Layout.fillWidth: true
                    visible: !!cleanup.preflightError
                    implicitHeight: cleanupErrLabel.implicitHeight + 14
                    radius: page.theme.radiusMd
                    color: page.theme.warningFill
                    Label {
                        id: cleanupErrLabel
                        anchors.fill: parent
                        anchors.margins: 7
                        text: cleanup.preflightError
                        color: page.theme.warning
                        font.pixelSize: 12
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                    }
                }
                UiCheckBox {
                    id: acknowledge
                    theme: page.theme
                    text: qsTr("我确认永久删除上述目录")
                    visible: !cleanup.cacheOnly && (!cleanup.preflightError || cleanup.clearablePaths.length > 0)
                }
                RowLayout {
                    Layout.fillWidth: true
                    Item { Layout.fillWidth: true }
                    ResultsControls.Action { text: qsTr("取消"); onClicked: cleanup.close() }
                    ResultsControls.Action {
                        objectName: "resultsCleanupSkipBlocked"
                        visible: !!cleanup.preflightError && cleanup.clearablePaths.length > 0
                        destructive: !cleanup.cacheOnly
                        primary: cleanup.cacheOnly
                        enabled: !page.busy && (cleanup.cacheOnly || acknowledge.checked)
                        text: cleanup.cacheOnly
                            ? qsTr("仅清理其余 %1 项").arg(cleanup.clearablePaths.length)
                            : qsTr("跳过占用项，删除其余 %1 项").arg(cleanup.clearablePaths.length)
                        onClicked: {
                            const targets = cleanup.clearablePaths.slice()
                            if (page.history.clear(targets, cleanup.cacheOnly)) {
                                page.checked = page.checked.filter(id => targets.indexOf(id) < 0)
                                cleanup.close()
                            } else {
                                const recheck = page.history.preflightClear(targets, cleanup.cacheOnly)
                                cleanup.preflightError = recheck.error || qsTr("无法开始清理，请稍后重试。")
                            }
                        }
                    }
                    ResultsControls.Action {
                        objectName: "resultsCleanupConfirm"
                        visible: !cleanup.preflightError || cleanup.clearablePaths.length === 0
                        text: cleanup.cacheOnly ? qsTr("清除缓存") : qsTr("永久删除")
                        primary: cleanup.cacheOnly
                        destructive: !cleanup.cacheOnly
                        enabled: !page.busy && !cleanup.preflightError && (cleanup.cacheOnly || acknowledge.checked)
                        onClicked: {
                            const targets = cleanup.paths.slice()
                            if (page.history.clear(targets, cleanup.cacheOnly)) {
                                page.checked = page.checked.filter(id => targets.indexOf(id) < 0)
                                cleanup.close()
                            } else {
                                const recheck = page.history.preflightClear(targets, cleanup.cacheOnly)
                                cleanup.preflightError = recheck.error || qsTr("无法开始清理，请稍后重试。")
                                cleanup.clearablePaths = recheck.clearable || []
                            }
                        }
                    }
                }
            }
        }
    }

    Loader {
        id: registerFolderLoader
        objectName: "resultsRegisterFolderLoader"
        active: false
        sourceComponent: registerFolderComponent
        onLoaded: if (item) item.open()
    }
    Component {
        id: registerFolderComponent
        FolderDialog {
            id: registerFolderDialog
            objectName: "resultsRegisterFolderDialog"
            currentFolder: page.controller.jobFolderUrl
            title: qsTr("登记已有工程目录")
            onAccepted: { const d = selectedFolder; Qt.callLater(() => page.controller.registerJobFolder(d)) }
        }
    }
}
