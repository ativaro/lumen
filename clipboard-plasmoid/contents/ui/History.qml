pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Window
import QtQuick.Controls
import QtQuick.Layouts
import org.kde.kitemmodels as Models
import org.kde.plasma.private.clipboard as Clipboard
import org.kde.kirigami as Kirigami

Item {
    id: root
    // Plasma owns the history, MIME payloads, exclusions and persistence policy.
    Clipboard.KlipperInterface { id: manager }
    Clipboard.HistoryModel { id: history }
    signal disableRequested()
    property var options: ({})
    function label(de, en) { return options.language === "en" ? en : de }
    function showHistory(settings) {
        options = settings
        if (dialog.visible) { dialog.close(); return }
        dialog.show()
        dialog.raise()
        dialog.requestActivate()
        search.forceActiveFocus()
    }
    ApplicationWindow {
        id: dialog
        objectName: "lumenClipboardWindow"
        title: root.label("Zwischenablage", "Clipboard")
        width: Math.min(480, screen ? screen.desktopAvailableWidth : 480)
        height: Math.min(472, screen ? screen.desktopAvailableHeight : 472)
        visible: false
        color: palette.window
        palette.window: root.options.colors?.window || systemColors.window
        palette.windowText: root.options.colors?.text || systemColors.windowText
        palette.buttonText: palette.windowText
        palette.placeholderText: root.options.colors?.muted || systemColors.placeholderText
        palette.text: palette.windowText
        palette.button: palette.window
        palette.base: root.options.colors?.base || systemColors.base
        palette.highlight: root.options.colors?.accent || systemColors.highlight
        palette.highlightedText: root.options.colors?.onAccent || systemColors.highlightedText
        SystemPalette { id: systemColors }
        onVisibleChanged: if (!visible) {
            editor.close()
            removal.close()
            search.clear()
            favorites.checked = false
        }
        Shortcut { sequence: "Escape"; enabled: dialog.visible && !editor.visible && !removal.visible && !more.visible && !rows.activeMenu?.visible; onActivated: dialog.close() }
        Shortcut {
            sequence: "Alt+F"
            enabled: dialog.visible && favorites.visible && !editor.visible && !removal.visible && !more.visible && !rows.activeMenu?.visible
            onActivated: { favorites.toggle(); search.forceActiveFocus() }
        }
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 16
            spacing: 8
            RowLayout {
                Layout.fillWidth: true
                TextField {
                    id: search
                    objectName: "clipboardSearch"
                    Layout.fillWidth: true
                    placeholderText: root.label("Verlauf durchsuchen …", "Search history…")
                    Accessible.name: placeholderText
                    onTextChanged: rows.currentIndex = 0
                    Keys.onDownPressed: {
                        rows.forceActiveFocus(Qt.TabFocusReason)
                        if (rows.count) rows.currentIndex = 0
                    }
                    onAccepted: rows.choose()
                }
                ToolButton {
                    id: favorites
                    objectName: "clipboardFavorites"
                    visible: typeof history.starredOnly !== "undefined"
                    text: root.label("Favoriten", "Favorites")
                    checkable: true
                    Accessible.description: root.label("Nur markierte Einträge anzeigen", "Show starred entries only")
                    ToolTip.visible: hovered
                    ToolTip.text: Accessible.description + " (Alt+F)"
                    onCheckedChanged: rows.currentIndex = 0
                }
            }
            Models.KSortFilterProxyModel {
                id: marked
                sourceModel: dialog.visible ? history : null
                filterRoleName: "starred"
                filterString: favorites.checked ? "true" : ""
            }
            ListView {
                id: rows
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                keyNavigationEnabled: true
                ScrollBar.vertical: ScrollBar {}
                model: Models.KSortFilterProxyModel {
                    sourceModel: marked
                    filterRoleName: "display"
                    filterString: search.text
                    filterCaseSensitivity: Qt.CaseInsensitive
                }
                property var activeMenu: null
                function choose() {
                    if (currentItem) {
                        history.moveToTop(currentItem.uuid)
                        dialog.close()
                    }
                }
                Keys.onReturnPressed: choose()
                Keys.onEnterPressed: choose()
                Keys.onPressed: event => handleActionKey(event)
                function handleActionKey(event) {
                    if (!currentItem) return
                    switch (event.key) {
                    case Qt.Key_F2:
                        if (currentItem.type !== 2) return
                        currentItem.editCopy()
                        break
                    case Qt.Key_Delete: currentItem.confirmRemoval(); break
                    case Qt.Key_Space:
                        if (!favorites.visible) return
                        currentItem.toggleStar()
                        break
                    case Qt.Key_Right:
                    case Qt.Key_Menu: currentItem.openActions(); break
                    default: return
                    }
                    event.accepted = true
                }
                delegate: ItemDelegate {
                    id: row
                    required property var model
                    required property string uuid
                    required property int type
                    Keys.onPressed: event => rows.handleActionKey(event)
                    function editCopy() { editor.edit(String(model.display)) }
                    function toggleStar() { model.starred = !model.starred }
                    function confirmRemoval() { removal.ask(uuid, text) }
                    function openActions() { actions.open() }
                    width: ListView.view.width
                    highlighted: ListView.isCurrentItem && rows.activeFocus
                    text: type === 4 ? root.label("Bild", "Image") : String(model.display || "").slice(0, 240).replace(/\s+/g, " ")
                    Accessible.name: favorites.visible && model.starred === true ? text + " · " + root.label("Favorit", "Favorite") : text
                    contentItem: RowLayout {
                        spacing: 12
                        Kirigami.Icon {
                            visible: row.type !== 4
                            source: row.type === 8 ? "folder-symbolic" : "text-x-generic-symbolic"
                            isMask: true
                            color: row.highlighted ? dialog.palette.highlightedText : dialog.palette.text
                            implicitWidth: 20; implicitHeight: 20
                        }
                        Image {
                            visible: row.type === 4
                            source: visible ? row.model.decoration : ""
                            sourceSize: Qt.size(48, 48)
                            Layout.preferredWidth: 32
                            Layout.preferredHeight: 32
                            fillMode: Image.PreserveAspectFit
                            asynchronous: true
                            cache: false
                        }
                        Kirigami.Icon {
                            visible: favorites.visible && row.model.starred === true
                            source: "starred"
                            isMask: true
                            color: row.highlighted ? dialog.palette.highlightedText : dialog.palette.text
                            implicitWidth: 16; implicitHeight: 16
                            Accessible.name: root.label("Favorit", "Favorite")
                        }
                        Label {
                            color: row.highlighted ? dialog.palette.highlightedText : dialog.palette.text
                            text: row.text
                            textFormat: Text.PlainText
                            elide: Text.ElideRight
                            Layout.fillWidth: true
                        }
                        ToolButton {
                            icon.name: "overflow-menu"
                            text: root.label("Eintragsaktionen", "Item actions")
                            display: AbstractButton.IconOnly
                            Accessible.name: text + " · " + row.text
                            ToolTip.text: text
                            ToolTip.visible: hovered
                            onClicked: actions.open()
                            Menu {
                                id: actions
                                onOpened: rows.activeMenu = actions
                                onClosed: if (rows.activeMenu === actions) rows.activeMenu = null
                                MenuItem {
                                    visible: favorites.visible
                                    height: visible ? implicitHeight : 0
                                    text: row.model.starred === true ? root.label("Aus Favoriten entfernen", "Remove from favorites") : root.label("Als Favorit merken", "Add to favorites")
                                    onTriggered: row.toggleStar()
                                }
                                MenuItem {
                                    visible: row.type === 2
                                    height: visible ? implicitHeight : 0
                                    text: root.label("Textkopie bearbeiten …", "Edit a text copy…")
                                    onTriggered: row.editCopy()
                                }
                                MenuItem {
                                    text: root.label("Aus Verlauf entfernen …", "Remove from history…")
                                    onTriggered: row.confirmRemoval()
                                }
                            }
                        }
                    }
                    onClicked: { history.moveToTop(uuid); dialog.close() }
                }
                Label {
                    anchors.centerIn: parent
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    visible: !rows.count
                    text: search.text ? root.label("Keine Treffer.", "No matches.") :
                        favorites.checked ? root.label("Noch keine Favoriten.", "No favorites yet.") :
                        root.label("Kopierte Inhalte erscheinen hier.", "Copied items appear here.")
                }
            }
            RowLayout {
                Button {
                    text: root.label("Verlauf einstellen", "History settings")
                    onClicked: { dialog.close(); manager.configure() }
                }
                ToolButton {
                    text: root.label("Mehr", "More")
                    onClicked: more.open()
                    Menu {
                        id: more
                        MenuItem {
                            text: root.label("In Lumen deaktivieren", "Disable in Lumen")
                            onTriggered: { dialog.close(); Qt.callLater(root.disableRequested) }
                        }
                    }
                }
            }
        }
        CopyEditor {
            id: editor
            parent: Overlay.overlay
            labelFor: root.label
            onCopied: dialog.close()
        }
        Dialog {
            id: removal
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: Math.min(400, parent.width - 32)
            modal: true
            title: root.label("Eintrag entfernen?", "Remove entry?")
            property string targetUuid: ""
            function ask(uuid, summary) {
                targetUuid = uuid
                entry.text = summary
                open()
            }
            onOpened: cancelRemoval.forceActiveFocus()
            onClosed: { targetUuid = ""; entry.text = "" }
            contentItem: Label {
                id: entry
                wrapMode: Text.Wrap
                maximumLineCount: 3
                elide: Text.ElideRight
                textFormat: Text.PlainText
            }
            footer: DialogButtonBox {
                Button { id: cancelRemoval; text: root.label("Abbrechen", "Cancel"); onClicked: removal.reject() }
                Button {
                    text: root.label("Entfernen", "Remove")
                    onClicked: { history.remove(removal.targetUuid); removal.accept() }
                }
            }
        }
    }
}
