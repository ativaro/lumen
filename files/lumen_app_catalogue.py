"""Installed Lumen app names, descriptions and icons for native navigation."""
from lumen_i18n import tr


def catalogue(*, include_utilities=False):
    apps = [
        ('lumen', 'Lumen', tr('Suchen, sprechen und in der Detailansicht weiterarbeiten'), 'lumen'),
        ('files', 'Lumen Files', tr('Dateien, Netzwerkorte und Vorschauen'), 'system-file-manager'),
        ('search', tr('Lumen Suche'), tr('Apps und Dateien finden, mit Lumen sprechen'), 'system-search'),
        ('companion', 'Lumen Companion', tr('Hilfe im gewählten Fenster · Schritt für Schritt'), 'video-display'),
        ('translate', 'Lumen Compose', tr('Übersetzen, umformulieren und korrigieren'), 'preferences-desktop-locale'),
        ('wissen', tr('Lumen Notes'), tr('Deine Notizen, Sammlungen und Quellen'), 'accessories-text-editor'),
        ('photos', 'Lumen Photos', tr('Deine Fotos, Sammlungen und Entdecken'), 'lumen-photos'),
        ('chat', 'Lumen Chat & Meet', tr('Nachrichten an Menschen auf deinem Server'), 'lumen-chat'),
        ('inbox', 'Lumen Inbox', tr('Nachrichten und Kalender an einem Ort'), 'mail-unread'),
        ('notification', 'Lumen Notification', tr('Meldungen, Ergebnisse und Erinnerungen'), 'notifications'),
        ('vault', 'Lumen Vault', tr('Passwörter und geschützte Einträge'), 'document-encrypt'),
        ('reader', 'Lumen Reader', tr('Lesen, markieren und vorlesen lassen'), 'application-pdf'),
        ('updater', 'Lumen Updater', tr('Lumen, Apps und Erweiterungen aktualisieren'), 'system-software-update'),
        ('system', 'Lumen System', tr('Geräte, Sound, Updates und Diagnose'), 'utilities-system-monitor'),
        ('meetings', tr('Lumen Audio Studio'), tr('Aufnahmen, Transkripte und dein persönliches Hörprogramm'), 'audio-input-microphone'),
        ('household', tr('Lumen Digitaler Haushalt'), tr('Dokumente und Fristen im Blick behalten'), 'view-calendar'),
        ('workbench', tr('Lumen Projekte'), tr('Projekte und ihre nächsten Schritte organisieren'), 'folder-development'),
        ('code', tr('Lumen Code & Automation'), tr('Werkzeuge, Automationen, Zeitpläne und Code-Projekte'), 'code-context'),
    ]

    return apps if include_utilities else [row for row in apps if row[0] not in ('search', 'updater', 'notification', 'companion', 'household', 'reader', 'translate')]
