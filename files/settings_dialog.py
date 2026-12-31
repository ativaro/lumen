"""Shared native settings for Lumen, Files and their desktop integrations."""
from lumen_i18n import worker_process, tr, language
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from lumen_file_picker import choose_local_path
from PySide6.QtCore import QProcess, QSettings, QSize, Qt, QTimer, QTime, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QDialog, QFormLayout,
    QButtonGroup, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QStackedWidget, QTabWidget, QTimeEdit, QVBoxLayout, QWidget)
from assistant_backend import OpenCodeBackend
import desktop_design
from desktop_design import FlowRow, NAV_WIDTH, PAGE_MARGIN, PAGE_SPACING, scroll_past


def text(value):
    item = QLabel(value)
    item.setTextFormat(Qt.PlainText)
    item.setWordWrap(True)
    item.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return item


def button(title, callback):
    item = QPushButton(title)
    item.setAutoDefault(False)
    item.clicked.connect(callback)
    return item


def combo(items, value):
    item = QComboBox()
    for title, data in items:
        item.addItem(title, data)
    item.setCurrentIndex(max(0, item.findData(value)))
    return item


def entry(control):
    """What a control of a settings page holds right now."""
    if isinstance(control, QCheckBox): return control.isChecked()
    if isinstance(control, QComboBox):
        data = control.currentData()
        return control.currentText() if control.isEditable() or data is None else data
    if isinstance(control, QLineEdit): return control.text()
    if isinstance(control, QButtonGroup):
        chosen = control.checkedButton()
        return chosen and chosen.property('design')
    if isinstance(control, QListWidget):
        return [(control.item(row).text(), control.item(row).data(Qt.UserRole)) for row in range(control.count())]
    return control.value()


class Draft:
    """Entries of a page that are not written yet. Closing the window asks before they are lost.

    Preferences are written as soon as they change (`live`, they stay here only while a write was refused or a
    typed entry is not finished); changes to the running desktop wait for the page's Übernehmen button.

    Entries are compared with what they held when the page last wrote them: `watch` names the preference keys
    a control belongs to, `settled` tells that a write of these keys happened. Pages that know their own state
    (a service, an editor) give a `probe` instead."""
    def __init__(self, page, save, probe=None, live=False):
        self.page, self.save, self.probe, self.live, self.fields = page, save, probe, live, []

    def watch(self, control, *keys):
        self.fields.append([control, set(keys), entry(control)])
        return self

    def dirty(self):
        if self.probe: return bool(self.probe())
        return any(entry(control) != saved for control, _, saved in self.fields)

    def settled(self, keys):
        for field in self.fields:
            if field[1] & keys: field[2] = entry(field[0])


class SettingsDialog(QDialog):
    preferencesChanged = Signal(str, list)

    def __init__(self, parent=None, files_settings=None, assistant_settings=None, page=None, load_system=True, application=None):
        super().__init__(parent)
        from window_frost import prepare_frost_window
        prepare_frost_window(self)
        self.setWindowTitle(tr('Einstellungen — Lumen'))
        self.resize(1000, 760)
        self.setMinimumSize(320, 540)
        self.assistant = assistant_settings if assistant_settings is not None else QSettings('Lumen', 'Assistant')
        self.files = files_settings if files_settings is not None else QSettings('Lumen', 'Files')
        self.job = None
        self.engine = None
        self.desktop = {}
        self.original = {}
        self.drafts = []
        root = QVBoxLayout(self)
        root.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        self.stack = QStackedWidget()
        self.page_info = []
        self.status = text(tr('Änderungen werden gleich gespeichert. Seiten mit „Übernehmen“ ändern deinen Desktop erst nach dem Klick.'))
        root.addWidget(self.status)
        bottom = QHBoxLayout()
        bottom.addWidget(button(tr('Systemzustand neu laden'), self.reload))
        bottom.addStretch()
        bottom.addWidget(button(tr('Schließen'), self.reject))
        root.addLayout(bottom)
        self.build_lumen()
        self.build_files()
        from settings_shortcuts import GlobalShortcuts
        from settings_navigation import Details
        self.shortcut_page_index = self.stack.count()
        self.shortcut_page = self.page(tr('Tastenkürzel'), tr('Starte Anwendungen per Tastenkürzel und bearbeite die Belegung einzelner Aktionen.'))
        self.global_shortcuts = GlobalShortcuts(self)
        self.shortcut_page.addWidget(self.global_shortcuts, 1)
        local_keys = Details(tr('Kürzel in Files und Galerie'))
        self.shortcut_page.addWidget(local_keys)
        local_keys.content.addWidget(text(tr('Files: Strg+F Suche · Strg+L Pfad · Strg+K Server · Strg+T/W Tab öffnen/schließen\n'
            'Alt+Links/Rechts oder Maustasten 4/5: Verlauf · Alt+Hoch: übergeordneter Ordner\n'
            'Leertaste: große Vorschau · F2: umbenennen · Entf: Papierkorb · Strg+J: Lumen\n'
            'Strg+Umschalt+F: Inhalte suchen · Strg+Komma: Einstellungen\n'
            'Galerie: Links/Rechts blättern · R/Umschalt+R drehen · H spiegeln · Strg+Z rückgängig · Strg+S speichern · F11 Vollbild')))
        self.launcher(self.shortcut_page, tr('Kürzelschemata verwalten …'), 'kcmshell6', 'kcm_keys')
        self.build_appearance()
        panels_index = self.stack.count()
        self.build_panels()
        services_index = self.stack.count()
        self.service_page = self.page(tr('Dienste & Berichte'), tr('Automatisch im Hintergrund'))
        self.service_page.addWidget(text(tr('Systemdienste verwenden bei Bedarf die KDE-Passwortabfrage. Berichtszeiten gelten in deiner lokalen Zeitzone.')))
        self.service_rows = QVBoxLayout()
        self.service_page.addLayout(self.service_rows)
        self.schedules = []
        self.draft(lambda: self.save_schedules(self.changed_schedules()), self.changed_schedules)
        self.service_page.addStretch()
        self.build_integrations()
        self.build_recovery()
        self.build_setup()
        self.build_mcp()
        from hardware_ui import HardwareView
        self.hardware_page = self.stack.count()
        hardware = self.page('Lumen System', tr('Leistung, Geräte und Sound'))
        self.hardware = HardwareView(self)
        hardware.addWidget(self.hardware)
        self.draft(self.hardware.save_apps, self.hardware.apps_changed, live=True)
        self.app_pages = {'lumen': 0, 'files': 1, 'system': self.hardware_page}
        self.build_apps()
        from lumen_apps import launch
        def open_system_page(page):
            try: launch('system', page=page)
            except (OSError, ValueError) as error: self.status.setText(str(error))
        hardware.addWidget(button(tr('Sound öffnen'), lambda: open_system_page('sound')))
        for app_key, preferences in (
            ('system', [('restoreGeometry', tr('Fenstergröße und Position wiederherstellen'))]),
            ('sound', [('restoreGeometry', tr('Fenstergröße und Position wiederherstellen')), ('restoreSelection', tr('Letzten Eintrag wieder öffnen'))]),
        ):
            hardware.addWidget(text(tr('System') if app_key == 'system' else tr('Sound')))
            self.startup_fields(hardware, app_key, preferences, page=self.hardware_page)
        self.build_speech_settings()
        from persona_settings import PersonaSettingsPage
        self.persona_page = self.stack.count()
        personality = self.page(tr('Persönlichkeit'), tr('Wie Lumen mit dir spricht und zusammenarbeitet.'))
        self.persona_editor = PersonaSettingsPage(self.assistant, lambda: self.open_page(self.speech_output_page), self)
        self.persona_editor.saved.connect(lambda: (
            self.preferencesChanged.emit(self.assistant.fileName(), ['personaProfile','personaLocalOverride']),
            self.status.setText(tr('Persönlichkeit gespeichert. Gilt ab der nächsten Nachricht.'))))
        personality.addWidget(self.persona_editor); personality.addStretch()
        self.draft(self.persona_editor.commit, self.persona_editor.dirty, live=True)
        from troubleshooter_ui import Troubleshooter
        self.troubleshooter_page = self.stack.count()
        troubleshooting = self.page(tr('Hilfe und Diagnose'), tr('Probleme erkennen und passende Lösungen finden'))
        self.troubleshooter = Troubleshooter(self)
        troubleshooting.addWidget(self.troubleshooter); troubleshooting.addStretch()
        from online_accounts import AccountsWidget
        self.accounts_page = self.stack.count()
        accounts = self.page(tr('Online-Konten'), tr('Google Drive, OneDrive, Dropbox und WebDAV'))
        accounts.addWidget(AccountsWidget(self)); accounts.addStretch()
        self.server_page = self.stack.count()
        from lumen_connect_gui import ConnectionPanel
        server = self.page(tr('Serververbindung'), tr('Verbindung, Programme und Befehle auf diesem Rechner'), show_subtitle=False)
        server.setSpacing(8)
        self.connection = ConnectionPanel(self, lambda: self.open_page(self.sync_page))
        server.addWidget(self.connection, 1)
        from model_policy_page import ModelPolicyPage
        self.resource_pages = ModelPolicyPage(self)
        self.models_page = self.stack.count()
        self.page(tr('Modelle & Ressourcen'), tr('Modelle, Datenschutz und Grenzen für Hintergrundaufträge')).addWidget(self.resource_pages.models_page)
        self.draft(self.resource_pages.autosave, self.resource_pages.dirty, live=True)
        from settings_default_apps import DefaultApps
        self.default_apps_page = self.stack.count()
        defaults = self.page(tr('Standardprogramme'), tr('Wähle, welche Programme Links, Ordner und Dateien öffnen.'))
        self.default_apps = DefaultApps(self)
        defaults.addWidget(self.default_apps, 1)
        from settings_autostart import StartupApps
        from settings_session_scripts import SessionScripts
        self.autostart_page = self.stack.count()
        startup = self.page(tr('Autostart'), tr('Verwalte Programme und Skripte für deine Sitzung.'))
        startup_tabs = QTabWidget()
        startup_tabs.setDocumentMode(True)
        self.startup_apps = StartupApps(self)
        self.session_scripts = SessionScripts(self)
        startup_tabs.addTab(self.startup_apps, tr('Programme'))
        startup_tabs.addTab(self.session_scripts, tr('Skripte'))
        startup.addWidget(startup_tabs, 1)
        from settings_notice_rules import NoticeRules
        self.notice_rules_page = self.stack.count()
        notice_page = self.page(tr('Mitteilungen pro App'), tr('Wähle, wo die Mitteilungen einer App erscheinen. Änderungen gelten sofort.'))
        self.notice_rules = NoticeRules(self)
        notice_page.addWidget(self.notice_rules, 1)
        notice_actions = FlowRow()
        notice_page.addLayout(notice_actions)
        notice_actions.addWidget(button(tr('Ereignistöne …'), self.open_event_sounds))
        self.launcher(notice_actions, tr('Weitere Mitteilungsoptionen …'), 'kcmshell6', 'kcm_notifications')
        from settings_event_sounds import EventSounds
        self.event_sounds_page = self.stack.count()
        sounds = self.page(tr('Ereignistöne'), tr('Wähle für jede Anwendung, welche Ereignisse du hören möchtest.'))
        sounds.addWidget(button(tr('Systemklänge …'), lambda: self.open_page(self.sound_theme_page)), 0, Qt.AlignLeft)
        self.event_sounds = EventSounds(self)
        sounds.addWidget(self.event_sounds, 1)
        from settings_sound_theme import SoundTheme
        self.sound_theme_page = self.stack.count()
        system_sounds = self.page(tr('Systemklänge'), tr('Wähle die Standardtöne für den Desktop und seine Mitteilungen.'))
        self.sound_theme = SoundTheme(self)
        system_sounds.addWidget(self.sound_theme, 1)
        self.build_search_settings()
        from settings_network_profiles import NetworkProfiles
        self.network_profiles_page = self.stack.count()
        profiles = self.page(tr('Netzwerkverbindungen'), tr('Verwalte deine Ethernet-, WLAN- und VPN-Profile.'))
        self.network_profiles = NetworkProfiles(self)
        profiles.addWidget(self.network_profiles, 1)
        profiles.addWidget(button(tr('WLAN-Hotspot …'), lambda: self.open_page(self.hotspot_page)), 0, Qt.AlignLeft)
        self.launcher(profiles, tr('Weitere Netzwerkeinstellungen …'), 'kcmshell6', 'kcm_networkmanagement')
        from settings_bluetooth import Bluetooth
        from settings_hotspot import HotspotSettings
        self.hotspot_page = self.stack.count()
        hotspot = self.page(tr('WLAN-Hotspot'), tr('Teile die Internetverbindung dieses Rechners über WLAN.'))
        self.hotspot = HotspotSettings(self)
        hotspot.addWidget(self.hotspot, 1)
        self.draft(self.hotspot.save.click, self.hotspot.save.isEnabled)
        self.bluetooth_page = self.stack.count()
        bluetooth = self.page(tr('Bluetooth'), tr('Suche Geräte in deiner Nähe und verwalte deine Kopplungen.'))
        self.bluetooth = Bluetooth(self)
        bluetooth.addWidget(self.bluetooth, 1)
        from settings_displays import Displays
        self.displays_page = self.stack.count()
        displays = self.page(tr('Bildschirme'), tr('Ordne deine Bildschirme an oder passe Hauptbildschirm, Auflösung und Skalierung an.'))
        self.displays = Displays(self)
        displays.addWidget(self.displays, 1)
        display_actions = FlowRow()
        displays.addLayout(display_actions)
        display_actions.addWidget(button(tr('Nachtlicht …'), lambda: self.open_page(self.night_light_page)))
        self.launcher(display_actions, tr('Weitere Anzeigeeinstellungen …'), 'kcmshell6', 'kcm_kscreen')
        from settings_night_light import NightLight
        from settings_day_night import DayNight
        self.night_light_page = self.stack.count()
        night_light = self.page(tr('Nachtlicht'), tr('Wähle wärmere Bildschirmfarben für den Abend. Niedrigere Kelvin-Werte wirken wärmer.'))
        self.night_light = NightLight(self)
        night_light.addWidget(self.night_light, 1)
        self.day_night_page = self.stack.count()
        cycle = self.page(tr('Tages- und Nachtzeiten'), tr('Dieser Zeitplan gilt desktopweit für das Nachtlicht und andere Funktionen mit Tag-Nacht-Wechsel.'))
        self.day_night = DayNight(self)
        cycle.addWidget(self.day_night, 1)
        from settings_wallpaper import Wallpaper
        self.wallpaper_page = self.stack.count()
        wallpaper = self.page(tr('Hintergrundbild'), tr('Wähle ein Motiv oder ein eigenes Bild für den ausgewählten Bildschirm.'))
        self.wallpaper = Wallpaper(self)
        wallpaper.addWidget(self.wallpaper, 1)
        from settings_proxy import ProxySettings
        self.proxy_page = self.stack.count()
        proxy = self.page(tr('Netzwerk-Proxy'), tr('Lege fest, wie Anwendungen mit Desktop-Proxy-Unterstützung das Netzwerk erreichen.'))
        self.proxy = ProxySettings(self)
        proxy.addWidget(self.proxy, 1)
        from settings_keyboard import KeyboardSettings
        self.keyboard_page = self.stack.count()
        keyboard = self.page(tr('Tastatur'), tr('Passe die Tastenwiederholung an und probiere sie im Tippfeld aus.'))
        self.keyboard = KeyboardSettings(self)
        keyboard.addWidget(button(tr('Tastaturbelegungen …'), lambda: self.open_page(self.keyboard_layouts_page)), 0, Qt.AlignLeft)
        keyboard.addWidget(self.keyboard, 1)
        from settings_keyboard_layouts import KeyboardLayouts
        self.keyboard_layouts_page = self.stack.count()
        layouts = self.page(tr('Tastaturbelegungen'), tr('Wechsle die aktive Belegung oder passe die Liste für deine Sitzungen an.'))
        self.keyboard_layouts = KeyboardLayouts(self)
        layouts.addWidget(self.keyboard_layouts, 1)

        from settings_pointer import PointerSettings
        self.pointer_page = self.stack.count()
        pointer = self.page(tr('Maus & Touchpad'), tr('Wähle dein Gerät und passe Bewegung, Tasten und Scrollen an.'))
        self.pointer = PointerSettings(self)
        pointer.addWidget(self.pointer, 1)
        from settings_cursor import CursorSettings
        self.cursor_page = self.stack.count()
        cursor = self.page(tr('Mauszeiger'), tr('Wähle Design und Größe. Die Vorschau zeigt deine Auswahl vor dem Übernehmen.'))
        self.cursor = CursorSettings(self)
        cursor.addWidget(self.cursor, 1)
        self.launcher(cursor, tr('Weitere Zeigerdesigns beziehen …'), 'kcmshell6', 'kcm_cursortheme')
        from settings_effects import DesktopEffects
        self.effects_page = self.stack.count()
        effects = self.page(tr('Arbeitsflächeneffekte'), tr('Wähle einen Effekt, um ihn für deinen Desktop einzustellen.'))
        self.effects = DesktopEffects(self)
        effects.addWidget(self.effects, 1)
        from settings_window_frames import WindowFrames
        self.frames_page = self.stack.count()
        frames = self.page(tr('Fensterrahmen'), tr('Wähle ein Rahmendesign und ordne die Knöpfe der Titelleiste an.'))
        self.frames = WindowFrames(self)
        frames.addWidget(self.frames, 1)
        self.launcher(frames, tr('Designoptionen und weitere Designs …'), 'kcmshell6', 'kcm_kwindecoration')
        from settings_window_rules import WindowRules
        self.window_rules_page = self.stack.count()
        rules = self.page(tr('Fensterregeln'), tr('Lege für einzelne Anwendungen fest, wie sich ihre Fenster öffnen und verhalten.'))
        self.window_rules = WindowRules(self)
        rules.addWidget(self.window_rules, 1)
        self.launcher(rules, tr('Erweiterter Regeleditor …'), 'kcmshell6', 'kcm_kwinrules')
        from settings_icons import IconSettings
        self.icons_page = self.stack.count()
        icons = self.page(tr('Symbole'), tr('Wähle das Symboldesign für Ordner, Dokumente und Anwendungen.'))
        self.icons = IconSettings(self)
        icons.addWidget(self.icons, 1)
        from settings_app_style import AppStyleSettings, GtkStyleSettings
        self.app_style_page = self.stack.count()
        app_style = self.page(tr('Anwendungsstil'), tr('Wähle, wie Bedienelemente in Qt-Anwendungen aussehen, die dem Systemstil folgen.'))
        self.app_style = AppStyleSettings(self)
        app_style.addWidget(self.app_style, 1)
        app_style.addWidget(button(tr('Symbolleisten und Menüs …'), lambda: self.open_page(self.toolbars_page)), 0, Qt.AlignLeft)
        app_style.addWidget(button(tr('GTK-Anwendungsstil …'), lambda: self.open_page(self.gtk_style_page)), 0, Qt.AlignLeft)
        self.gtk_style_page = self.stack.count()
        gtk_style = self.page(tr('GTK-Anwendungsstil'), tr('Wähle einen Stil für Anwendungen, die dem GTK-Systemstil folgen. Die Vorschau zeigt GTK-3-Bedienelemente.'))
        self.gtk_style = GtkStyleSettings(self)
        gtk_style.addWidget(self.gtk_style, 1)
        from settings_fonts import FontSettings
        self.fonts_page = self.stack.count()
        fonts = self.page(tr('Systemschriften'), tr('Wähle Schrift, Schnitt und Größe für Anwendungen, die deine Desktop-Einstellungen verwenden.'))
        self.fonts = FontSettings(self)
        fonts.addWidget(self.fonts, 1)
        fonts.addWidget(button(tr('Schriftglättung einstellen …'), lambda: self.open_page(self.smoothing_page)), 0, Qt.AlignLeft)
        from settings_font_rendering import FontRenderingSettings
        self.smoothing_page = self.stack.count()
        rendering = self.page(tr('Schriftglättung'), tr('Passe die Schriftkanten an deinen Bildschirm an.'))
        self.font_rendering = FontRenderingSettings(self)
        rendering.addWidget(self.font_rendering, 1)
        from settings_toolbars import ToolbarSettings
        self.toolbars_page = self.stack.count()
        toolbar_page = self.page(tr('Symbolleisten und Menüs'), tr('Wähle Text und Symbole für Anwendungen, die den Desktop-Einstellungen folgen.'))
        self.toolbars = ToolbarSettings(self)
        toolbar_page.addWidget(self.toolbars, 1)
        from settings_plasma_style import PlasmaStyleSettings
        self.plasma_style_page = self.stack.count()
        style = self.page(tr('Plasma-Stil'), tr('Wähle den Stil für Plasma-Panels und Miniprogramme.'))
        self.plasma_style = PlasmaStyleSettings(self)
        style.addWidget(self.plasma_style, 1)
        from settings_colors import SystemColors
        self.colors_page = self.stack.count()
        colors = self.page(tr('Systemfarben'), tr('Farbschema und Akzent für den Desktop und Anwendungen mit Systempalette.'))
        self.colors = SystemColors(self)
        colors.addWidget(self.colors, 1)
        from sync_overview import SyncOverview
        self.sync_page = self.stack.count()
        sync = self.page(tr('Lokaler Datenabgleich'), tr('Gedächtnis, persönliche Einstellungen und Drive-Ordner'))
        sync.addWidget(SyncOverview(self, heading=False))
        sync.addStretch()
        self.build_desktop_design()
        for widget in (self.keyboard, self.night_light, self.day_night, self.proxy, self.fonts, self.font_rendering,
                       self.toolbars, self.frames, self.colors, self.cursor, self.wallpaper, self.sound_theme,
                       self.icons, self.plasma_style, self.app_style, self.gtk_style, self.keyboard_layouts, self.pointer):
            self.draft_system_page(widget)
        for form in self.stack.findChildren(QFormLayout):  # In a narrow window every label sits above its field.
            desktop_design.settings_rows(form)
            for row in range(form.rowCount()):
                caption = form.itemAt(row, QFormLayout.LabelRole)
                if caption and isinstance(caption.widget(), QLabel) and not caption.widget().text():
                    caption.widget().hide()
        from settings_navigation import SettingsNavigation, categories
        self.navigation = SettingsNavigation(self.stack, self.page_info, categories(self), self)
        self.nav = self.navigation.nav; self.nav_search = self.navigation.search
        root.insertWidget(0, self.navigation, 1)
        for action in self.stack.findChildren(QPushButton):  # Enter in an entry presses no button.
            action.setAutoDefault(False); action.setDefault(False)
        self.scroll_past_controls()
        desktop_design.panorama_page(self.stack)
        destination = self.app_pages.get({'radio': 'meetings', 'sound': 'system'}.get(application, application), page)
        if destination is not None: self.open_page(destination)
        from window_geometry import restore
        restore(self,self.assistant,'windows/settings/lumen',(1120,820))
        if load_system:
            snapshot_pages = (self.desktop_design_page, panels_index, services_index)
            def load_page(index):
                if index in snapshot_pages and not self.desktop:
                    self.reload()
            self.stack.currentChanged.connect(load_page)
            if self.navigation.view[0] == 'page':
                load_page(self.stack.currentIndex())

    def scroll_past_controls(self):
        """Choices are saved as they are made, so scrolling a page must not make one."""
        for control in [*self.findChildren(QComboBox), *self.findChildren(QAbstractSpinBox)]:
            scroll_past(control)
        for number in self.findChildren(QAbstractSpinBox):
            self.inset_number(number)

    @staticmethod
    def inset_number(number):
        """Give a number field the look of the other entries. The stylesheet insets its text only in height."""
        number.setProperty('inset', True)
        number.findChild(QLineEdit).setTextMargins(8, 0, 0, 0)

    def open_page(self, index, target=None):
        self.navigation.open_page(index, target)

    def open_destination(self, arguments):
        from settings_destinations import requested_page
        destination = requested_page(self, arguments)
        if destination is not None:
            self.open_page(destination)
        if destination == self.server_page:
            if '--server-programs' in arguments:
                self.connection.activate_local(self.connection.programs)
            elif '--computer' in arguments:
                self.connection.activate_local(self.connection.computer)
        return destination

    def open_event_sounds(self):
        self.event_sounds.preferred = self.notice_rules.current().get('id', '')
        self.open_page(self.event_sounds_page)

    def open_server_permissions(self):
        from server_notes_app import open_device_permissions
        try:
            if not open_device_permissions():raise ValueError(tr('Die Gerätefreigaben konnten nicht geöffnet werden.'))
        except (OSError,ValueError,RuntimeError) as error:self.status.setText(str(error))

    def open_system(self):
        from lumen_apps import launch
        try: launch('system')
        except (OSError, ValueError) as error: self.status.setText(str(error))

    def build_apps(self):
        from lumen_apps import catalogue, COMPANIONS, SERVER_APPS, launch
        explanations = {
            'companion': tr('Fenster, Erlaubnis zur Bildverarbeitung und automatische Begleitung steuerst du direkt in Companion. Modell, Darstellung und lokale Sprache teilt sich Companion mit Lumen.'),
            'updater': tr('Prüft Lumen, alle Apps und installierte Erweiterungen. Systempakete und Flatpaks sind zusätzlich auswählbar.'),
            'translate': tr('Texte übersetzen, den Schreibstil ändern oder nur Fehler korrigieren. PDFs werden als neue Datei exportiert. Das konfigurierte Lumen-Modell wird erst nach deinem Start verwendet.'),
            'wissen': tr('Notizen, Sammlungen und Quellen liegen auf deinem Lumen Server. Das persönliche Lumen-Gedächtnis bleibt ein eigener Bereich in Lumen Desktop.'),
            'inbox': tr('Mailkonten, Kalender und Inbox-Aufgaben verwaltest du direkt auf deinem Lumen Server. Die Freigaben für den KI-Zugriff gelten auch auf diesem Desktop.'),
            'vault': tr('Der Server-Tresor verwahrt verschlüsselte Einträge. Entsperrung und Dienstfreigaben bleiben gesondert geschützt.'),
            'reader': tr('Stimme und Audioausgabe wählst du im Reader. Bibliothek und Markierungen bleiben lokal gespeichert.'),
            'sound': tr('Ausgabegeräte, Lautstärken und Regeln für Anwendungen verwaltest du in Sound.'),
            'meetings': tr('Aufnahmen, Transkripte und Hörstücke liegen auf deinem Lumen Server. Mikrofon und Dateiauswahl werden lokal bestätigt. Verarbeitung und Sprachmodelle werden auf dem Server eingerichtet.'),
            'household': tr('Dokumente, Kategorien und Erinnerungsfristen stellst du je Eintrag im Digitalen Haushalt ein.'),
            'workbench': tr('Projekte, Vorhaben, Aufgaben und Material verwaltest du in Lumen Projekte.'),
            'code': tr('Werkzeuge, Automationen, Zeitpläne und Code-Projekte werden auf deinem Lumen Server verwaltet und ausgeführt. Geräteaktionen musst du weiterhin einzeln erlauben.'),
            'radio': tr('Quellen, Programme, Stimmen und Audioausgabe verwaltest du im Bereich Radio von Lumen Audio Studio.'),
        }
        self.app_controls = {}
        def open_app(key, area=None):
            try:
                launch(key, area=area)
            except (OSError, ValueError) as error: self.status.setText(str(error))
        for key, title, description, icon in catalogue(include_utilities=True):
            if key == 'search':
                continue
            if key in self.app_pages: continue
            self.app_pages[key] = self.stack.count()
            panel = self.page(tr('Meldungen und Ruhezeit') if key == 'notification' else title, description)
            if key in explanations:
                panel.addWidget(text(explanations[key]))
            panel.addWidget(button(tr('App öffnen'), lambda _=False, app=key: open_app(app)))
            if key in SERVER_APPS:
                panel.addWidget(text(tr('Inhalte und App-Einstellungen liegen auf deinem Lumen Server. Hier stellst du Fenster und Darstellung auf diesem Desktop ein.')))
                panel.addWidget(button(tr('Gerätefreigaben auf dem Server öffnen'), self.open_server_permissions))
            if key == 'notification':
                from lumen_notifications import preferences, set_preference, notification_options
                panel.addWidget(text(tr('Lumen zeigt deine Meldungen. Systemeinstellungen und App-Aktionen bleiben erhalten.')))
                native = QCheckBox(tr('Popups anzeigen'))
                native.setChecked(self.assistant.value('notifications/nativePopups', True, type=bool))
                def set_popups(enabled):
                    try: notification_options({"native_popups":enabled})
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        native.blockSignals(True); native.setChecked(not enabled); native.blockSignals(False)
                        self.status.setText(str(error))
                native.toggled.connect(set_popups); panel.addWidget(native)
                quiet = QCheckBox(tr('Beim Spielen automatisch Ruhe aktivieren'))
                quiet.setChecked(self.assistant.value('notifications/quietGames', True, type=bool))
                quiet.toggled.connect(lambda enabled: self.save(self.assistant, {'notifications/quietGames':enabled}))
                panel.addWidget(quiet)
                panel.addWidget(button(tr('Mitteilungen pro App'), lambda: self.open_page(self.notice_rules_page)))
                panel.addWidget(button(tr('Meldungen und Ton'), lambda: self.navigation.show_group(self.sound_group)))
                from lumen_connect_gui import open_server_page
                panel.addWidget(button(tr('Zustellung im Browser ↗'), lambda: open_server_page('notifications', self.status)))
                modes=preferences()
                form = QFormLayout()
                form.setRowWrapPolicy(QFormLayout.WrapLongRows)
                panel.addLayout(form)
                for source in ('Lumen','Lumen Projekte','Lumen Server','Lumen Drive','Lumen Wissen','Lumen Updater','Lumen Notification'):
                    selector=combo([(tr('Popup und Zentrale'),'popup'),(tr('Nur Zentrale'),'center'),(tr('Stumm'),'muted')],modes.get(source,'popup'))
                    selector.currentIndexChanged.connect(lambda _=0,s=source,c=selector:set_preference(s,c.currentData()))
                    form.addRow(tr('Lumen Notes' if source == 'Lumen Wissen' else source),selector)
            if key == 'translate':
                from translate_data import LANGUAGES, STYLES, MODES
                form = QFormLayout(); panel.addLayout(form); defaults = {}
                for pref, caption, choices, default in [('translateTarget', tr('Zielsprache'), LANGUAGES, 'de'), ('translateStyle', tr('Schreibstil'), STYLES, 'neutral'), ('translateMode', tr('Startmodus'), MODES, 'translate')]:
                    control = combo([(tr(title), value) for value, title in choices.items()], self.field(self.assistant, pref, default))
                    form.addRow(caption, control); defaults[pref] = control
                for pref, control in defaults.items():
                    self.instant(control, self.assistant, pref, tr('Compose-Vorgaben gespeichert. Gilt für neue Texte nach dem nächsten Start.'))
            if key == 'wissen':
                panel.addWidget(button(tr('Gedächtnis und Lernen öffnen'), lambda: open_app('wissen', 'lumen')))
            if key in COMPANIONS:
                preferences = [('restoreGeometry', tr('Fenstergröße und Position wiederherstellen'))]
                if key not in SERVER_APPS: preferences.append(('restoreSelection', tr('Letzten Eintrag wieder öffnen')))
                self.startup_fields(panel, key, preferences)
            panel.addWidget(text(tr('Auf diesem Desktop')))
            if key not in SERVER_APPS:panel.addWidget(button(tr('Vorgaben für Gespräche'), lambda: self.open_page(0)))
            panel.addWidget(button(tr('Sprache und Darstellung'), lambda: self.open_page(self.appearance_page)))
            if key in ('search', 'reader', 'companion'):
                panel.addWidget(button(tr('Spracheingabe und Einrichtung'), lambda: self.open_page(self.speech_input_page)))
            panel.addStretch()

    def build_mcp(self):
        from engine_extensions import ExtensionsView
        from lumen_connect_gui import open_server_page
        self.mcp_page = self.stack.count()
        page = self.page(tr('Fähigkeiten und Erweiterungen'), tr('MCP, Plugins und Skills von Lumen'))
        self.extensions = ExtensionsView(lambda parent:OpenCodeBackend(str(Path(self.assistant.value('workdir', str(Path.home()))).expanduser()), parent))
        page.addWidget(self.extensions, 1)
        self.server_extensions_button = button(
            tr('Server-Fähigkeiten im Browser öffnen'),
            lambda: open_server_page('extensions', self.status, self.connection.config),
        )
        page.addWidget(self.server_extensions_button)
        page.addWidget(button(tr('Gerätefreigaben auf dem Server öffnen'),self.open_server_permissions))

    def build_speech_settings(self):
        from lumen_speech import VOCABULARY, add_recognition_fields, default_language
        from lumen_tts import add_voice_fields, engine, speaker
        from settings_navigation import Details
        from PySide6.QtWidgets import QDoubleSpinBox
        self.speech_input_page = self.stack.count()
        page = self.page(tr('Spracheingabe'), tr('Mikrofon und Diktieren in Lumen Desktop'))
        form = QFormLayout(); page.addLayout(form)
        add_recognition_fields(form, self.assistant)
        self.recognition_form = form
        advanced = Details(tr('Erweitert · Gesprächserkennung')); page.addWidget(advanced)
        calibration = QFormLayout(); advanced.content.addLayout(calibration)
        threshold = QSpinBox(); threshold.setRange(50, 15000)
        threshold.setValue(self.assistant.value('voiceThreshold', 450, type=int))
        silence = QDoubleSpinBox(); silence.setRange(.3, 4); silence.setSingleStep(.1)
        silence.setValue(self.assistant.value('voiceSilence', .9, type=float))
        calibration.addRow(tr('Mikrofonschwelle (kleiner = empfindlicher)'), threshold)
        calibration.addRow(tr('Sprechpause vor dem Senden (Sekunden)'), silence)
        saved = tr('Spracheingabe gespeichert. Gilt ab der nächsten Aufnahme.')
        language_choice, words, gpu = (self.recognition_form.itemAt(row, QFormLayout.FieldRole).widget() for row in range(3))
        self.field(self.assistant, 'speechLanguage', default_language()); self.field(self.assistant, 'speechVocabulary', VOCABULARY)
        self.field(self.assistant, 'speechUseGPU', True, bool)
        self.field(self.assistant, 'voiceThreshold', 450, int); self.field(self.assistant, 'voiceSilence', .9, float)
        self.instant(language_choice, self.assistant, 'speechLanguage', saved)
        self.instant(words, self.assistant, 'speechVocabulary', saved, lambda: words.text().strip())
        self.instant(gpu, self.assistant, 'speechUseGPU', saved)
        self.instant(threshold, self.assistant, 'voiceThreshold', saved)
        self.instant(silence, self.assistant, 'voiceSilence', saved)
        self.speech_setup_link(page)
        page.addStretch()
        self.speech_output_page = self.stack.count()
        page = self.page(tr('Stimme & Vorlesen'), tr('Lokale Stimme für Lumen und Reader'))
        form = QFormLayout(); page.addLayout(form)
        add_voice_fields(form, self.assistant)
        self.voice_form = form
        voice = [self.voice_form.itemAt(row, QFormLayout.FieldRole).widget() for row in range(2)]
        for choice in voice:  # Long voice names must not make the page wider than a narrow window.
            choice.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon); choice.setMinimumContentsLength(12)
        self.field(self.assistant, 'speechEngine', engine(self.assistant))
        self.field(self.assistant, 'speechSpeaker', speaker(self.assistant))
        for choice, key in zip(voice, ('speechEngine', 'speechSpeaker')):
            self.instant(choice, self.assistant, key, tr('Stimme gespeichert. Gilt ab der nächsten Sprachausgabe.'))
        self.speech_setup_link(page)
        page.addStretch()

    def speech_setup_link(self, page):
        page.addWidget(text(tr('Modelle installieren oder wechseln und das Mikrofon testen:')))
        page.addWidget(button(tr('Sprache einrichten …'), lambda: self.open_setup_wizard(2)))

    def open_setup_wizard(self, page=0):
        from setup_dialog import open_setup
        open_setup(self, self.assistant, page=page)
        self.adopt_connection()
        from lumen_speech import VOCABULARY, default_language
        from lumen_tts import engine, speaker
        language_choice = self.recognition_form.itemAt(0, QFormLayout.FieldRole).widget()
        language_choice.setCurrentIndex(max(0, language_choice.findData(self.field(self.assistant, 'speechLanguage', default_language()))))
        self.recognition_form.itemAt(1, QFormLayout.FieldRole).widget().setText(str(self.field(self.assistant, 'speechVocabulary', VOCABULARY)))
        self.recognition_form.itemAt(2, QFormLayout.FieldRole).widget().setChecked(self.field(self.assistant, 'speechUseGPU', True, bool))
        voice_choice = self.voice_form.itemAt(0, QFormLayout.FieldRole).widget()
        voice_choice.setCurrentIndex(max(0, voice_choice.findData(self.field(self.assistant, 'speechEngine', engine(self.assistant)))))
        self.voice_form.itemAt(1, QFormLayout.FieldRole).widget().setCurrentText(self.field(self.assistant, 'speechSpeaker', speaker(self.assistant)))
        self.settled('speechLanguage', 'speechVocabulary', 'speechUseGPU', 'speechEngine', 'speechSpeaker')
        self.preferencesChanged.emit(self.assistant.fileName(), ['speechModel', 'speechEngine', 'speechSpeaker'])

    def build_setup(self):
        page = self.page(tr('Einrichtung'), tr('Lumen und optionale Erweiterungen vorbereiten'))
        page.addWidget(text(tr('Der Einrichtungsassistent prüft OpenCode, Vorschauen und Netzwerkfunktionen. '
            'Du kannst Anbieter verbinden, ein Modell auswählen und lokales Diktieren installieren und testen.')))
        page.addWidget(button(tr('Einrichtungsassistent öffnen'), self.open_setup_wizard))
        from lumen_apps import launch
        def open_updater():
            try: launch('updater')
            except (OSError, ValueError) as error: self.status.setText(str(error))
        page.addWidget(button(tr('Lumen Updater öffnen'), open_updater))
        page.addStretch()

    def build_recovery(self):
        page = self.page(tr('Stabilität'), tr('Abstürze erkennen und die letzte Ansicht wiederherstellen'))
        self.crash_detection = QCheckBox(tr('Absturz- und Hängererkennung aktivieren'))
        self.crash_detection.setChecked(self.field(self.assistant, 'crashDetection', True, bool))
        page.addWidget(self.crash_detection)
        page.addWidget(text(tr('Lumen, Files und Suche werden unabhängig überwacht. Antwortet ein Fenster eine Minute lang nicht, '
            'kannst du weiter warten oder es beenden und neu öffnen. Beim nächsten Start werden letzte Ansichten und Entwürfe angeboten. '
            'Dateiaktionen und KI-Aufträge werden nicht automatisch wiederholt.')))
        page.addWidget(text(tr('Berichte und Wiederherstellungsdaten bleiben lokal. Sie können Dateipfade und Gesprächsentwürfe enthalten. '
            'Es werden höchstens 20 beendete Sitzungen aufbewahrt; normale Sitzungen werden beim Schließen entfernt. '
            'Ungespeicherte Bildbearbeitungen werden nicht wiederhergestellt.')))
        def open_reports():
            from lumen_crash import directory
            from lumen_detail_routes import open_folder
            try:
                open_folder(directory())
            except (ValueError, OSError) as error: self.status.setText(str(error))
        page.addWidget(button(tr('Lokale Fehlerberichte öffnen'), open_reports))
        self.instant(self.crash_detection, self.assistant, 'crashDetection',
                     tr('Stabilität gespeichert. Gilt für neu gestartete Anwendungen.'))
        page.addStretch()

    def page(self, title, subtitle, *, show_subtitle=True):
        self.page_info.append(dict(title=title, subtitle=subtitle))
        scroll = QScrollArea()
        scroll.setObjectName('settingsSheet')
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, PAGE_SPACING, 0, PAGE_SPACING)
        layout.setSpacing(PAGE_SPACING)
        heading = text(title)
        heading.setObjectName('settingsTitle')
        layout.addWidget(heading)
        if show_subtitle:
            caption = text(subtitle); caption.setObjectName('settingsSubtitle')
            layout.addWidget(caption)
        page.setObjectName('settingsSheetBody')
        scroll.setWidget(page)
        self.stack.addWidget(scroll)
        return layout

    def field(self, settings, key, default, kind=None):
        value = settings.value(key, default, type=kind) if kind else settings.value(key, default)
        self.original[(settings.fileName(), key)] = value
        return value

    def save(self, settings, values):
        from lumen_preferences import save_preferences
        changes = save_preferences(settings, values,
            {key: self.original.get((settings.fileName(), key)) for key in values})
        for key, value in values.items():
            self.original[(settings.fileName(), key)] = value
        if settings.fileName() == self.assistant.fileName() and 'model' in values and hasattr(self, 'resource_pages'):
            selected = values['model']
            if self.model.findData(selected) < 0: self.model.addItem(selected, selected)
            self.model.setCurrentIndex(max(0, self.model.findData(selected)))
            self.resource_pages.adopt_model(selected)
            self.ai.refresh()
        self.settled(*values)
        self.preferencesChanged.emit(settings.fileName(), list(changes))

    def draft(self, save, probe=None, page=None, live=False):
        """Register what a page writes (see `Draft`); `page` is the page just built unless given."""
        item = Draft(self.stack.count() - 1 if page is None else page, save, probe, live)
        self.drafts.append(item)
        return item

    def instant(self, control, settings, key, message, value=None, page=None):
        """Write one preference as soon as its control changes; `value` checks or converts the entry.
        Returns the write for controls that have no change signal of their own (a list)."""
        keys = key if isinstance(key, tuple) else (key,)
        def write(*_):
            if not item.dirty(): return
            try:
                result = value() if value else entry(control)
                self.save(settings, result if isinstance(key, tuple) else {key: result})
                self.status.setText(message)
            except (OSError, ValueError) as error:
                self.status.setText(str(error))
        item = self.draft(write, page=page, live=True).watch(control, *keys)
        if isinstance(control, QCheckBox): control.clicked.connect(write)
        elif isinstance(control, QComboBox): control.activated.connect(write)
        elif isinstance(control, QLineEdit): control.editingFinished.connect(write)
        elif isinstance(control, QAbstractSpinBox): control.editingFinished.connect(write)
        return write

    def startup_fields(self, layout, app, preferences, page=None):
        controls = self.app_controls[app] = {}
        for pref, caption in preferences:
            control = QCheckBox(caption)
            control.setChecked(self.field(self.assistant, f'apps/{app}/{pref}', True, bool))
            layout.addWidget(control); controls[pref] = control
            self.instant(control, self.assistant, f'apps/{app}/{pref}',
                         tr('App-Einstellungen gespeichert. Gilt beim nächsten Start.'), page=page)

    def folder(self, edit, refusal):
        path = Path(edit.text()).expanduser()
        if not path.is_dir() or not os.access(path, os.R_OK | os.X_OK):
            raise ValueError(refusal)
        return path

    def draft_system_page(self, widget):
        """System pages enable their apply button exactly while they hold a change that was not written."""
        actions = getattr(widget, 'actions', None)
        apply = actions['save'] if isinstance(actions, dict) else getattr(widget, 'apply', None) or widget.apply_speed
        def waiting():
            if not apply.isEnabled(): return False
            state, theme = getattr(widget, 'state', None), getattr(widget, 'theme', None)
            if isinstance(state, dict) and state.get('outOfSync') and isinstance(theme, QComboBox):
                return theme.currentData() != state.get('theme')  # the picker also offers to repair a mismatch
            return True
        page = next(index for index in range(self.stack.count()) if self.stack.widget(index).isAncestorOf(widget))
        self.draft(apply.click, waiting, page=page)

    def settled(self, *keys):
        for item in self.drafts:
            item.settled(set(keys))

    def unsaved(self):
        """The titles of the pages that hold entries which are not written yet."""
        return [self.page_info[item.page]['title'] for item in self.drafts if item.dirty()]

    def folder_field(self, form, title, settings, key, default):
        edit = QLineEdit(self.field(settings, key, default))
        edit.setAccessibleName(title)
        row = QHBoxLayout()
        row.addWidget(edit, 1)
        def choose():
            path = choose_local_path(self, title, edit.text(), mode='directory')
            if path:
                edit.setText(path)
                edit.editingFinished.emit()
        row.addWidget(button(tr('Wählen …'), choose))
        form.addRow(title, row)
        return edit

    def build_lumen(self):
        page = self.page(tr('Vorgaben für Gespräche'), tr('Vorgaben für neue Gespräche und Fenster'))
        from ai_access import AiAccess
        self.ai = AiAccess(self.lumen_engine, self.assistant)
        self.ai.changed.connect(self.adopt_connection)
        self.ai_page = self.stack.count() - 1
        page.addWidget(self.ai)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.workdir = self.folder_field(form, tr('Arbeitsordner'), self.assistant, 'workdir', str(Path.home() / 'Documents/work'))
        self.mode = combo([(tr('Aufgaben erledigen'), 'build'), (tr('Lesen & prüfen'), 'plan')], self.field(self.assistant, 'defaultMode', 'build'))
        form.addRow(tr('Arbeitsweise'), self.mode)
        self.language = QLineEdit(self.field(self.assistant, 'translationLanguage', 'Deutsch' if language() == 'de' else 'English'))
        form.addRow(tr('Übersetzen nach'), self.language)
        self.model = combo([(tr('Vorgabe der Engine'), '')], '')
        self.model.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(10)
        current = self.field(self.assistant, 'model', '')
        if current:
            self.model.addItem(current, current)
            self.model.setCurrentIndex(1)
        model_row = QHBoxLayout()
        model_row.addWidget(self.model, 1)
        self.model_button = button(tr('Modelle laden'), self.load_models)
        model_row.addWidget(self.model_button)
        form.addRow(tr('Modell'), model_row)
        self.auto = QCheckBox(tr('Nicht mehr nachfragen'))
        self.auto.setChecked(self.field(self.assistant, 'autoApproveTools', False, bool))
        self.auto.setToolTip(tr('Erlaubt Werkzeugaufrufe einschließlich Befehlen und Dateiänderungen. Inhaltliche Rückfragen bleiben sichtbar.'))
        form.addRow(tr('Werkzeugfreigaben'), self.auto)
        page.addLayout(form)
        page.addWidget(text(tr('Die Modellwahl gilt für Lumen und die intelligenten Dateiaktionen.\n'
                            '„Nicht mehr nachfragen“ erlaubt auch Befehle und Dateiänderungen. Vorschläge zum Umbenennen und Sortieren bleiben ausdrücklich bestätigungspflichtig.')))
        def translation_language():
            language = self.language.text().strip()
            if not language or len(language) > 80:
                raise ValueError(tr('Bitte eine Übersetzungssprache eingeben (maximal 80 Zeichen).'))
            return language
        saved = tr('Lumen-Einstellungen gespeichert. Startordner und Arbeitsweise gelten beim nächsten Start.')
        self.instant(self.workdir, self.assistant, 'workdir', saved,
                     lambda: str(self.folder(self.workdir, tr('Bitte einen erreichbaren Arbeitsordner wählen.')).resolve()))
        self.instant(self.mode, self.assistant, 'defaultMode', saved)
        self.instant(self.language, self.assistant, 'translationLanguage', saved, translation_language)
        self.instant(self.model, self.assistant, 'model', saved)
        self.instant(self.auto, self.assistant, 'autoApproveTools', saved)
        page.addStretch()

    def lumen_engine(self):
        if self.engine is None:
            self.engine = OpenCodeBackend(str(Path.home()), self, project_config=False)
            self.engine.failed.connect(self.models_failed)
        return self.engine

    def adopt_connection(self):
        """The access was set up or tested elsewhere: every control and both saved places agree on the model."""
        self.assistant.sync()
        selected = self.assistant.value('model', '')
        if self.model.findData(selected) < 0: self.model.addItem(selected, selected)
        self.model.setCurrentIndex(max(0, self.model.findData(selected)))
        self.original[(self.assistant.fileName(), 'model')] = selected
        self.resource_pages.adopt_saved()
        self.ai.refresh()
        self.settled('model')
        self.preferencesChanged.emit(self.assistant.fileName(), ['model'])

    def load_models(self):
        self.model_button.setEnabled(False)
        self.status.setText(tr('Eingerichtete Modelle werden geladen …'))
        self.lumen_engine()
        def loaded(data):
            selected = self.model.currentData()
            try:
                models = sorted({(p['id'] + '/' + key, model.get('name', key))
                                 for p in data['providers'] for key, model in p['models'].items()})
            except (AttributeError, KeyError, TypeError, ValueError):
                self.models_failed(tr('Die Engine hat eine ungültige Modellliste geliefert.'))
                return
            self.model.clear()
            self.model.addItem(tr('Vorgabe der Engine'), '')
            for identifier, name in models:
                self.model.addItem(f'{name}  ·  {identifier}', identifier)
            if selected and self.model.findData(selected) < 0:
                self.model.addItem(selected, selected)
            self.model.setCurrentIndex(max(0, self.model.findData(selected)))
            self.model_button.setEnabled(True)
            self.status.setText(tr('{0} Modelle geladen.', len(models)))
        self.engine.ensure_server(lambda: self.engine.request('GET', '/config/providers', callback=loaded, error=self.models_failed))

    def models_failed(self, error):
        self.model_button.setEnabled(True)
        self.status.setText(tr('Modelle konnten nicht geladen werden: ') + error)

    def build_files(self):
        page = self.page(tr('Dateien und Vorschau'), tr('Navigation, Vorschau und schnelle Suche'))
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.resume = QCheckBox(tr('Geöffnete Tabs wiederherstellen'))
        self.resume.setChecked(self.field(self.files, 'restoreLastFolder', True, bool))
        form.addRow(tr('Beim Start'), self.resume)
        self.startdir = self.folder_field(form, tr('Startordner'), self.files, 'startFolder', str(Path.home()))
        self.startdir.setEnabled(not self.resume.isChecked())
        self.resume.toggled.connect(lambda value: self.startdir.setEnabled(not value))
        self.hidden = QCheckBox(tr('Versteckte Dateien anzeigen'))
        self.hidden.setChecked(self.field(self.files, 'hidden', False, bool))
        form.addRow(tr('Dateien'), self.hidden)
        self.preview = QCheckBox(tr('Vorschauleiste anzeigen'))
        self.preview.setChecked(self.field(self.files, 'previewVisible', True, bool))
        form.addRow(tr('Vorschau'), self.preview)
        self.document_workshop = QCheckBox(tr('Dokumentenwerkstatt aktivieren'))
        self.document_workshop.setChecked(self.field(self.files, 'documentWorkshopEnabled', False, bool))
        self.document_workshop.setToolTip(tr('PDF-Seiten zusammenstellen, drehen, schwärzen und mit Texterkennung exportieren. Standardmäßig ausgeschaltet.'))
        form.addRow(tr('PDF-Bearbeitung'), self.document_workshop)
        self.reader_display = QCheckBox(tr('Files und Reader über XWayland anzeigen'))
        self.reader_display.setChecked(self.field(self.files, 'readerXWayland', False, bool))
        self.reader_display.setToolTip(tr('Bei stehen gebliebenen Bildbereichen. Wirkt nach dem erneuten Öffnen von Files oder Reader.'))
        form.addRow(tr('Grafikkompatibilität'), self.reader_display)
        form.setRowVisible(self.reader_display, bool(os.environ.get('XDG_SESSION_TYPE') == 'wayland' and os.environ.get('DISPLAY')))
        page.addLayout(form)
        from settings_navigation import Details
        tuning = Details(tr('Erweitert · Suchverhalten'))
        page.addWidget(tuning)
        form = QFormLayout(); tuning.content.addLayout(form)
        self.delay = QSpinBox()
        self.delay.setRange(100, 1500)
        self.delay.setSingleStep(50)
        self.delay.setSuffix(' ms')
        self.delay.setValue(self.field(self.files, 'searchDelay', 250, int))
        form.addRow(tr('Suche nach Tipp-Pause'), self.delay)
        self.limit = QSpinBox()
        self.limit.setRange(100, 50000)
        self.limit.setSingleStep(500)
        self.limit.setValue(self.field(self.files, 'searchLimit', 5000, int))
        form.addRow(tr('Max. Dateinamen-Treffer'), self.limit)
        sources = Details(tr('Orte, Server und Bibliotheken'))
        page.addWidget(sources)
        main_page = page; page = sources.content
        page.addWidget(text(tr('Gespeicherte Orte & Server — Entfernen löscht nur den Eintrag, keine Dateien oder Zugangsdaten.')))
        self.places = QListWidget()
        self.places.setAccessibleName(tr('Gespeicherte Orte und Server'))
        self.places.setMaximumHeight(120)
        for key in ('favorites', 'network_servers'):
            for value in self.field(self.files, key, [], list):
                item = QListWidgetItem(str(value))
                item.setData(Qt.UserRole, key)
                self.places.addItem(item)
        page.addWidget(self.places)
        def remove_place():
            if self.places.currentRow() >= 0:
                self.places.takeItem(self.places.currentRow()); write_places()
        remove = button(tr('Ausgewählten Eintrag entfernen'), remove_place)
        remove.setObjectName('danger'); page.addWidget(remove)
        page.addWidget(button(tr('Bibliotheken und Quellen verwalten …'), self.manage_libraries))
        from online_accounts import open_accounts
        page.addWidget(button(tr('Online-Konten …'), lambda: open_accounts(self)))
        page.addWidget(text(tr('Neue Server: Strg+K in Files (SMB, SFTP, WebDAV, NFS).\n'
            'Bilder bearbeiten: Leertaste auf einem Bild. Originale werden vor dem Speichern gesichert.\n'
            'Speicheranalyse: Menü ••• → Speicher analysieren. Umbenennen/Sortieren: Auswahl → Kontextmenü.')))
        saved = tr('Files-Einstellungen gespeichert. Der Startordner gilt ab dem nächsten Fenster.')
        def start_folder():
            if self.resume.isChecked(): return str(Path(self.startdir.text()).expanduser())
            return str(self.folder(self.startdir, tr('Bitte einen erreichbaren Startordner wählen.')))
        def stored_places():
            return {key: [self.places.item(i).text() for i in range(self.places.count()) if self.places.item(i).data(Qt.UserRole) == key]
                    for key in ('favorites', 'network_servers')}
        def resume_choice():
            if not self.resume.isChecked(): start_folder()  # Without restoring, the start folder must exist.
            return self.resume.isChecked()
        for control, key in ((self.hidden, 'hidden'), (self.preview, 'previewVisible'),
                             (self.document_workshop, 'documentWorkshopEnabled'), (self.reader_display, 'readerXWayland'),
                             (self.delay, 'searchDelay'), (self.limit, 'searchLimit')):
            self.instant(control, self.files, key, saved)
        write_resume = self.instant(self.resume, self.files, 'restoreLastFolder', saved, resume_choice)
        self.instant(self.startdir, self.files, 'startFolder', saved, start_folder)
        self.startdir.editingFinished.connect(write_resume)  # A refused choice goes through with the right folder.
        write_places = self.instant(self.places, self.files, ('favorites', 'network_servers'), saved, stored_places)
        main_page.addStretch()

    def manage_libraries(self):
        from file_spaces import Catalog
        from file_spaces_ui import LibraryDialog
        from PySide6.QtWidgets import QMenu
        catalog = self.parent().spaces.catalog if hasattr(self.parent(), 'spaces') else Catalog()
        menu = QMenu(self)
        def edit(library=None):
            dialog = LibraryDialog(catalog, library, self)
            if dialog.exec() == QDialog.Accepted:
                self.preferencesChanged.emit(self.files.fileName(), ['libraries'])
            dialog.deleteLater()
        for library in catalog.libraries():
            menu.addAction(library['name'], lambda _=False, value=library: edit(value))
        menu.addAction(tr('Neue Bibliothek …'), lambda: edit())
        menu.exec(self.mapToGlobal(self.rect().center()))

    def launcher(self, layout, title, program, *args):
        item = button(title, lambda: self.launch(program, list(args)))
        if not shutil.which(program):
            item.setEnabled(False)
            item.setToolTip(program + tr(' ist nicht installiert.'))
        layout.addWidget(item)

    def launch(self, program, arguments):
        okay, _pid = QProcess.startDetached(program, arguments, str(Path.home()))
        self.status.setText(tr('Nativer Einstellungsdialog geöffnet.') if okay else tr('Der Einstellungsdialog konnte nicht geöffnet werden.'))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, 'choices'): return
        for form in self.stack.findChildren(QFormLayout):  # asked anew: some pages build their rows when first opened
            if form.parentWidget().window() is self:  # not the rows of a dialog a page opened
                desktop_design.settings_rows(form, self.width() < 520)
        available = self.width() - 2 * PAGE_MARGIN
        if available >= 710:
            available -= NAV_WIDTH + PAGE_SPACING
        columns = 1 if available < 500 else 2
        if columns == getattr(self, '_theme_columns', 2): return
        self._theme_columns = columns
        for index, choice in enumerate(self.theme_buttons.values()):
            if choice.objectName() == 'themeChoice':
                self.choices.addWidget(choice, index // columns, index % columns)

    def build_appearance(self):
        self.appearance_page = self.stack.count()
        page = self.page(tr('Sprache und Darstellung'), tr('Sprache, Design, Schrift und Dichte auf diesem Desktop'))
        language = QFormLayout()
        language.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.ui_language = combo([(tr('Systemsprache'), 'system'), ('Deutsch', 'de'), ('English', 'en')],
                                 self.field(self.assistant, 'uiLanguage', 'system'))
        self.ui_language.setAccessibleName(tr('Oberflächensprache'))
        language.addRow(tr('Oberflächensprache'), self.ui_language)
        page.addLayout(language)
        page.addWidget(text(tr('Die Sprache gilt ab dem nächsten Start von Lumen und Files. Die Leisten übernehmen sie nach der nächsten Plasma-Anmeldung.')))
        self.instant(self.ui_language, self.assistant, 'uiLanguage',
                     tr('Oberflächensprache gespeichert. Sie gilt ab dem nächsten Start von Lumen und Files.'))
        from appearance import DEFAULT_DESIGN, DESIGNS, DESCRIPTIONS, apply_design, normalize_design, theme_icon
        page.addWidget(text(tr('Ein Design für Lumen, Files, Leisten, Panels und Fensterdekorationen.')))
        value = normalize_design(self.field(self.assistant, 'appearance', DEFAULT_DESIGN))
        self.appearance = QButtonGroup(self)
        self.choices = QGridLayout()
        self.choices.setSpacing(12)
        self.theme_buttons = {}
        for index, (title, name) in enumerate(DESIGNS):
            choice = QPushButton(title + ('\nStandard' if name == DEFAULT_DESIGN else ''))
            choice.setObjectName('themeChoice'); choice.setCheckable(True)
            choice.setProperty('design', name); choice.setIcon(theme_icon(name)); choice.setIconSize(QSize(100, 60))
            choice.setMinimumHeight(90); choice.setAccessibleName(title + ': ' + DESCRIPTIONS[name])
            choice.setToolTip(DESCRIPTIONS[name]); self.appearance.addButton(choice)
            choice.setChecked(value == name); self.theme_buttons[name] = choice
            self.choices.addWidget(choice, index // 2, index % 2)
        page.addLayout(self.choices)
        extras = QHBoxLayout()
        for title, name in [(tr('KDE-Systemstil'), 'system')] + ([(tr('Bisheriges helles Design'), 'clear')] if value == 'clear' else []):
            choice = QPushButton(title); choice.setObjectName('chip'); choice.setCheckable(True)
            choice.setProperty('design', name); self.appearance.addButton(choice)
            choice.setChecked(value == name); self.theme_buttons[name] = choice; extras.addWidget(choice)
        extras.addStretch(); page.addLayout(extras)
        description = text(DESCRIPTIONS.get(value, tr('Die Farben deines KDE-Desktops.')))
        page.addWidget(description)
        self.appearance.buttonClicked.connect(lambda selected: description.setText(DESCRIPTIONS.get(selected.property('design'), tr('Die Farben deines KDE-Desktops.'))))
        self.enable_frost = QCheckBox(tr('Hintergrundunschärfe für den Desktop aktivieren'))
        self.enable_frost.setToolTip(tr('Gilt auch für andere Fenster, die Unschärfe verwenden.'))
        page.addWidget(self.enable_frost)

        def show_blur_option():
            loader = getattr(QApplication.instance(), '_frost_loader', None)
            selected = self.appearance.checkedButton().property('design')
            available = loader and loader.isLoaded() and not loader.instance().blurAvailable()
            self.enable_frost.setVisible(selected in ('frosted', 'frosted-dark') and bool(available))
            if self.enable_frost.isHidden():
                self.enable_frost.setChecked(False)

        self.appearance.buttonClicked.connect(show_blur_option)
        show_blur_option()
        def save():
            try:
                design = self.appearance.checkedButton().property('design')
                self.save(self.assistant, {'appearance': design})
                apply_design(QApplication.instance(), design)
                self.status.setText(tr('App-Design übernommen. Leisten und Fenster werden angepasst …'))
                action = {'design': design}
                if self.enable_frost.isChecked() and not self.enable_frost.isHidden():
                    action['enableBlur'] = True
                def applied(result):
                    show_blur_option()
                    message = (tr('Design übernommen — inklusive Leisten, Panels und Fensterdekoration.') if result.get('desktop')
                               else tr('App-Design übernommen. Der gewählte Plasma-Stil bleibt erhalten.'))
                    self.status.setText(message)
                self.perform('appearance', action, applied)
            except (OSError, ValueError) as error:
                self.status.setText(str(error))
        self.apply_appearance = button(tr('Design übernehmen'), save); self.apply_appearance.setObjectName('primary')
        page.addWidget(self.apply_appearance, 0, Qt.AlignLeft)
        self.draft(save).watch(self.appearance, 'appearance')
        reading = QFormLayout()
        self.text_size = QSpinBox(); self.text_size.setRange(14, 22); self.text_size.setSuffix(' px')
        self.text_size.setValue(self.field(self.assistant, 'textSize', 17, int))
        reading.addRow(tr('Schriftgröße · Lumen'), self.text_size)
        self.content_density = combo([(tr('Komfortabel'), 'comfortable'), (tr('Kompakt'), 'compact')],
            self.field(self.assistant, 'contentDensity', 'comfortable'))
        reading.addRow(tr('Darstellungsdichte'), self.content_density); page.addLayout(reading)
        for control, key in ((self.text_size, 'textSize'), (self.content_density, 'contentDensity')):
            self.instant(control, self.assistant, key, tr('Textdarstellung übernommen.'))
        page.addWidget(button(tr('Desktop-Design und Topbar') + ' …', lambda: self.open_page(self.desktop_design_page)), 0, Qt.AlignLeft)
        page.addStretch()

    def build_desktop_design(self):
        self.desktop_design_page = self.stack.count()
        page = self.page(tr('Desktop-Design und Topbar'), tr('Layout der Topbar und das Design deines KDE-Desktops'))
        page.addWidget(text(tr('Topbar')))
        topbar = QFormLayout()
        self.topbar_layout = combo([('Panorama', 'classic'), (tr('Tastenband'), 'band'),
            (tr('Doppeldeck'), 'deck'), (tr('Kontextdock'), 'context')], self.field(self.assistant, 'topbar/layout', 'classic'))
        self.topbar_layout.setAccessibleName(tr('Topbar-Layout'))
        topbar.addRow(tr('Layout'), self.topbar_layout); page.addLayout(topbar)
        page.addWidget(text(tr('Das Layout wechselt sofort. Design und geöffnete Apps bleiben erhalten.')))
        def save_topbar():
            try:
                self.save(self.assistant, {'topbar/layout': self.topbar_layout.currentData()})
                self.status.setText(tr('Topbar-Layout übernommen.'))
            except (OSError, ValueError) as error: self.status.setText(str(error))
        self.topbar_layout.currentIndexChanged.connect(save_topbar)
        from settings_navigation import SectionButton
        for target in (self.displays_page, self.wallpaper_page, self.colors_page, self.fonts_page,
                       self.app_style_page, self.plasma_style_page, self.icons_page, self.cursor_page):
            info = self.page_info[target]  # The same rows the navigation shows below Aussehen.
            row = SectionButton(info['title'], info['subtitle'])
            row.clicked.connect(lambda _checked=False, target=target: self.open_page(target))
            page.addWidget(row)
        desktop = QWidget(); desktop.hide(); desktop_layout = QVBoxLayout(desktop)
        desktop_layout.setContentsMargins(0, 0, 0, 0)
        advanced = QPushButton(tr('KDE-Desktop anpassen …')); advanced.setObjectName('quiet'); advanced.setCheckable(True)
        desktop.settings_toggle = advanced
        advanced.toggled.connect(desktop.setVisible); page.addWidget(advanced, 0, Qt.AlignLeft)
        page.addWidget(desktop)
        self.theme_state = text(tr('Aktuelles KDE-Design wird geladen …'))
        desktop_layout.addWidget(self.theme_state)
        self.launcher(desktop_layout, tr('Globales Design') + ' …', 'kcmshell6', 'kcm_lookandfeel')
        desktop_layout.addWidget(button(tr('Fensterdekoration') + ' …', lambda: self.open_page(self.frames_page)), 0, Qt.AlignLeft)
        desktop_layout.addWidget(button(tr('Arbeitsflächeneffekte / Blur') + ' …',
                                        lambda: self.open_page(self.effects_page)), 0, Qt.AlignLeft)
        desktop_layout.addWidget(button(tr('Fensterregeln') + ' …', lambda: self.open_page(self.window_rules_page)), 0, Qt.AlignLeft)
        self.launcher(desktop_layout, tr('Kvantum-Theme & Transparenz …').replace('&','&&'), 'kvantummanager')
        self.launcher(desktop_layout, tr('Desktop-Elemente bearbeiten …'), 'qdbus6', 'org.kde.plasmashell', '/PlasmaShell', 'org.kde.PlasmaShell.editMode', 'true')
        page.addStretch()

    def build_panels(self):
        page = self.page(tr('Leisten & Systemablage'), tr('Jede Leiste einzeln einstellen'))
        self.panel_list = QComboBox()
        self.panel_list.setAccessibleName(tr('Leiste nach Bildschirm und Position auswählen'))
        self.panel_list.currentIndexChanged.connect(self.select_panel)
        page.addWidget(self.panel_list)
        form = QFormLayout()
        self.position = combo([(tr('Oben'), 'top'), (tr('Unten'), 'bottom'), (tr('Links'), 'left'), (tr('Rechts'), 'right')], 'top')
        form.addRow(tr('Position'), self.position)
        self.height = QSpinBox()
        self.height.setRange(20, 160)
        self.height.setSuffix(' px')
        form.addRow(tr('Leistengröße'), self.height)
        self.floating = QCheckBox(tr('Schwebende Leiste'))
        form.addRow(tr('Darstellung'), self.floating)
        self.hiding = combo([(tr('Immer sichtbar'), 'none'), (tr('Automatisch ausblenden'), 'autohide'),
                            (tr('Fenstern ausweichen'), 'dodgewindows'), (tr('Fenster dürfen verdecken'), 'windowsgobelow')], 'none')
        form.addRow(tr('Sichtbarkeit'), self.hiding)
        page.addLayout(form)
        self.panel_apply = button(tr('Diese Leiste übernehmen'), self.save_panel)
        self.panel_apply.setEnabled(False)
        page.addWidget(self.panel_apply)
        self.draft(self.save_panel, self.panel_edited)
        self.widgets = QComboBox()
        self.widgets.setAccessibleName(tr('Element der ausgewählten Leiste'))
        page.addWidget(self.widgets)
        self.widget_button = button(tr('Element / Systemablage konfigurieren …'), self.configure_widget)
        self.widget_button.setEnabled(False)
        page.addWidget(self.widget_button)
        self.launcher(page, tr('Auf dem Desktop bearbeiten …'), 'qdbus6', 'org.kde.plasmashell', '/PlasmaShell', 'org.kde.PlasmaShell.editMode', 'true')
        page.addWidget(text(tr('Der native Editor des Elements bietet dessen vollständige Optionen — etwa sichtbare Tray-Symbole, Uhr, CPU/RAM-Anzeige, Startmenü oder Taskleiste.')))
        page.addStretch()

    def select_panel(self, _index):
        panel = self.panel_list.currentData()
        self.panel_apply.setEnabled(bool(panel))
        self.widget_button.setEnabled(bool(panel and panel.get('widgets')))
        self.widgets.clear()
        if not panel:
            return
        self.position.setCurrentIndex(self.position.findData(panel['location']))
        self.height.setRange(min(20, panel['height']), max(160, panel['height']))
        self.height.setValue(panel['height'])
        self.floating.setChecked(panel['floating'])
        self.hiding.setCurrentIndex(self.hiding.findData(panel['hiding']))
        names = {'systemtray': tr('Systemablage'), 'systemmonitor': tr('Systemmonitor'), 'icontasks': tr('Taskleiste'),
                 'kickerdash': tr('Startmenü'), 'digitalclock': tr('Uhr'), 'appmenu': tr('Anwendungsmenü')}
        for widget in panel['widgets']:
            kind = widget['type'].split('.')[-1]
            self.widgets.addItem(f'{names.get(kind, kind)} · {widget["id"]}', widget['id'])

    def panel_values(self):
        return {'location': self.position.currentData(), 'height': self.height.value(),
                'floating': self.floating.isChecked(), 'hiding': self.hiding.currentData()}

    def panel_edited(self):
        panel = self.panel_list.currentData()
        # A value the list does not offer (None) is not an edit.
        return bool(panel) and any(value is not None and value != panel[key] for key, value in self.panel_values().items())

    def save_panel(self):
        panel = self.panel_list.currentData()
        if panel:
            values = self.panel_values()
            self.perform('panel', {'id': panel['id'], 'before': panel,
                'changes': {key: value for key, value in values.items() if value != panel[key]}}, self.reload)

    def configure_widget(self):
        panel = self.panel_list.currentData()
        if panel and self.widgets.currentData() is not None:
            self.perform('widget', {'panel': panel['id'], 'widget': self.widgets.currentData()})

    def build_search_settings(self):
        self.app_pages['search'] = self.stack.count()
        page = self.page(tr('Lumen-Suche'), tr('Wähle, was bei der Eingabe und auf der Startseite der Suche erscheint.'))
        def option(key, label):
            control = QCheckBox(label)
            control.setChecked(self.field(self.assistant, key, True, bool))
            def save(checked):
                try:
                    self.save(self.assistant, {key: checked})
                    self.status.setText(tr('Gespeichert.'))
                except (OSError, ValueError) as error:
                    self.assistant.sync()
                    control.setChecked(self.field(self.assistant, key, True, bool))
                    self.status.setText(str(error))
            control.clicked.connect(save)
            page.addWidget(control)
        page.addWidget(text(tr('Beim Tippen suchen')))
        option('search/settings', tr('Einstellungsseiten finden'))
        option('search/apps', tr('Installierte Apps finden'))
        option('search/places', tr('Gemerkte Orte aus Lumen Files finden'))
        option('search/files', tr('Datei- und Ordnernamen finden'))
        option('search/calculator', tr('Rechnungen und Umrechnungen anzeigen'))
        page.addSpacing(PAGE_SPACING)
        page.addWidget(text(tr('Beim Öffnen der Suche')))
        option('search/recent', tr('Zuletzt verwendete Dateien anzeigen'))
        page.addSpacing(PAGE_SPACING)
        page.addWidget(text(tr('Plasma-Suche')))
        page.addWidget(button(tr('KRunner-Module verwalten …'), self.open_krunner_modules))
        page.addStretch()

    def open_krunner_modules(self):
        from settings_krunner import KRunnerModules
        dialog = self.findChild(KRunnerModules)
        if dialog is None or not dialog.isVisible():
            dialog = KRunnerModules(self)
            dialog.finished.connect(dialog.deleteLater)
            dialog.open()
        else:
            dialog.raise_()

    def build_integrations(self):
        page = self.page(tr('Integrationen'), tr('Vorhandene Funktionen und Systemanpassungen'))
        page.addWidget(button(tr('Standardprogramme'), lambda: self.open_page(self.default_apps_page)))
        page.addWidget(button(tr('Autostart'), lambda: self.open_page(self.autostart_page)))
        page.addWidget(button(tr('Mitteilungen pro App'), lambda: self.open_page(self.notice_rules_page)))
        page.addWidget(button(tr('Lumen-Suche'), lambda: self.open_page(self.app_pages['search'])))
        page.addWidget(button(tr('KRunner-Module verwalten …'), self.open_krunner_modules))
        page.addWidget(button(tr('Netzwerkverbindungen'), lambda: self.open_page(self.network_profiles_page)))
        page.addWidget(button(tr('Bluetooth-Geräte'), lambda: self.open_page(self.bluetooth_page)))
        from lumen_launch import executable
        self.launcher(page, tr('Systemmonitor öffnen …'), executable('lumen-system'), '--page', 'activity')
        page.addWidget(text(tr('Lumen nutzt die vorhandene Engine-Konfiguration einschließlich Provider, MCP-Werkzeugen und persönlichen Anweisungen. '
            'Zugangsdaten werden hier weder angezeigt noch überschrieben.\n'
            'Dateiaktionen sind über Lumen Files und die installierten Dolphin-Kontextmenüs erreichbar. '
            'Galerie, Speicheranalyse, Inhaltsuche sowie Umbenennen und Sortieren arbeiten in ihren nativen Dialogen.')))
        references = [(tr('Systemreferenz'), Path.home() / 'Documents/work/system.md'),
                      (tr('Änderungshistorie'), Path.home() / 'Documents/work/sync.md'),
                      (tr('Desktop-Anpassungen & Rückwege'), Path.home() / 'Documents/work/lumen-kde/README.md')]
        for title, path in references:
            if path.exists():
                page.addWidget(button(tr('{0} öffnen …', title).replace('&','&&'), lambda _=False, p=path: QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))))
        page.addStretch()

    @staticmethod
    def clear(layout):
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                SettingsDialog.clear(item.layout())

    def reload(self, _result=None):
        if self.job:
            return
        self.perform('snapshot', {'skip_shortcuts': True}, self.loaded)

    def loaded(self, data):
        if not isinstance(data, dict):
            self.status.setText(tr('Der Systemzustand konnte nicht gelesen werden.'))
            return
        self.desktop = data
        theme_labels = {'Plasma-Stil': tr('Plasma-Stil'), 'Farbschema': tr('Farbschema'),
                        'Symbole': tr('Symbole'), 'Anwendungsstil': tr('Anwendungsstil'), 'Kvantum': 'Kvantum'}
        self.theme_state.setText('\n'.join(f'{theme_labels.get(key, key)}: {value}' for key, value in data.get('themes', {}).items()) or tr('Design nicht verfügbar.'))
        selected = (self.panel_list.currentData() or {}).get('id')
        self.panel_list.clear()
        for panel in data.get('panels', []):
            location = {'top': tr('Oben'), 'bottom': tr('Unten'), 'left': tr('Links'), 'right': tr('Rechts')}.get(panel['location'], panel['location'])
            self.panel_list.addItem(tr('Bildschirm {0} · {1} · Leiste {2}', panel["screen"] + 1, location, panel["id"]), panel)
            if panel['id'] == selected:
                self.panel_list.setCurrentIndex(self.panel_list.count() - 1)
        self.clear(self.service_rows)
        self.schedules = []
        for service in data.get('services', []):
            self.service_row(service, data.get('analysis', {}))
        errors = [str(value) for key, value in data.items() if key.endswith('_error')]
        self.status.setText(tr('Nicht vollständig verfügbar: ') + ' · '.join(errors) if errors else tr('Aktueller Systemzustand geladen.'))

    def service_row(self, service, analysis):
        unit, scope = service['unit'], service['scope']
        active = service.get('ActiveState') == 'active'
        enabled = service.get('UnitFileState') in ('enabled', 'enabled-runtime')
        switch_off = enabled if unit == 'lumen-agentd.service' else active or enabled
        row = QHBoxLayout()
        row.addWidget(text(f'{service["title"]}\n{tr("Aktiv") if active else tr("Inaktiv")} · {tr("Autostart an") if enabled else tr("Autostart aus")}'), 1)
        title = (tr('Autostart aus') if enabled else tr('Autostart ein')) if unit == 'lumen-agentd.service' else (tr('Ausschalten') if switch_off else tr('Einschalten'))
        item = button(title, lambda: self.perform('service', {'scope': scope, 'unit': unit, 'enabled': not switch_off}, self.reload))
        item.setEnabled(service.get('LoadState') == 'loaded' and service.get('UnitFileState') != 'static')
        item.setToolTip(unit)
        row.addWidget(item)
        self.service_rows.addLayout(row)
        if unit == 'lumen-agentd.service':
            self.service_rows.addWidget(text(tr('Die Systemintegration kann bei einer Lumen-Systemaktion auch bei ausgeschaltetem Autostart bedarfsweise starten.')))
        if unit in ('lumen-digest.timer', 'lumen-nightly.timer'):
            schedule = QHBoxLayout()
            clock = QTimeEdit()
            clock.setDisplayFormat('HH:mm')
            clock.setAccessibleName(service['title'] + tr(' Uhrzeit'))
            scroll_past(clock); self.inset_number(clock)
            expression = service.get('TimersCalendar', '')
            match = re.search(r'\*-\*-\* (\d\d:\d\d):00', expression)
            clock.setTime(QTime.fromString(match[1], 'HH:mm') if match else QTime(8 if 'digest' in unit else 3, 0 if 'digest' in unit else 30))
            schedule.addWidget(text(tr('Täglich um') if match else tr('Neuer täglicher Zeitplan (ersetzt aktuellen)')))
            schedule.addWidget(clock)
            shown = clock.time()
            self.schedules.append((unit, clock, shown))
            schedule.addWidget(button(tr('Zeit übernehmen'), lambda _=False, c=clock: self.perform('schedule', {'unit': unit, 'time': c.time().toString('HH:mm')}, self.reload)))
            self.service_rows.addLayout(schedule)
        report_unit = unit.replace('.timer', '.service').replace('.path', '.service')
        if report_unit in analysis:
            check = QCheckBox(tr('Bericht automatisch mit Lumen analysieren'))
            check.setChecked(analysis[report_unit])
            check.clicked.connect(lambda enabled: self.perform('analysis', {'unit': report_unit, 'enabled': enabled}, self.reload,
                                                               lambda: check.setChecked(not enabled)))
            self.service_rows.addWidget(check)

    def changed_schedules(self):
        return [(unit, clock.time().toString('HH:mm')) for unit, clock, shown in self.schedules if clock.time() != shown]

    def save_schedules(self, pending):
        """One system change at a time, then the fresh state."""
        if not pending:
            self.reload()
            return
        (unit, time), rest = pending[0], pending[1:]
        self.perform('schedule', {'unit': unit, 'time': time}, lambda _result: self.save_schedules(rest))

    def cancel_snapshot(self):
        job = self.job
        if not job or not job.property('snapshot'):
            return False
        self.job = None
        job.finished.connect(job.deleteLater)
        if job.state() == QProcess.NotRunning:
            job.deleteLater()
        else:
            job.kill()
        return True

    def perform(self, action, data, callback=None, failed=None):
        if self.job and (action == 'snapshot' or not self.cancel_snapshot()):
            return
        if action != 'snapshot':
            self.stack.setEnabled(False)
        self.status.setText(tr('Systemzustand wird geladen …') if action == 'snapshot' else tr('Änderung wird übernommen …'))
        job = worker_process(self)
        job.setProperty('snapshot', action == 'snapshot')
        self.job = job
        timer = QTimer(job)
        timer.setSingleShot(True)
        timed_out = False
        def timeout():
            nonlocal timed_out
            timed_out = True
            job.kill()
        timer.timeout.connect(timeout)
        def done(code):
            if self.job is not job:
                return
            timer.stop()
            self.job = None
            output = bytes(job.readAllStandardOutput()).decode(errors='replace')
            error = bytes(job.readAllStandardError()).decode(errors='replace')
            job.deleteLater()
            self.stack.setEnabled(True)
            if code:
                self.status.setText(tr('Zeitüberschreitung. Bitte Systemzustand neu laden.') if timed_out else (error.strip() or tr('Systemfunktion konnte nicht gestartet werden.')))
                if failed: failed()
                return
            try:
                result = json.loads(output)
            except ValueError:
                self.status.setText(tr('Ungültige Antwort der Systemfunktion. Bitte neu laden.'))
                if failed: failed()
                return
            self.status.setText(tr('Übernommen.') if action != 'snapshot' else tr('Aktualisiert.'))
            if callback:
                callback(result)
        job.finished.connect(lambda code, _status: done(code))
        job.errorOccurred.connect(lambda error: done(-1) if error == QProcess.FailedToStart else None)
        job.start(sys.executable, [str(Path(__file__).with_name('desktop_settings.py')), action])
        job.write(json.dumps(data).encode())
        job.closeWriteChannel()
        timer.start(100000 if action == 'service' and data.get('scope') == 'system' else 60000)

    def writing_now(self):
        return bool((self.job and not self.job.property('snapshot')) or any(getattr(getattr(self, name, None), 'writing', False)
                    for name in ('default_apps', 'startup_apps', 'session_scripts', 'plasma_style', 'icons', 'colors', 'notice_rules', 'event_sounds', 'sound_theme', 'night_light', 'day_night', 'effects', 'keyboard', 'keyboard_layouts', 'pointer', 'hotspot')))

    def keep_entries(self, result):
        """Ask before entries that are not written are lost. True: closing may go on."""
        for spin in self.findChildren(QAbstractSpinBox):
            spin.interpretText()
        for item in self.drafts:  # A typed entry of a preference is written without a question.
            if item.live and item.dirty():
                item.save()
        pending = [item for item in self.drafts if item.dirty()]
        if not pending:
            return True
        names = ', '.join(dict.fromkeys(self.page_info[item.page]['title'] for item in pending))
        answer = desktop_design.ask(self, tr('Änderungen speichern?'), tr('Nicht gespeichert: {0}', names),
                                    tr('Speichern'), discard=tr('Verwerfen'))
        if answer == QMessageBox.Discard:
            return True
        if answer == QMessageBox.Yes:
            for item in pending:
                item.save()
            self.close_after_saving(pending, result)
        else:
            self.open_page(pending[0].page)
        return False

    def close_after_saving(self, pending, result):
        if not self.isVisible():
            return
        if self.job or self.writing_now():
            QTimer.singleShot(100, self, lambda: self.close_after_saving(pending, result))
            return
        unsaved = [item for item in pending if item.dirty()]
        if unsaved:
            self.open_page(unsaved[0].page)  # the page shows why its entries were not written
        else:
            self.done(result)

    def done(self, result):
        if hasattr(self, 'connection') and self.connection.busy():
            self.status.setText(tr('Bitte die laufende Systemaktion abwarten.'))
            return
        pages=getattr(self,'resource_pages',None)
        if pages is not None and not pages.can_close(): return
        if self.writing_now():
            self.status.setText(tr('Bitte die laufende Systemaktion abwarten.'))
            return
        if not self.keep_entries(result):
            return
        self.cancel_snapshot()
        self.ai.stop()
        if self.engine:
            self.engine.shutdown()
        if hasattr(self, 'extensions'): self.extensions.stop()
        if hasattr(self, 'troubleshooter'): self.troubleshooter.stop()
        if pages is not None:pages.shutdown()
        from window_geometry import remember
        remember(self,self.assistant,'windows/settings/lumen')
        super().done(result)


def main():
    if '--hardware' in sys.argv:
        from lumen_launch import executable
        import subprocess
        return subprocess.call([executable('lumen-system')])
    from app import create_app
    from PySide6.QtGui import QIcon
    app = create_app()
    app.setApplicationName('lumen-settings'); app.setApplicationDisplayName(tr('Lumen Einstellungen'))
    # Settings has a keyboard shortcut but no separate application launcher.
    app.setDesktopFileName('lumen')
    from lumen_activation import SingleWindow, present
    from settings_destinations import DESTINATIONS
    flags = {flag for flag, *_ in DESTINATIONS} | {'--hidden-wifi', '--import-wireguard'}
    request = {'pages': list(dict.fromkeys(arg for arg in sys.argv[1:] if arg in flags))}
    activation = SingleWindow('org.lumen.Settings')
    if activation.running:
        return activation.forward(request)

    dialog = SettingsDialog()
    dialog.setWindowIcon(QIcon.fromTheme('configure'))
    deferred = None

    def navigate(arguments):
        destination = dialog.open_destination(arguments)
        if '--krunner-modules' in arguments and destination == dialog.app_pages['search']:
            dialog.open_krunner_modules()
        elif '--hidden-wifi' in arguments:
            dialog.network_profiles.add_hidden()
        elif '--import-wireguard' in arguments:
            # The file picker runs a nested event loop. A warm launch must
            # acknowledge its D-Bus request before waiting for a selection.
            QTimer.singleShot(0, dialog.network_profiles.import_wireguard)

    def after_modal(_result):
        nonlocal deferred
        pending, deferred = deferred, None
        if pending is not None:
            QTimer.singleShot(0, lambda: reopen(pending))

    def reopen(request):
        nonlocal deferred
        arguments = request.get('pages', [])
        if not isinstance(arguments, list) or len(arguments) > len(flags) or any(
                not isinstance(flag, str) or flag not in flags for flag in arguments):
            raise ValueError('Invalid settings destination')
        modal = QApplication.activeModalWidget()
        if arguments == ['--krunner-modules']:
            from settings_krunner import KRunnerModules
            if isinstance(modal, KRunnerModules):
                present(dialog)
                return
        if arguments == ['--import-wireguard']:
            from settings_network_profiles import WireGuardImport
            profiles = dialog.network_profiles
            if profiles.choosing_file or isinstance(profiles.editor, WireGuardImport):
                present(dialog)
                return
        if arguments and isinstance(modal, QDialog) and modal is not dialog:
            if deferred is None:
                modal.finished.connect(after_modal, Qt.SingleShotConnection)
            deferred = request
        elif arguments:
            navigate(arguments)
        present(dialog)

    dialog.show()
    navigate(request['pages'])
    activation.bind(reopen)
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
