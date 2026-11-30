import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Dialog {
    id: editor
    required property var labelFor
    signal copied()
    anchors.centerIn: parent
    width: Math.min(440, parent.width - 32)
    height: Math.min(320, parent.height - 32)
    modal: true
    title: labelFor("Textkopie bearbeiten", "Edit a text copy")
    function edit(text) {
        draft.text = text
        draft.cursorPosition = draft.length
        open()
    }
    function copyDraft() {
        if (!draft.length) return
        draft.selectAll()
        draft.copy()
        accept()
    }
    onOpened: draft.forceActiveFocus()
    onAccepted: copied()
    onClosed: draft.clear()
    contentItem: ScrollView {
        TextArea {
            id: draft
            objectName: "clipboardDraft"
            Accessible.name: editor.title
            textFormat: TextEdit.PlainText
            wrapMode: TextEdit.Wrap
            Keys.onPressed: event => {
                if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && event.modifiers === Qt.ControlModifier) {
                    editor.copyDraft()
                    event.accepted = true
                }
            }
        }
    }
    footer: DialogButtonBox {
        Button {
            text: editor.labelFor("Abbrechen", "Cancel")
            onClicked: editor.reject()
        }
        Button {
            text: editor.labelFor("Kopie übernehmen", "Copy edited text")
            enabled: draft.length > 0
            onClicked: editor.copyDraft()
        }
    }
}
