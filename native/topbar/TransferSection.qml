import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: section
    required property var windows
    required property var controller
    required property var colors
    required property var translate
    property bool watching: false
    readonly property var nativeTransfers: controller.snapshot.operations?.transfer
    readonly property var systemJobs: controller.desktopJobs
    readonly property var appProgress: controller.applicationProgress.entries
    property string cancelId: ""
    signal leave()
    spacing: 12

    function syncRows(model, rows) {
        for (let i = 0; i < rows.length; ++i) {
            const row = rows[i]
            if (i >= model.count || model.get(i).jobKey !== row.jobKey) {
                let found = i + 1
                while (found < model.count && model.get(found).jobKey !== row.jobKey) ++found
                if (found === model.count || i >= model.count) model.insert(i, row)
                else model.move(found, i, 1)
            }
            model.set(i, row)
        }
        if (model.count > rows.length) model.remove(rows.length, model.count - rows.length)
    }
    function updateApplications() {
        const jobs=systemJobs.rows || []
        const rows=watching ? appProgress.filter(entry => !(entry.fromJobs && systemJobs.rows) &&
            !jobs.some(job => job.desktopEntry.replace(/\.desktop$/, "") === entry.app)) : []
        syncRows(apps, rows.map(r => ({jobKey:r.key, app:r.app, percent:r.percent})))
    }
    onAppProgressChanged: updateApplications()
    function updateSystem() {
        const rows = watching ? (systemJobs.rows || []) : []
        if (!rows.some(row => row.id === cancelId && row.canCancel)) cancelId = ""
        syncRows(external, rows.map(row => ({jobKey:row.id, title:row.title, app:row.app, percent:row.percent,
            paused:row.paused, canPause:row.canPause, canCancel:row.canCancel})))
    }
    function updateNative() {
        const rows = watching ? (nativeTransfers?.items || []) : []
        syncRows(local, rows.map(r => ({jobKey:r.id, operation:r.action, percent:r.percent ?? -1})))
    }
    onSystemJobsChanged: { updateSystem(); updateApplications() }
    onNativeTransfersChanged: updateNative()
    onWatchingChanged: { updateSystem(); updateNative(); updateApplications() }
    ListModel { id: external }
    ListModel { id: local }
    ListModel { id: apps }

    Label {
        text: section.translate("Übertragungen")
        color: section.colors.text; font.pixelSize: 20
        Layout.fillWidth: true; wrapMode: Text.Wrap
    }
    Flow {
        spacing: 8; Layout.fillWidth: true
        BarButton { objectName: "allFileTransfers"; colors: section.colors; glyph: "folder-open"
            text: section.translate("Alle in Files"); onClicked: { section.controller.launch("transfers"); section.leave() } }
        BarButton { objectName: "openDownloads"; colors: section.colors; glyph: "folder-download"
            text: section.translate("Downloads öffnen"); onClicked: { section.controller.launch("downloads"); section.leave() } }
    }
    Repeater {
        model: local
        BarButton {
            required property string jobKey
            required property string operation
            required property int percent
            Layout.fillWidth: true
            colors: section.colors; glyph: "folder-upload"
            readonly property var names: ({"copy":"Kopieren","move":"Verschieben","download":"Download",
                "drive-upload":"Drive · Hochladen","drive-download":"Drive · Herunterladen","drive-copy":"Drive · Kopieren"})
            text: section.translate(names[operation] || "Übertragung") + (percent >= 0 ? " · " + percent + " %" : "")
            onClicked: { section.controller.launch("transfer", jobKey); section.leave() }
        }
    }
    Label {
        visible: (section.nativeTransfers?.count || 0) > local.count
        text: local.count + " / " + (section.nativeTransfers?.count || 0)
        color: section.colors.muted
    }
    Repeater {
        model: external
        ColumnLayout {
            id: task
            required property string jobKey
            required property string title
            required property string app
            required property int percent
            required property bool paused
            required property bool canPause
            required property bool canCancel
            Layout.fillWidth: true; spacing: 4
            Label {
                Layout.fillWidth: true; color: section.colors.text
                textFormat: Text.PlainText; wrapMode: Text.Wrap
                text: task.title || task.app || section.translate("Systemvorgang")
            }
            Label {
                Layout.fillWidth: true; color: section.colors.muted
                textFormat: Text.PlainText; wrapMode: Text.Wrap
                text: [task.title && task.app !== task.title ? task.app : "", task.paused ? section.translate("Angehalten") : "",
                    task.percent >= 0 ? task.percent + " %" : ""].filter(Boolean).join(" · ")
                visible: text.length > 0
            }
            ProgressBar { Layout.fillWidth: true; visible: task.percent >= 0; from: 0; to: 100; value: task.percent
                Accessible.name: task.title || task.app }
            Flow {
                Layout.fillWidth: true; spacing: 4
                BarButton { objectName: "systemJobPause_" + task.jobKey; colors: section.colors; visible: task.canPause
                    text: section.translate(task.paused ? "Fortsetzen" : "Pausieren")
                    onClicked: section.controller.jobAction(task.paused ? "resume" : "pause",task.jobKey) }
                BarButton { objectName: "systemJobCancel_" + task.jobKey; colors: section.colors; visible: task.canCancel
                    text: section.translate(section.cancelId === task.jobKey ? "Abbruch bestätigen" : "Abbrechen")
                    onClicked: {
                        if (section.cancelId === task.jobKey) { section.cancelId = ""; section.controller.jobAction("cancel", task.jobKey) }
                        else section.cancelId = task.jobKey
                    } }
                BarButton { colors: section.colors; visible: section.cancelId === task.jobKey
                    text: section.translate("Beibehalten"); onClicked: section.cancelId = "" }
            }
        }
    }
    Label {
        visible: (section.systemJobs.count || 0) > external.count
        text: external.count + " / " + (section.systemJobs.count || 0); color: section.colors.muted
    }
    Repeater {
        model: apps
        RowLayout {
            id: reported
            required property string app
            required property int percent
            readonly property var appWindow: section.windows.applicationWindow(app)
            Layout.fillWidth: true
            Label {
                objectName: "transferApp_" + reported.app
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText; color: section.colors.text
                text: (reported.appWindow?.model.AppName || reported.app) + (reported.percent >= 0 ? " · " + reported.percent + " %" : "")
            }
            BarButton { colors: section.colors; visible: !!reported.appWindow; text: section.translate("App anzeigen")
                onClicked: { const w=section.windows.applicationWindow(reported.app); if(w){ section.windows.activate(w.index); section.leave() } } }
        }
    }
    Label {
        visible: !section.systemJobs.rows || (!external.count && !local.count && !apps.count)
        text: section.translate(section.systemJobs.unavailable ? "Systemvorgänge sind gerade nicht erreichbar." :
            !section.systemJobs.rows ? "Systemvorgänge werden geladen …" : "Keine laufenden Übertragungen.")
        Layout.fillWidth: true; wrapMode: Text.Wrap; color: section.colors.muted
    }
    BarButton { colors: section.colors; visible: !!section.systemJobs.unavailable
        text: section.translate("Erneut verbinden"); onClicked: section.controller.connectJobs() }
}
