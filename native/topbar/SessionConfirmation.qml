import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import org.kde.plasma.private.sessions 2.0 as Sessions

ColumnLayout {
    id: pane
    required property var colors
    required property var translate
    required property var session
    required property var controller
    property string action: ""
    property double check: 0
    property bool confirming: false
    property bool systemOptions: false
    property bool open: true  // false once the menu closes: nothing is asked of the session then
    readonly property bool allowed: action === "logout" ? session.canLogout
        : action === "reboot" ? session.canReboot : action === "shutdown" && session.canShutdown
    visible: action !== ""
    spacing: 16
    signal cancelled()
    signal submitted()

    function reset() {
        check = 0
        confirming = false
        systemOptions = false
        action = ""
    }
    function choose(next) {
        reset()
        action = next
        if (action !== "logout")
            check = controller.checkPowerOptions()
        Qt.callLater(function() { if (pane.visible) cancel.forceActiveFocus(Qt.TabFocusReason) })
    }
    function cancelAction() {
        reset()
        cancelled()
    }
    function confirmAction() {
        if (!visible || !allowed || check) return
        if (systemOptions) submit(Sessions.SessionManagement.ForcePrompt)
        else if (action === "logout") submit(Sessions.SessionManagement.Skip)
        else {
            confirming = true
            check = controller.checkPowerOptions()
        }
    }
    function submit(mode) {
        if (!open || !visible || !allowed) return
        const selected = action
        // No reset() here: the question stays until the menu is gone, or the start menu flashes back behind it.
        // Every opening resets (StartMenu.reset).
        if (selected === "reboot") session.requestReboot(mode)
        else if (selected === "shutdown") session.requestShutdown(mode)
        else if (selected === "logout") session.requestLogout(mode)
        submitted()
    }
    Connections {
        target: pane.controller
        function onPowerOptionsChecked(request, special) {
            if (request !== pane.check || !pane.visible) return
            pane.check = 0
            pane.systemOptions = special
            if (pane.confirming && !special)
                pane.submit(Sessions.SessionManagement.Skip)
            pane.confirming = false
        }
    }
    Keys.onEscapePressed: event => { cancelAction(); event.accepted = true }
    Loader {
        id: otherSessions
        active: pane.visible && pane.action !== "logout"
        visible: false
        sourceComponent: Component { Sessions.SessionsModel { includeOwnSession: false; includeUnusedSessions: false } }
    }
    Label {
        Layout.fillWidth: true; wrapMode: Text.Wrap; color: pane.colors.text
        text: pane.translate(pane.action === "logout" ? "Von dieser Sitzung abmelden?"
            : pane.action === "reboot" ? "Rechner neu starten?" : "Rechner ausschalten?")
        font.pixelSize: 26; font.weight: Font.Medium; Accessible.role: Accessible.Heading
    }
    Label {
        Layout.fillWidth: true; wrapMode: Text.Wrap; color: pane.colors.muted
        text: pane.translate(pane.action === "logout" ? "Deine geöffneten Anwendungen werden geschlossen."
            : "Alle Sitzungen auf diesem Rechner werden beendet. Speichere deine Arbeit.")
    }
    Label {
        Layout.fillWidth: true; wrapMode: Text.Wrap; color: pane.colors.text
        visible: !!otherSessions.item && otherSessions.item.count > 0
        text: pane.translate("Weitere Personen sind angemeldet. Auch ihre Sitzung wird beendet.")
    }
    Label {
        Layout.fillWidth: true; wrapMode: Text.Wrap; color: pane.colors.text
        visible: pane.systemOptions
        text: pane.translate("Prüfe die Systemoptionen vor dem Fortfahren.")
    }
    Flow {
        Layout.fillWidth: true; Layout.topMargin: 8; spacing: 8
        BarButton {
            id: cancel; objectName: "sessionCancel"; colors: pane.colors
            text: pane.translate("Abbrechen"); outlined: true; onClicked: pane.cancelAction()
            Keys.onReturnPressed: event => { pane.cancelAction(); event.accepted = true }
            Keys.onEnterPressed: event => { pane.cancelAction(); event.accepted = true }
        }
        BarButton {
            objectName: "sessionSubmit"; colors: pane.colors; primary: true
            enabled: pane.allowed && !pane.check
            text: pane.translate(pane.systemOptions ? "Systemoptionen öffnen …" : pane.action === "logout"
                ? "Abmelden" : pane.action === "reboot" ? "Neu starten" : "Ausschalten")
            onClicked: pane.confirmAction()
            Keys.onReturnPressed: event => { if (!event.isAutoRepeat) pane.confirmAction(); event.accepted = true }
            Keys.onEnterPressed: event => { if (!event.isAutoRepeat) pane.confirmAction(); event.accepted = true }
        }
    }
}
