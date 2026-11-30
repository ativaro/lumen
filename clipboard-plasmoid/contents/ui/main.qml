import QtQuick
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.workspace.dbus as DBus

PlasmoidItem {
    id: host
    visible: false
    Plasmoid.status: PlasmaCore.Types.HiddenStatus
    Plasmoid.backgroundHints: PlasmaCore.Types.NoBackground
    readonly property string request: Plasmoid.configuration.openRequest || ""
    property bool ready: false
    property bool externalOwner: false

    function ownerPid(name, callback, missing) {
        DBus.SessionBus.asyncCall({service: "org.freedesktop.DBus", path: "/org/freedesktop/DBus",
            iface: "org.freedesktop.DBus", member: "GetConnectionUnixProcessID", arguments: [name]},
            reply => callback(Number(reply.value.value ?? reply.value)), missing)
    }
    Component.onCompleted: identifyOwner()
    function identifyOwner() {
        ownerPid("org.kde.plasmashell", plasma => {
            ownerPid("org.kde.klipper", manager => {
                externalOwner = !Number.isFinite(plasma) || manager !== plasma
                ready = true
                consume()
            }, reply => {
                if (reply.error.name === "org.freedesktop.DBus.Error.NameHasNoOwner") {
                    externalOwner = false
                    ready = true
                    consume()
                }
            })
        }, () => {})
    }
    DBus.DBusServiceWatcher {
        watchedService: "org.kde.klipper"
        onRegisteredChanged: if (!registered && host.externalOwner) host.identifyOwner()
    }
    Loader {
        id: backend
        active: host.ready && !host.externalOwner && Plasmoid.configuration.enabledByUser
        source: "History.qml"
        onLoaded: host.consume()
        onStatusChanged: if (status === Loader.Error) host.consume()
    }
    Connections {
        target: backend.item
        function onDisableRequested() { Plasmoid.configuration.enabledByUser = false; Plasmoid.configuration.writeConfig() }
    }
    function acknowledge(nonce, state) {
        DBus.SessionBus.asyncCall({service: "org.lumen.Topbar", path: "/Topbar",
            iface: "org.lumen.Topbar", member: "ClipboardOpened", arguments: [nonce, state]})
    }
    onRequestChanged: consume()
    function consume() {
        if (!ready || !request || (!externalOwner && !backend.item && backend.status !== Loader.Error)) return
        let options
        try { options = JSON.parse(request) } catch (error) { options = null }
        Plasmoid.configuration.openRequest = ""
        Plasmoid.configuration.writeConfig()
        if (!options || !Number.isFinite(options.time) || Math.abs(Date.now() - options.time) > 10000) return
        if (externalOwner) {
            DBus.SessionBus.asyncCall({service: "org.kde.klipper", path: "/klipper",
                iface: "org.kde.klipper.klipper", member: "showKlipperPopupMenu"},
                () => acknowledge(options.nonce, "external"), () => acknowledge(options.nonce, "error"))
        } else if (!backend.item) {
            acknowledge(options.nonce, "error")
        } else {
            backend.item.showHistory(options)
            acknowledge(options.nonce, "open")
        }
    }
}
