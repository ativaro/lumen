import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: panel
    required property var controller
    readonly property var t: controller.theme
    readonly property var page: controller.processList
    readonly property var action: controller.processAction
    spacing: 8
    function tx(value) { return controller.text(value) }

    component Cell: Text {
        color: panel.t.text
        font.family: panel.t.fontFamily
        font.pixelSize: panel.t.fontSize - 2
        textFormat: Text.PlainText
        elide: Text.ElideRight
    }

    RowLayout {
        Layout.fillWidth: true
        Cell { text: panel.tx('Deine Prozesse'); font.pixelSize: panel.t.fontSize; font.weight: Font.DemiBold; Layout.fillWidth: true }
        SystemButton { theme: panel.t; text: 'CPU ↓'; onClicked: panel.controller.set_sort('cpu') }
        SystemButton { theme: panel.t; text: 'RAM ↓'; onClicked: panel.controller.set_sort('memory') }
    }
    TextField {
        id: search
        objectName: 'processSearch'
        Layout.fillWidth: true
        placeholderText: panel.tx('Nach Prozessname oder PID suchen')
        Accessible.name: placeholderText
        selectByMouse: true
        font.family: panel.t.fontFamily
        font.pixelSize: panel.t.fontSize - 2
        color: panel.t.text
        placeholderTextColor: panel.t.muted
        leftPadding: 12; rightPadding: 12; topPadding: 9; bottomPadding: 9
        background: Rectangle {
            radius: panel.t.radius; color: panel.t.base
            border.width: search.activeFocus ? 2 : 1
            border.color: search.activeFocus ? panel.t.accent : panel.t.border
        }
        onTextChanged: panel.controller.search_processes(text)
        Keys.onEscapePressed: if (text.length) clear()
    }
    RowLayout {
        Layout.fillWidth: true
        Cell { text: panel.tx('Prozess'); Layout.fillWidth: true; color: panel.t.muted }
        Cell { text: 'PID'; Layout.preferredWidth: 68; horizontalAlignment: Text.AlignRight; color: panel.t.muted }
        Cell { text: 'CPU'; Layout.preferredWidth: 64; horizontalAlignment: Text.AlignRight; color: panel.t.muted }
        Cell { text: 'RAM'; Layout.preferredWidth: 90; horizontalAlignment: Text.AlignRight; color: panel.t.muted }
        Item { Layout.preferredWidth: actionWidth.implicitWidth }
    }
    // Integer model keeps each keyboard focus target alive across samples.
    Repeater {
        model: panel.page.rows.length
        delegate: RowLayout {
            id: row
            required property int index
            readonly property var entry: panel.page.rows[index] || ({})
            Layout.fillWidth: true
            Cell { text: row.entry.name || ''; Layout.fillWidth: true }
            Cell { text: row.entry.pid || ''; Layout.preferredWidth: 68; horizontalAlignment: Text.AlignRight; color: panel.t.muted }
            Cell { text: row.entry.cpu || ''; Layout.preferredWidth: 64; horizontalAlignment: Text.AlignRight }
            Cell { text: row.entry.memory || ''; Layout.preferredWidth: 90; horizontalAlignment: Text.AlignRight; color: panel.t.muted }
            SystemButton {
                property var pressedEntry
                objectName: 'processAction' + row.index
                theme: panel.t; text: panel.tx('Beenden …')
                Accessible.name: text + ' · ' + (row.entry.name || '') + ' · PID ' + (row.entry.pid || '')
                enabled: !!row.entry.manageable && panel.action.phase !== 'waiting'
                onPressed: pressedEntry = row.entry
                onCanceled: pressedEntry = undefined
                onClicked: {
                    const target = pressedEntry || row.entry
                    pressedEntry = undefined
                    if (panel.controller.select_process(target.pid, target.start)) confirm.open()
                }
            }
        }
    }
    SystemButton { id: actionWidth; visible: false; theme: panel.t; text: panel.tx('Beenden …') }
    RowLayout {
        Layout.fillWidth: true
        Cell { text: panel.page.range || ''; Layout.fillWidth: true; color: panel.t.muted }
        SystemButton { visible: panel.page.previous || panel.page.next; enabled: panel.page.previous; theme: panel.t; text: panel.tx('Zurück'); onClicked: panel.controller.page_processes(false) }
        SystemButton { visible: panel.page.previous || panel.page.next; enabled: panel.page.next; theme: panel.t; text: panel.tx('Weiter'); onClicked: panel.controller.page_processes(true) }
    }
    Cell { text: panel.tx('100 % CPU entspricht einem logischen Kern.'); color: panel.t.muted; Layout.fillWidth: true }

    Dialog {
        id: confirm
        objectName: 'processDialog'
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(460, parent.width - 32)
        modal: true; focus: true; padding: 20
        closePolicy: Popup.CloseOnEscape
        enter: Transition {}
        exit: Transition {}
        background: Rectangle { color: panel.t.base; radius: panel.t.radius; border.color: panel.t.border }
        onOpened: cancel.forceActiveFocus()
        contentItem: ColumnLayout {
            Accessible.role: Accessible.Dialog
            Accessible.name: panel.action.title || ''
            spacing: 14
            Cell { text: panel.action.title || ''; Layout.fillWidth: true; font.pixelSize: panel.t.fontSize + 2; font.weight: Font.DemiBold; wrapMode: Text.WrapAnywhere }
            Cell { objectName: 'processMessage'; text: panel.action.message || ''; Layout.fillWidth: true; wrapMode: Text.WordWrap }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                SystemButton {
                    id: cancel
                    objectName: 'processCancel'
                    theme: panel.t
                    text: ['done','waiting','pending'].includes(panel.action.phase) ? panel.tx('Schließen') : panel.tx('Abbrechen')
                    onClicked: confirm.close()
                }
                SystemButton {
                    objectName: 'processConfirm'
                    theme: panel.t
                    visible: ['confirm','pending','confirm-force'].includes(panel.action.phase)
                    text: panel.action.phase === 'confirm' ? panel.tx('Beenden') :
                          panel.action.phase === 'pending' ? panel.tx('Sofort beenden …') : panel.tx('Sofort beenden')
                    onClicked: {
                        cancel.forceActiveFocus()
                        if (panel.action.phase === 'pending') panel.controller.confirm_force()
                        else panel.controller.execute_process_action()
                    }
                }
            }
        }
    }
}
