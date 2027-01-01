import QtQuick

Item {
    id: page
    required property QtObject theme
    required property QtObject controller
    readonly property var draft: controller ? controller.view : ({})
    readonly property bool busy: !!draft.busy
    readonly property bool hasVideo: !!draft.video_path
    readonly property string pvMode: draft.pv_mode || "remux"

    function fileName(path) { return String(path || "").split(/[\\/]/).pop() }
    function fileUrl(path) {
        let value = String(path || "").replace(/\\/g, "/")
        if (!value) return ""
        if (value.startsWith("//?/UNC/")) value = "//" + value.slice(8)
        else if (value.startsWith("//?/")) value = value.slice(4)
        return (value.startsWith("//") ? "file:" : (value.startsWith("/") ? "file://" : "file:///"))
            + value.split("/").map(encodeURIComponent).join("/").replace(/%3A/i, ":")
    }
    onVisibleChanged: if (visible && controller) controller.inspect()
    Component.onCompleted: if (visible) controller.inspect()
}
