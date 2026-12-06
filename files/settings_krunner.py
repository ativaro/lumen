"""Manage the modules used by Plasma's KRunner search."""
from collections import Counter
import json

from PySide6.QtCore import QEvent, QProcess, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QBoxLayout, QDialog, QHeaderView, QHBoxLayout, QLabel,
    QLineEdit, QMenu, QPushButton, QSizePolicy, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from desktop_design import AppHeader, PAGE_MARGIN
from lumen_i18n import tr
from settings_process import SettingsProcess


def catalogue(reply):
    rows = reply.get('modules')
    if not isinstance(rows, list):
        return None
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(field), str)
                for field in ('id', 'name', 'description', 'icon')):
            return None
        if not row['id'] or row['id'] in result or not all(isinstance(row.get(field), bool)
                for field in ('enabled', 'immutable')):
            return None
        result[row['id']] = row
    return result


def favorite_order(reply):
    order = reply.get('favorites')
    if (isinstance(reply.get('favoritesWritable'), bool) and isinstance(order, list)
            and all(isinstance(key, str) for key in order)):
        return order
    return None


class KRunnerModules(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr('KRunner-Module'))
        self.setWindowModality(Qt.WindowModal)
        self.worker = SettingsProcess(self, 'lumen-runner-modules')
        self.rows = {}
        self.favorites = None
        self.ranks = {}
        self.favorites_writable = False
        self.operation = ''
        self.from_expert = False
        self.success_id = None
        self.feedback_timer = QTimer(self, singleShot=True, interval=3000)
        self.feedback_timer.timeout.connect(lambda: self.message(''))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(12)
        layout.addWidget(AppHeader(self.windowTitle(),
            tr('Diese Module liefern Treffer in der Plasma-Suche. Die Lumen-Suche hat eigene Suchquellen.')))
        self.search = QLineEdit(clearButtonEnabled=True)
        self.search.setAccessibleName(tr('KRunner-Module durchsuchen'))
        self.search.setPlaceholderText(tr('Module suchen …'))
        self.refresh = QPushButton(tr('Aktualisieren'))
        search_actions = QHBoxLayout()
        search_actions.addWidget(self.search, 1)
        search_actions.addWidget(self.refresh)
        layout.addLayout(search_actions)
        self.plugins = QTreeWidget()
        self.plugins.setAccessibleName(tr('Installierte KRunner-Module'))
        self.plugins.setRootIsDecorated(False)
        self.plugins.setUniformRowHeights(True)
        self.plugins.setHeaderLabels([tr('Suchmodul'), tr('Status'), tr('Priorität')])
        self.plugins.header().setStretchLastSection(False)
        self.plugins.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.plugins.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.plugins.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.plugins.setColumnHidden(2, True)
        layout.addWidget(self.plugins, 1)
        self.detail = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.detail)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.toggle = QPushButton()
        self.favorite = QPushButton(tr('Favoriten'))
        self.favorite.setObjectName('krunnerFavorites')
        menu = QMenu(self.favorite)
        self.favorite.setMenu(menu)
        self.favorite_actions = {}
        for change, text in [('add', tr('Zu Favoriten hinzufügen')), ('up', tr('Höhere Priorität')),
                             ('down', tr('Niedrigere Priorität')), ('remove', tr('Aus Favoriten entfernen'))]:
            action = menu.addAction(text)
            action.setObjectName('krunnerFavorite' + change.title())
            action.triggered.connect(lambda _checked=False, change=change: self.change_favorite(change))
            self.favorite_actions[change] = action
        actions.addWidget(self.toggle)
        actions.addWidget(self.favorite)
        actions.addStretch()
        layout.addLayout(actions)
        footer = QWidget()
        footer.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.footer = QBoxLayout(QBoxLayout.LeftToRight, footer)
        self.footer.setContentsMargins(0, 0, 0, 0)
        self.expert = QPushButton(tr('Moduleinstellungen in KDE …'))
        self.expert.setToolTip(tr('Modulspezifische Einstellungen öffnen.'))
        self.close_button = QPushButton(tr('Schließen'))
        self.footer.addWidget(self.expert)
        self.footer.addStretch()
        self.footer.addWidget(self.close_button)
        layout.addWidget(footer)
        for button in (self.toggle, self.favorite, self.refresh, self.expert, self.close_button):
            button.setAutoDefault(False)
        self.plugins.currentItemChanged.connect(self.selection)
        self.search.textChanged.connect(self.filter)
        self.toggle.clicked.connect(self.change_module)
        self.refresh.clicked.connect(self.load)
        self.expert.clicked.connect(self.open_expert)
        self.close_button.clicked.connect(self.reject)
        self.resize(540, 510)
        self.search.setFocus()
        self.load()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = event.size().width()
        widest = max(self.expert.sizeHint().width(), self.close_button.sizeHint().width())
        margin = min(PAGE_MARGIN, max(0, (width - widest) // 2))
        self.layout().setContentsMargins(margin, PAGE_MARGIN, margin, PAGE_MARGIN)
        needed = self.expert.sizeHint().width() + self.close_button.sizeHint().width() + 2 * self.footer.spacing()
        self.footer.setDirection(QBoxLayout.TopToBottom if width - 2 * margin < needed else QBoxLayout.LeftToRight)

    def current_id(self):
        item = self.plugins.currentItem()
        return item.data(0, Qt.UserRole) if item and not item.isHidden() else None

    def selection(self):
        selected = self.current_id()
        row = self.rows.get(selected)
        if self.success_id and self.success_id != selected:
            self.message('')
        self.toggle.setText(tr('Ausschalten') if row and row['enabled'] else tr('Einschalten'))
        self.toggle.setEnabled(bool(row and not row['immutable'] and not self.operation))
        self.favorite.setVisible(self.favorites is not None)
        self.favorite.setEnabled(bool(row and self.favorites_writable and not self.operation))
        for change, action in self.favorite_actions.items():
            action.setVisible((selected not in self.ranks) == (change == 'add'))
            action.setEnabled(self.favorite_change(selected, change) is not None)
        detail = row['description'] if row else ''
        if row and row['immutable']:
            favorite_hint = (tr('Entferne das Modul aus den Favoriten, um es auszuschalten.')
                if self.favorites is not None else
                tr('Um dieses Modul umzuschalten, entferne es zuerst in den KDE-Einstellungen aus den Favoriten.'))
            locked = {'favorite': favorite_hint,
                      'policy': tr('Der Status wird vom System vorgegeben.'),
                      'read-only': tr('Diese Einstellung ist schreibgeschützt.')}
            reason = locked.get(row.get('lockedReason'), tr('Dieses Modul kann hier nicht umgeschaltet werden.'))
            if row.get('lockedReason') == 'favorite' and self.favorites is not None and not self.favorites_writable:
                reason = ''
            detail = '\n'.join(filter(None, (detail, reason)))
        if row and self.favorites is not None and not self.favorites_writable:
            detail = '\n'.join(filter(None, (detail, tr('Die Favoritenliste ist schreibgeschützt.'))))
        elif row and self.favorites is not None and self.favorites.count(selected) > 1:
            detail = '\n'.join(filter(None, (detail, tr('Dieses Modul steht mehrfach in der Favoritenliste.'))))
        elif row and self.favorites_writable and not row['enabled'] and selected not in self.ranks:
            detail = '\n'.join(filter(None, (detail, tr('Schalte das Modul ein, um es als Favorit zu verwenden.'))))
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail) and not self.success_id)

    def message(self, text, success_for=None):
        self.feedback_timer.stop()
        self.success_id = success_for
        self.status.setText(text)
        self.status.setVisible(bool(text))
        self.detail.setVisible(bool(self.detail.text()) and not success_for)
        if success_for:
            self.feedback_timer.start()

    def set_operation(self, value):
        self.operation = value
        self.refresh.setEnabled(not value)
        self.search.setEnabled(value != 'write')
        self.plugins.setEnabled(not value)
        self.close_button.setEnabled(value != 'write')
        self.expert.setEnabled(value != 'write')
        self.selection()

    def filter(self):
        query = self.search.text().strip().casefold()
        selected = self.current_id()
        shown = []
        for index in range(self.plugins.topLevelItemCount()):
            item = self.plugins.topLevelItem(index)
            row = self.rows[item.data(0, Qt.UserRole)]
            item.setHidden(query not in (row['name'] + ' ' + row['description'] + ' ' + row['id']).casefold())
            if not item.isHidden():
                shown.append(item)
        if shown and selected not in [item.data(0, Qt.UserRole) for item in shown]:
            self.plugins.setCurrentItem(shown[0])
        if not shown:
            self.plugins.setCurrentItem(None)
        self.selection()
        if self.current_id():
            self.plugins.scrollToItem(self.plugins.currentItem())
        if not self.operation and self.rows:
            empty = tr('Keine passenden Module gefunden.')
            if not shown:
                self.message(empty)
            elif self.status.text() == empty:
                self.message('')

    def render(self, rows, reply, preferred):
        self.rows = rows
        self.favorites = favorite_order(reply)
        self.favorites_writable = self.favorites is not None and reply['favoritesWritable']
        installed = dict.fromkeys(key for key in self.favorites or () if key in rows)
        self.ranks = {key: rank for rank, key in enumerate(installed, 1)}
        self.plugins.setColumnHidden(2, self.favorites is None)
        names = Counter(row['name'] for row in rows.values())
        selected = None
        with QSignalBlocker(self.plugins):
            self.plugins.clear()
            for row in sorted(rows.values(), key=lambda r: (
                    self.ranks.get(r['id'], len(self.ranks) + 1), r['name'].casefold(), r['id'])):
                title = row['name'] or row['id']
                if names[row['name']] > 1:
                    title = f"{title} · {row['id']}"
                rank = str(self.ranks.get(row['id'], ''))
                item = QTreeWidgetItem(self.plugins, [title, tr('Ein') if row['enabled'] else tr('Aus'), rank])
                item.setData(0, Qt.UserRole, row['id'])
                item.setToolTip(0, title)
                item.setData(0, Qt.AccessibleDescriptionRole, row['description'])
                if row['icon']:
                    item.setIcon(0, QIcon.fromTheme(row['icon']))
                if row['id'] == preferred:
                    selected = item
            self.plugins.setCurrentItem(selected)
        self.filter()
        if preferred and preferred not in rows:
            self.plugins.setCurrentItem(None)
        self.selection()

    def load(self, _checked=False, *, note=''):
        if self.operation:
            return
        preferred = self.current_id()
        self.set_operation('read')
        self.message(tr('KRunner-Module werden geladen …'))
        def loaded(reply):
            rows = catalogue(reply)
            self.set_operation('')
            self.message('')
            self.render(rows or {}, reply, preferred)
            if rows is None:
                self.message(tr('Die KRunner-Module konnten nicht geladen werden. Bitte aktualisiere die Liste.'))
            elif note:
                self.message(note)
            elif not rows:
                self.message(tr('Keine KRunner-Module installiert.'))
        self.worker.run(['--list'], loaded)

    def change_module(self):
        row = self.rows.get(self.current_id())
        if self.operation or not row or row['immutable']:
            return
        target = not row['enabled']
        self.set_operation('write')
        self.message(tr('Wird gespeichert …'))
        def changed(reply):
            rows = catalogue(reply)
            self.set_operation('')
            if rows and row['id'] in rows and rows[row['id']]['enabled'] == target:
                self.render(rows, reply, row['id'])
                self.message(tr('„{0}“ ist eingeschaltet.', row['name']) if target
                             else tr('„{0}“ ist ausgeschaltet.', row['name']), success_for=row['id'])
                return
            messages = {'locked': tr('Dieses Modul kann hier nicht umgeschaltet werden.'),
                        'stale': tr('Der Status wurde inzwischen geändert. Prüfe die aktuelle Auswahl.'),
                        'not-found': tr('Dieses Modul ist nicht mehr installiert.'),
                        'busy': tr('KRunner-Einstellungen werden gerade geändert. Versuche es erneut.')}
            self.load(note=messages.get(reply.get('error'), tr('Die Änderung konnte nicht bestätigt werden.')))
        self.worker.run(['--set', row['id'], str(row['enabled']).lower(), str(target).lower()], changed)

    def favorite_change(self, key, change):
        if self.operation or not self.favorites_writable or key not in self.rows:
            return None
        result = self.favorites.copy()
        if key not in self.ranks:
            if change == 'add' and self.rows[key]['enabled']:
                return result + [key]
            return None
        if result.count(key) != 1:
            return None
        if change == 'remove':
            result.remove(key)
            return result
        if change not in ('up', 'down'):
            return None
        ordered = list(self.ranks)
        neighbor = ordered.index(key) + (-1 if change == 'up' else 1)
        if not 0 <= neighbor < len(ordered) or result.count(ordered[neighbor]) != 1:
            return None
        source, target = result.index(key), result.index(ordered[neighbor])
        result[source], result[target] = result[target], result[source]
        return result

    def change_favorite(self, change):
        key = self.current_id()
        expected = self.favorite_change(key, change)
        if expected is None:
            return
        args = ['--favorite', key, change, json.dumps(self.favorites, ensure_ascii=False, separators=(',', ':'))]
        self.set_operation('write')
        self.message(tr('Wird gespeichert …'))

        def saved(reply):
            rows = catalogue(reply)
            self.set_operation('')
            if rows and key in rows and favorite_order(reply) == expected:
                self.render(rows, reply, key)
                self.message(tr('Favoriten gespeichert.'), success_for=key)
                return
            messages = {'stale': tr('Die Favoriten wurden inzwischen geändert. Prüfe die aktuelle Reihenfolge.'),
                        'locked': tr('Die Favoritenliste ist schreibgeschützt.'),
                        'disabled': tr('Schalte das Modul ein, um es als Favorit zu verwenden.'),
                        'ambiguous': tr('Eine Priorität ist wegen mehrfacher Einträge nicht eindeutig.'),
                        'boundary': tr('Das Modul kann in dieser Richtung nicht verschoben werden.'),
                        'not-found': tr('Dieses Modul ist nicht mehr installiert.'),
                        'busy': tr('KRunner-Einstellungen werden gerade geändert. Versuche es erneut.')}
            self.load(note=messages.get(reply.get('error'), tr('Die Änderung konnte nicht bestätigt werden.')))
        self.worker.run(args, saved)

    def open_expert(self):
        started, _pid = QProcess.startDetached('kcmshell6', ['kcm_plasmasearch'])
        self.from_expert = started
        if not started:
            self.message(tr('Der KDE-Einstellungsdialog konnte nicht geöffnet werden.'))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and self.isActiveWindow() and self.from_expert:
            self.from_expert = False
            self.load()

    def reject(self):
        if self.operation != 'write':
            self.worker.cancel()
            super().reject()
