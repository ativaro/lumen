import QtQuick
import QtQuick.Window
import QtQuick.Controls
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

Popup {
    id: menu
    required property var colors
    required property var controller
    required property var windows
    required property var notifications
    required property var translate
    required property double now
    property string page:"status"
    property string section:"decision"
    property string clipboardState:""
    onClosed: clipboardState = ""
    signal clipboardHelpRequested()
    function openClipboard(enable, shortcut = false) {
        if (controller.openClipboard(enable))
            clipboardState = shortcut ? "shortcut-loading" : "loading"
    }
    function clipboardShortcut() {
        if (visible && page === "clipboard") {
            close()
            return
        }
        openClipboard(false, true)
    }
    Connections {
        target: menu.controller
        function onClipboardResult(state) {
            const shortcut = menu.clipboardState === "shortcut-loading"
            if (!shortcut && (!menu.visible || menu.clipboardState !== "loading")) return
            menu.clipboardState = state
            if (state === "open" || state === "external") {
                if (menu.visible) menu.close()
            } else if (shortcut) {
                menu.clipboardHelpRequested()
                Qt.callLater(() => (state === "setup" ? enableClipboardButton : openClipboardButton).forceActiveFocus(Qt.ShortcutFocusReason))
            }
        }
    }
    readonly property bool watchingJobs: visible && page === "status" && section === "operations"
    property var transferWindow: null
    onWatchingJobsChanged: {
        if (watchingJobs) {
            transferWindow = menu.contentItem.Window.window
            controller.watchJobs(transferWindow, true)
        } else if (transferWindow) {
            controller.watchJobs(transferWindow, false)
            transferWindow = null
        }
    }
    property real heightLimit:600
    property bool connected:false
    readonly property bool narrow:width<650
    readonly property var activity:controller.snapshot.activity||({})
    readonly property var focusState:activity.focus||({state:"off",remaining:0,end:0})
    readonly property int seconds:focusState.end?Math.max(0,Math.ceil(focusState.end-now/1000)):focusState.remaining||0
    readonly property bool quiet:notifications.notificationsInhibitedUntil.getTime()>now
    readonly property var player:controller.players.find(p=>p.id===controller.currentPlayer)||controller.players[0]||null
    readonly property bool clipboardOnly: page === "clipboard"
    readonly property string title:clipboardOnly?translate("Zwischenablage"):page==="windows"?translate("Deine offenen Fenster"):page==="recent"?translate("Dort weitermachen"):translate("Auf einen Blick")
    popupType:Popup.Item;focus:true;padding:24
    closePolicy:Popup.CloseOnEscape|Popup.CloseOnPressOutsideParent
    height:Math.min(implicitHeight,heightLimit)
    background:Rectangle {color:menu.connected?"transparent":menu.colors.window;radius:menu.colors.radius||10;border.color:menu.connected?"transparent":menu.colors.border
        Rectangle {visible:menu.connected;anchors.top:parent.top;width:parent.width;height:1;color:menu.colors.border}}
    onOpened:if(!clipboardOnly){controller.inspect(page==="recent"?"recent":"activity");controller.refreshMedia()}
    onPageChanged:if(opened && !clipboardOnly)controller.inspect(page==="recent"?"recent":"activity")
    signal geometryUpdated()
    onVisibleChanged:geometryUpdated()
    onHeightChanged:geometryUpdated()
    function revealFocus(){
        const focused=menu.contentItem.Window.window?.activeFocusItem,viewport=scroll.contentItem
        if(!focused||!viewport)return
        let ancestor=focused.parent
        while(ancestor&&ancestor!==viewport)ancestor=ancestor.parent
        if(!ancestor)return
        const top=focused.mapToItem(viewport,0,0).y
        const delta=top<8?top-8:top+focused.height>viewport.height-8?top+focused.height-viewport.height+8:0
        viewport.contentY=Math.max(0,Math.min(Math.max(0,viewport.contentHeight-viewport.height),viewport.contentY+delta))
    }
    Connections {target:menu.contentItem.Window.window;function onActiveFocusItemChanged(){Qt.callLater(menu.revealFocus)}}
    Connections {target:menu.controller;function onControlFinished(action,value){if(menu.opened && !menu.clipboardOnly && !action.endsWith(":inspect"))menu.controller.inspect(menu.page==="recent"?"recent":"activity")}}
    Timer {interval:5000;running:menu.opened && !menu.clipboardOnly;repeat:true;onTriggered:menu.controller.inspect(menu.page==="recent"?"recent":"activity")}
    contentItem:ScrollView {
        id:scroll;clip:true;contentWidth:availableWidth;implicitHeight:body.implicitHeight
        ColumnLayout {
            id:body;width:scroll.availableWidth;spacing:20
            RowLayout {Layout.fillWidth:true
                Label {text:menu.title;color:menu.colors.text;font.pixelSize:20;font.weight:Font.Medium;Layout.fillWidth:true;wrapMode:Text.Wrap}
                BarButton {colors:menu.colors;glyph:"window-close";iconOnly:true;text:menu.translate("Schließen");onClicked:menu.close()}
            }
            GridLayout {visible:menu.page==="windows";Layout.fillWidth:true;columns:menu.narrow?1:3;columnSpacing:16;rowSpacing:12
                Repeater {model:menu.windows.windowModel
                    Frame {required property var model;required property int index;id:windowFrame
                        visible:!!model.IsWindow;Layout.fillWidth:true;Layout.preferredWidth:0;Layout.maximumWidth:menu.narrow?body.width:(body.width-32)/3;Layout.preferredHeight:126;padding:0
                        background:Rectangle {color:menu.colors.base;radius:menu.colors.radius||10;border.color:menu.windows.activeWindow?.index===windowFrame.index?menu.colors.accent:menu.colors.border}
                        BarButton {objectName:"overviewWindow_"+windowFrame.index;anchors.fill:parent;anchors.margins:6;colors:menu.colors
                        text:String(windowFrame.model.display||windowFrame.model.AppName||"")
                        contentItem:Column {spacing:12;width:parent.width
                            Kirigami.Icon {source:windowFrame.model.decoration;width:24;height:24;color:menu.colors.text}
                            Label {text:String(windowFrame.model.AppName||"");color:menu.colors.muted;width:parent.width;elide:Text.ElideRight;textFormat:Text.PlainText}
                            Label {text:String(windowFrame.model.display||"");color:menu.colors.text;width:parent.width;elide:Text.ElideRight;textFormat:Text.PlainText}
                        }
                        onClicked:{menu.windows.activate(windowFrame.index);menu.close()}}
                    }
                }
                Label {visible:menu.windows.windowModel.count===0;text:menu.translate("Keine offenen Fenster.");color:menu.colors.muted;Layout.fillWidth:true}
            }
            ColumnLayout {visible:menu.page==="recent" || menu.clipboardOnly;Layout.fillWidth:true;Layout.maximumWidth:800;Layout.alignment:Qt.AlignHCenter;spacing:8
                BarButton {
                    id: openClipboardButton
                    visible: !menu.clipboardOnly || menu.clipboardState === "error"
                    objectName: "openClipboardButton"
                    colors: menu.colors
                    glyph: "edit-paste"
                    text: menu.translate("Zwischenablage öffnen")
                    enabled: menu.clipboardState !== "loading" && menu.clipboardState !== "shortcut-loading"
                    onClicked: menu.openClipboard(false)
                }
                Label {
                    visible: menu.clipboardState === "setup" || menu.clipboardState === "error"
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    color: menu.colors.muted
                    text: menu.translate(menu.clipboardState === "error" ? "Der lokale Verlauf ist gerade nicht erreichbar." :
                        "Plasma merkt sich kopierte Inhalte auf diesem Rechner. Ob sie nach der Abmeldung erhalten bleiben, bestimmst du in den Verlaufseinstellungen.")
                }
                BarButton {
                    id: enableClipboardButton
                    objectName: "enableClipboardButton"
                    visible: menu.clipboardState === "setup"
                    colors: menu.colors
                    primary: true
                    text: menu.translate("Lokalen Verlauf verwenden")
                    onClicked: menu.openClipboard(true)
                }
            }
            ColumnLayout {visible:menu.page==="recent";Layout.fillWidth:true;Layout.maximumWidth:800;Layout.alignment:Qt.AlignHCenter;spacing:8
                Label {text:menu.translate("Geöffnete Inhalte");color:menu.colors.muted;Layout.fillWidth:true}
                Repeater {model:menu.page==="recent"?menu.windows.windowModel:null
                    BarButton {required property var model;required property int index;colors:menu.colors;visible:!!model.IsWindow;Layout.fillWidth:true;text:String(model.display||model.AppName||"");glyph:model.decoration;onClicked:{menu.windows.activate(index);menu.close()}}
                }
                Label {text:menu.translate("Zuletzt verwendete Inhalte");color:menu.colors.muted;Layout.topMargin:12;Layout.fillWidth:true}
                Repeater {model:menu.controller.details.recent?.items||[]
                    BarButton {required property var modelData;required property int index;objectName:"recentContent_"+index;colors:menu.colors;Layout.fillWidth:true;text:modelData.title;glyph:modelData.icon||"text-x-generic";enabled:!menu.controller.controlBusy
                        onClicked:menu.controller.systemAction("recent","open",modelData.target)}
                }
                Label {visible:!(menu.controller.details.recent?.items||[]).length;text:menu.translate("Noch keine zuletzt verwendeten Inhalte.");color:menu.colors.muted;Layout.fillWidth:true;wrapMode:Text.Wrap}
            }
            GridLayout {visible:menu.page==="status";Layout.fillWidth:true;Layout.maximumWidth:920;Layout.alignment:Qt.AlignHCenter;columns:menu.narrow?1:2;columnSpacing:32;rowSpacing:20
                ColumnLayout {Layout.fillWidth:true;Layout.minimumWidth:0;spacing:16
                    ColumnLayout {visible:menu.section==="decision";Layout.fillWidth:true;spacing:12
                        Label {text:menu.translate("Deine Entscheidung ist gefragt");color:menu.colors.text;font.pixelSize:20;wrapMode:Text.Wrap;Layout.fillWidth:true}
                        Repeater {model:menu.activity.decisions||[]
                            BarButton {required property var modelData;required property int index;objectName:"reviewDecision_"+index;colors:menu.colors;monochrome:true;Layout.fillWidth:true;text:modelData.title;glyph:"help-about";enabled:!menu.controller.controlBusy;onClicked:menu.controller.systemAction("activity","decision",modelData.id)}
                        }
                        Label {text:menu.activity.decisionError||menu.translate((menu.activity.decisions||[]).length?"In Lumen prüfen und dort entscheiden.":"Keine offenen Freigaben.");color:menu.colors.muted;wrapMode:Text.Wrap;Layout.fillWidth:true}
                    }
                    ColumnLayout {visible:menu.section==="focus";Layout.fillWidth:true;spacing:12
                        Label {text:menu.translate("In Ruhe weiterarbeiten");color:menu.colors.text;font.pixelSize:20;wrapMode:Text.Wrap;Layout.fillWidth:true}
                        Label {text:menu.focusState.state==="off"?"25:00":Math.floor(menu.seconds/60).toString().padStart(2,"0")+":"+(menu.seconds%60).toString().padStart(2,"0");color:menu.colors.text;font.pixelSize:32;font.weight:Font.Medium}
                        Label {text:menu.translate(menu.focusState.state==="paused"?"Fokuszeit pausiert":menu.focusState.state==="running"&&menu.seconds?"Fokuszeit aktiv":menu.focusState.state==="off"?"Eine konzentrierte Runde für deine aktuelle Arbeit.":"Fokuszeit beendet");color:menu.colors.muted;wrapMode:Text.Wrap;Layout.fillWidth:true}
                        Flow {Layout.fillWidth:true;spacing:8
                            BarButton {objectName:"focusToggleButton";colors:menu.colors;primary:true;enabled:!menu.controller.controlBusy;text:menu.translate(menu.focusState.state==="running"&&menu.seconds?"Pausieren":menu.focusState.state==="paused"?"Fortsetzen":"Fokus starten");glyph:menu.focusState.state==="running"&&menu.seconds?"media-playback-pause":"media-playback-start";onClicked:menu.controller.systemAction("activity","focus:"+(menu.focusState.state==="running"&&menu.seconds?"pause":menu.focusState.state==="paused"?"resume":"start"))}
                            BarButton {objectName:"focusStopButton";visible:menu.focusState.state!=="off";colors:menu.colors;text:menu.translate("Beenden");enabled:!menu.controller.controlBusy;onClicked:menu.controller.systemAction("activity","focus:stop")}
                        }
                    }
                    ColumnLayout {visible:menu.section==="dnd";Layout.fillWidth:true;spacing:12
                        Label {text:menu.translate("Nicht stören");color:menu.colors.text;font.pixelSize:20;Layout.fillWidth:true}
                        Label {text:menu.translate("Popups pausieren für eine Stunde. Mitteilungen bleiben im Verlauf; Freigaben bleiben erreichbar.");color:menu.colors.muted;wrapMode:Text.Wrap;Layout.fillWidth:true}
                        BarButton {objectName:"dndToggleButton";colors:menu.colors;monochrome:true;checkable:true;checked:menu.quiet;text:menu.translate(menu.quiet?"Nicht stören beenden":"Nicht stören aktivieren");glyph:"notifications-disabled";onClicked:{menu.notifications.notificationsInhibitedUntil=menu.quiet?new Date(0):new Date(Date.now()+3600000);menu.notifications.save()}}
                    }
                    ColumnLayout {visible:menu.section==="media";Layout.fillWidth:true;spacing:12
                        Label {text:menu.translate("Wiedergabe");color:menu.colors.text;font.pixelSize:20;Layout.fillWidth:true}
                        Label {text:menu.player?.title||menu.translate("Keine aktive Wiedergabe");textFormat:Text.PlainText;color:menu.colors.text;wrapMode:Text.Wrap;Layout.fillWidth:true}
                        Label {text:menu.player?[menu.player.artist,menu.player.app].filter(Boolean).join(" · "):menu.translate("Player mit MPRIS-Unterstützung erscheinen hier.");textFormat:Text.PlainText;color:menu.colors.muted;wrapMode:Text.Wrap;Layout.fillWidth:true}
                        Flow {visible:!!menu.player;Layout.fillWidth:true;spacing:8
                            BarButton {objectName:"mediaPreviousButton";colors:menu.colors;text:menu.translate("Vorheriger Titel");glyph:"media-skip-backward";enabled:!!menu.player?.control&&!!menu.player.previous;onClicked:menu.controller.mediaAction(menu.player.id,"Previous")}
                            BarButton {objectName:"mediaPlayButton";colors:menu.colors;primary:true;text:menu.translate(menu.player?.playing?"Pausieren":"Abspielen");glyph:menu.player?.playing?"media-playback-pause":"media-playback-start";enabled:!!menu.player?.control&&!!(menu.player.playing?menu.player.pause:menu.player.play);onClicked:menu.controller.mediaAction(menu.player.id,"PlayPause")}
                            BarButton {objectName:"mediaNextButton";colors:menu.colors;text:menu.translate("Nächster Titel");glyph:"media-skip-forward";enabled:!!menu.player?.control&&!!menu.player.next;onClicked:menu.controller.mediaAction(menu.player.id,"Next")}
                        }
                        Repeater {model:menu.controller.players.length>1?menu.controller.players:[]
                            BarButton {required property var modelData;colors:menu.colors;Layout.fillWidth:true;text:modelData.app;highlighted:menu.player?.id===modelData.id;onClicked:menu.controller.selectPlayer(modelData.id)}
                        }
                    }
                    ColumnLayout {visible:menu.section==="update";Layout.fillWidth:true;spacing:12
                        Label {text:menu.translate(menu.activity.update?.pending?"Lumen-Update bereit":"Lumen-Updates");color:menu.colors.text;font.pixelSize:20;Layout.fillWidth:true;wrapMode:Text.Wrap}
                        Label {text:menu.activity.update?.notes||menu.translate("Im Updater prüfen und die gewünschten Komponenten auswählen.");textFormat:Text.PlainText;color:menu.colors.muted;wrapMode:Text.Wrap;Layout.fillWidth:true}
                        BarButton {objectName:"openUpdaterButton";colors:menu.colors;text:menu.translate("Im Updater ansehen");glyph:"system-software-update";enabled:!menu.controller.controlBusy;onClicked:menu.controller.systemAction("activity","update")}
                    }
                    ColumnLayout {visible:menu.section==="operations";Layout.fillWidth:true;spacing:12
                        TransferSection { Layout.fillWidth:true; windows:menu.windows; controller:menu.controller; colors:menu.colors; translate:menu.translate
                            watching: menu.watchingJobs; onLeave: menu.close() }
                        BarButton {visible:!!menu.controller.snapshot.operations?.audio;colors:menu.colors;text:menu.translate("Aufnahme in Audio Studio");glyph:"media-record";onClicked:menu.controller.launch("app","meetings")}
                    }
                }
                ColumnLayout {Layout.fillWidth:menu.narrow;Layout.preferredWidth:menu.narrow?-1:210;Layout.alignment:Qt.AlignTop;spacing:4
                    Repeater {model:[{id:"decision",label:"Freigabe",icon:"help-about"},{id:"focus",label:"Fokuszeit",icon:"chronometer"},{id:"dnd",label:"Nicht stören",icon:"notifications-disabled"},{id:"media",label:"Wiedergabe",icon:"media-playback-start"},{id:"update",label:"Updates",icon:"system-software-update"}]
                        BarButton {required property var modelData;objectName:"activitySection_"+modelData.id;colors:menu.colors;monochrome:true;Layout.fillWidth:true;text:menu.translate(modelData.label);glyph:modelData.icon;highlighted:menu.section===modelData.id;onClicked:menu.section=modelData.id}
                    }
                    BarButton {objectName:"activitySection_operations";colors:menu.colors;Layout.fillWidth:true;text:menu.translate("Übertragungen");glyph:"folder-download";highlighted:menu.section==="operations";onClicked:menu.section="operations"}
                }
            }
            Label {visible:!!menu.controller.error;text:menu.translate(menu.controller.error);color:menu.colors.text;wrapMode:Text.Wrap;Layout.fillWidth:true;textFormat:Text.PlainText}
        }
    }
}
