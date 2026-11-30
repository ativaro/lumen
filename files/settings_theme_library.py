import shutil
from lumen_file_picker import choose_local_path
from PySide6.QtWidgets import QMenu, QInputDialog, QMessageBox, QPushButton
from lumen_i18n import tr
from settings_theme_picker import ThemePicker


class PackageThemePicker(ThemePicker):
    def __init__(self, parent):
        self.writing = False
        self.removable = {}
        self.can_manage = False
        super().__init__(parent)
        self.manage = QPushButton(tr('Verwalten'))
        self.manage.setAutoDefault(False)
        self.manage.setAccessibleName(tr(self.manage_label))
        menu = QMenu(self.manage)
        menu.setToolTipsVisible(True)
        self.install = menu.addAction(tr('Aus Datei hinzufügen …'), self.choose_package)
        self.remove = menu.addAction(tr(self.remove_label), self.confirm_removal)
        menu.addSeparator()
        self.online = menu.addAction(tr(self.online_label),
                                     lambda: parent.launch('knewstuff-dialog6', [self.store]))
        self.manage.setMenu(menu)
        self.actions.insertWidget(self.actions.count() - 1, self.manage)
        self.controls()

    def controls(self):
        super().controls()
        if not hasattr(self, 'manage'):
            return
        ready = bool(self.state and not self.busy and not self.stale and not self.state.get('locked'))
        self.manage.setEnabled(ready)
        self.install.setEnabled(ready and self.can_manage)
        selected = self.theme.currentData()
        self.remove.setEnabled(ready and self.can_manage and selected in self.removable
                               and selected != self.state.get('theme'))
        self.remove.setToolTip(tr(self.remove_hint)
                               if selected != self.state.get('theme') else tr('Wechsle zuerst zu einem anderen Design.'))
        self.online.setEnabled(ready and bool(shutil.which('knewstuff-dialog6')))

    def loaded(self, reply):
        self.can_manage = reply.get('canManage', False)
        self.removable = {row['id']: row['removal'] for row in reply.get('themes', []) if row.get('removal')}
        super().loaded(reply)

    def choose_package(self):
        formats = tr(self.package_label) + ' (*.zip *.tar *.tar.gz *.tgz *.tar.xz *.txz *.tar.bz2 *.tbz2 *.tar.zst)'
        path = choose_local_path(self, tr(self.install_title), '', formats)
        if path:
            self.change_library('install', {'path': path})

    def confirm_removal(self):
        theme = self.theme.currentData()
        token = self.removable.get(theme)
        if not token or not self.remove.isEnabled():
            return
        if QMessageBox.question(self, tr(self.remove_title),
                                tr('„{0}“ in den Papierkorb verschieben?', self.theme.currentText()),
                                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) == QMessageBox.Yes:
            self.change_library('remove', {'theme': theme, 'token': token})

    def change_library(self, operation, payload):
        self.busy = self.writing = True
        self.timer.stop()
        self.preview.cancel()
        self.controls()
        self.status.setText(tr('Stilpaket wird geprüft …') if operation == 'install' else '')
        previous = self.theme.currentData()

        def finished(reply):
            choices = reply.get('choices')
            if operation == 'install' and choices:
                # Keep the selected variant bound to the bytes inspected by the helper.
                labels = [row['name'] if row['name'] == row['id'] else f"{row['name']} ({row['id']})"
                          for row in choices]
                label, ok = QInputDialog.getItem(self, tr('Design auswählen'), tr('Dieses Paket enthält mehrere Designs.'),
                                                 labels, 0, False)
                if ok and label in labels:
                    self.change_library(operation, {**payload, 'choice': choices[labels.index(label)]['id'],
                                                    'digest': reply['digest']})
                    return
                self.writing = self.busy = False
                self.changed()
                return
            self.writing = False
            selected = reply.get('installed')
            if selected:
                message = tr('Design installiert. Mit „Übernehmen“ aktivierst du es.')
            elif reply.get('removed'):
                message = tr(self.removed_message)
            else:
                selected = previous
                reasons = {'exists': 'Ein Design mit dieser Kennung ist bereits vorhanden.',
                           'invalid-package': self.package_error,
                           'changed': 'Die Auswahl hat sich geändert. Wähle das Design erneut aus.',
                           'protected': self.protected_message,
                           'locked': 'Diese Einstellung wird zentral verwaltet.',
                           'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.'}
                message = tr(reasons.get(reply.get('error'), 'Die Stilbibliothek konnte nicht geändert werden.'))

            def refresh(catalog):
                self.loaded(catalog)
                if self.state:
                    index = self.theme.findData(selected) if selected else -1
                    if index >= 0:
                        self.theme.setCurrentIndex(index)
                    self.status.setText(message)
            self.backend.run([self.command_prefix + 'list'], refresh)
        self.backend.run([self.command_prefix + operation], finished, timeout_ms=55000, payload=payload)
