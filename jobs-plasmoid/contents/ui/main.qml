import QtQuick
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.workspace.dbus as DBus
import org.kde.notificationmanager as N

PlasmoidItem {
    id: host
    visible: false
    Plasmoid.status: PlasmaCore.Types.HiddenStatus
    Plasmoid.backgroundHints: PlasmaCore.Types.NoBackground
    property string subscription: ""
    readonly property string instance: Date.now().toString(36) + "-" + Math.random().toString(36).slice(2)
    property string lastPacket: ""
    function send(member, args) {
        DBus.SessionBus.asyncCall({service: "org.lumen.Topbar", path: "/Topbar",
            iface: "org.lumen.Topbar", member: member, arguments: args})
    }
    Component.onCompleted: send("JobsHostReady", [])
    function stop() {
        subscription = ""
        lastPacket = ""
        expiry.stop()
        publishLater.stop()
    }
    DBus.SignalWatcher {
        service: "org.lumen.Topbar"; path: "/Topbar"; iface: "org.lumen.Topbar"
        function dbusJobControl(rawToken, rawAction, rawId) {
            const token = String(rawToken), action = String(rawAction), id = String(rawId)
            if (!token) return
            if (action === "watch") {
                expiry.restart()
                if (host.subscription !== token) host.lastPacket = ""
                host.subscription = token
                host.publishLaterStart()
                return
            }
            if (token !== host.subscription) return
            if (action === "stop") host.stop()
            else host.applyAction(action, id)
        }
    }
    Timer { id: expiry; interval: 12000; onTriggered: host.stop() }
    Timer { id: publishLater; interval: 80; onTriggered: host.publish() }
    function publishLaterStart() {
        if (subscription && !publishLater.running) publishLater.start()
    }
    N.Notifications {
        id: jobs
        showNotifications: false
        showJobs: host.subscription !== ""
        showExpired: false
        showDismissed: true
        showAddedDuringInhibition: true
        groupMode: N.Notifications.GroupDisabled
        onCountChanged: host.publishLaterStart()
        onDataChanged: host.publishLaterStart()
        onModelReset: host.publishLaterStart()
        onRowsMoved: host.publishLaterStart()
    }
    function key(idx) { return instance + "/" + jobs.data(idx, N.Notifications.IdRole) }
    function publish() {
        if (!subscription) return
        const rows = []
        let count = 0
        for (let i = 0; i < jobs.rowCount(); ++i) {
            const idx = jobs.index(i, 0)
            const job = jobs.data(idx, N.Notifications.JobDetailsRole)
            if (!job || job.state === N.Notifications.JobStateStopped) continue
            ++count
            if (rows.length === 50) continue
            rows.push({id: key(idx), title: String(job.summary || "").slice(0, 180),
                app: String(job.applicationName || "").slice(0, 80), desktopEntry: String(job.desktopEntry || "").slice(0, 190),
                percent: job.totalBytes || job.percentage > 0 ? Math.min(100, job.percentage) : -1,
                paused: job.state === N.Notifications.JobStateSuspended,
                canPause: job.suspendable, canCancel: job.killable})
        }
        const packet = JSON.stringify({count: count, rows: rows})
        if (packet !== lastPacket) {
            lastPacket = packet
            send("SetDesktopJobs", [subscription, packet])
        }
    }
    function applyAction(action, id) {
        for (let i = 0; i < jobs.rowCount(); ++i) {
            const idx = jobs.index(i, 0)
            if (key(idx) !== id) continue
            const job = jobs.data(idx, N.Notifications.JobDetailsRole)
            if (!job || job.state === N.Notifications.JobStateStopped) return
            if (action === "pause" && job.suspendable && job.state === N.Notifications.JobStateRunning) jobs.suspendJob(idx)
            if (action === "resume" && job.suspendable && job.state === N.Notifications.JobStateSuspended) jobs.resumeJob(idx)
            if (action === "cancel" && job.killable) jobs.killJob(idx)
            return
        }
    }
}
