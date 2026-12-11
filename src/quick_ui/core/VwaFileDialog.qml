import QtQuick
import QtQuick.Dialogs

FileDialog {
    id: dialog

    // Capture caller state while the native dialog is accepting, before yielding.
    property var captureContext: null
    readonly property var chosenContext: dispatchContext
    property var dispatchContext: null
    signal chosen(url fileUrl)
    signal chosenFiles(var fileUrls)

    function openDeferred() {
        Qt.callLater(() => dialog.open())
    }

    onAccepted: {
        const file = selectedFile
        const files = Array.from(selectedFiles)
        const multiple = fileMode === FileDialog.OpenFiles
        const context = captureContext ? captureContext() : null
        Qt.callLater(() => {
            dialog.dispatchContext = context
            if (multiple)
                dialog.chosenFiles(files)
            else
                dialog.chosen(file)
            dialog.dispatchContext = null
        })
    }
}
