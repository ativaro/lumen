"""Install desktop resources; --apply sets up the desktop, --refresh-decoration updates legacy Lumen frames."""
from lumen_i18n import tr
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time

from appearance import DESIGNS
from lumen_desktop_theme import ARTWORK, apply, prepare, prepare_decoration, refresh_decoration


DESKTOP_ROUTES = ('display-switch', 'settings', 'system', 'calculator', 'clipboard')
SCREENSHOT_ROUTES = ('screenshot', 'screenshot-full', 'screenshot-region', 'screenshot-active', 'screenshot-pointer')


RECORDING_ROUTES = ('record-screen', 'record-window', 'record-region')
# plasmashellrc holds what the applets file does not: height, length and hiding of each panel.
SAVED = ('plasma-org.kde.plasma.desktop-appletsrc', 'plasmashellrc', 'plasmarc', 'kwinrc', 'Lumen/Assistant.conf')
SHORTCUT_FILE = 'kglobalshortcutsrc'


def mute_handoff_message(reason):
    return {
        'search-activation-unavailable': tr('Der direkte Suchstart ist in dieser Sitzung noch nicht verfügbar.'),
        'external-clipboard': tr('Ein eigenständiger Zwischenablage-Dienst ist aktiv. Super+V bleibt bei Plasma.'),
        'capture-unavailable': tr('Der Fensterverwalter stellt die benötigte Bildschirmaufnahme nicht bereit.'),
        'plasma-mute-active': tr('Hebe zuerst die Gruppenstummschaltung in Plasma auf.'),
        'plasma-push-to-talk-assigned': tr('Die Mikrofon-Stummtaste bleibt bei Plasma, solange Push-to-Talk belegt ist.'),
        'lumen-mute-active': tr('Hebe zuerst die Gruppenstummschaltung in Lumen auf.'),
    }.get(reason, reason)


def launch_shortcuts(command, plan=None):
    from lumen_launch import executable
    result = subprocess.run([executable('lumen-shortcuts'), command], input=json.dumps(plan),
                            text=True, capture_output=True, check=True, timeout=20)
    reply = json.loads(result.stdout)
    if 'error' in reply:
        raise RuntimeError(tr('Tastenkürzel konnten nicht übernommen werden.') + ' ' + mute_handoff_message(reply['error']))
    return reply


def backups_dir():
    return Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'lumen/settings-backups'


def configure_key_route(route, folder=None, *, quiet=False):
    from PySide6.QtCore import QStandardPaths
    is_volume = route.startswith('volume-')
    if is_volume and not shutil.which('pactl'):
        return None
    launcher = 'screenshot' if route in SCREENSHOT_ROUTES else route
    desktop_id = 'org.lumen.ScreenRecording' if route in RECORDING_ROUTES else f'lumen-{launcher}'
    plan = launch_shortcuts('--plan-' + route)
    if plan.get('deferred') and not quiet:
        print(mute_handoff_message(plan['deferred']), file=sys.stderr)
    if plan['keys']:
        if route == 'search-activation':
            entry = QStandardPaths.locate(QStandardPaths.GenericDataLocation, 'applications/org.lumen.Desktop.desktop')
            if not entry or not os.access(entry, os.R_OK):
                raise ValueError(tr('Der Starter für das Tastenkürzel fehlt.'))
        elif not route.startswith(('volume-', 'media-')):
            entry = QStandardPaths.locate(QStandardPaths.GenericDataLocation, f'kglobalaccel/{desktop_id}.desktop')
            if not entry:
                raise ValueError(tr('Der Starter für das Tastenkürzel fehlt.'))
            if not os.access(entry, os.R_OK | os.X_OK):
                raise ValueError(tr('Der Starter für das Tastenkürzel lässt sich nicht ausführen.'))
        if route == 'calculator':
            from lumen_launch import executable
            executable('lumen-search')
            executable('lumen-calculate')
            if not Path(__file__).with_name('calculator_window.py').is_file():
                raise ValueError(tr('Der lokale Rechner ist nicht verfügbar.'))
        if route in ('system', 'clipboard'):
            from lumen_launch import executable
            executable(f'lumen-{route}')
        if route in SCREENSHOT_ROUTES:
            from lumen_launch import executable
            for binary in ('lumen-region', 'lumen-screenshot'):
                executable(binary)
        if route in RECORDING_ROUTES:
            from lumen_launch import executable
            executable('lumen-screen-recording')
        if folder is None:
            folder = backups_dir() / (route + '-' + str(time.time_ns()))
            folder.mkdir(parents=True, mode=0o700)
        # Save the original ownership before the native helper transfers either key.
        receipt = folder / (route + '.json')
        with receipt.open('x') as output:
            json.dump(plan, output)
        result = launch_shortcuts('--route-' + route, plan)
        if result.get('deferred') and not quiet:
            print(mute_handoff_message(result['deferred']), file=sys.stderr)
        moved = result['moved']
        if moved:
            if set(moved) != set(plan['keys']):
                temporary = receipt.with_suffix('.tmp')
                temporary.write_text(json.dumps({**plan, 'keys': moved}))
                temporary.replace(receipt)
            return receipt
        receipt.unlink()


def volume_routes():
    return launch_shortcuts('--volume-routes')['routes']


def configure_volume_shortcuts(folder=None):
    return configure_key_group(volume_routes(), folder)


def configure_key_group(routes, folder=None):
    moved = []
    try:
        for route in routes:
            receipt = configure_key_route(route, folder)
            if receipt:
                moved.append((route, receipt))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        for route, receipt in reversed(moved):
            restore_key_route(route, receipt)
        raise
    return [receipt for _, receipt in moved]


def restore_key_route(route, receipt):
    if receipt.exists():
        launch_shortcuts('--restore-' + route, json.loads(receipt.read_text()))
        receipt.rename(receipt.with_suffix('.restored.json'))


def restore_search_shortcut():
    directory = backups_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Opting out is meaningful even before the first successful login handoff.
    (directory / 'search-activation-disabled').touch(mode=0o600)
    for receipt in sorted(directory.glob('*/search-activation.json'), reverse=True):
        restore_key_route('search-activation', receipt)


def install_resources():
    data = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    for _, name in DESIGNS:
        prepare(name)
        prepare_decoration(name)
    for wallpaper in (ARTWORK / 'wallpapers').iterdir():
        target = data / 'wallpapers' / wallpaper.name
        # Existing wallpaper packages can contain user edits.
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(wallpaper, target)
    return data


def restore_command(backup):
    """The whole line for a text console: with a per-user installation the starter is not on the search path."""
    from lumen_launch import executable
    return shlex.join([executable('lumen-desktop-setup'), '--restore', str(backup)])


def configure_desktop(design, saved=None):
    """`saved` gets the line that leads back as soon as the backup exists, before anything is changed."""
    from desktop_settings import PLASMA, run
    # Require a live Plasma session before making any changes.
    screens = json.loads(run(PLASMA + ['print(JSON.stringify(desktops().map(function(d){return d.screen;})));']))
    if not screens or any(screen < 0 for screen in screens):
        raise ValueError(tr('Plasma muss zuerst vollständig mit einem aktiven Desktop gestartet sein.'))
    config = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state'))
    backup = state / 'lumen/settings-backups' / ('desktop-' + str(time.time_ns()))
    backup.mkdir(parents=True, mode=0o700)
    names = [*SAVED, SHORTCUT_FILE]
    missing = []
    for name in names:
        source = config / name
        if source.is_file():
            target = backup / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        else:
            missing.append(name)
    (backup / 'missing.json').write_text(json.dumps(missing))
    previous = subprocess.run(['systemctl','--user','is-enabled','lumen-topbar.service'],capture_output=True,text=True)
    (backup/'topbar-enabled.json').write_text(json.dumps(previous.stdout.strip() in ('enabled','enabled-runtime')))
    print(tr('Sicherung:'), backup, flush=True)
    way_back = restore_command(backup)
    if saved:
        saved(way_back)
    data = install_resources()
    apply({'design': design})
    from PySide6.QtCore import QSettings
    settings = QSettings('Lumen', 'Assistant')
    settings.setValue('appearance', design)
    settings.sync()
    wallpaper = data / 'wallpapers/LumenLichtstrom/contents/images'
    image = next(wallpaper.glob('*.png'))
    options = {'wallpaper': image.as_uri()}
    script = 'var options = ' + json.dumps(options) + ';\n' + (ARTWORK / 'topbar.js').read_text() + '\n' + (ARTWORK / 'layout.js').read_text()
    subprocess.run(['systemctl','--user','daemon-reload'],check=True)
    subprocess.run(['systemctl','--user','start','lumen-topbar.service'],check=True)
    # The service is ready before any previous top panel is removed.
    run(['qdbus6','org.lumen.Topbar','/Topbar'])
    from desktop_settings import configure_launch_shortcuts
    shortcuts = configure_launch_shortcuts()
    (backup/'launch-shortcuts.json').write_bytes(Path(shortcuts['backup']).read_bytes())
    for route in DESKTOP_ROUTES:
        configure_key_route(route, backup)
    configure_key_group(SCREENSHOT_ROUTES, backup)
    configure_key_group(RECORDING_ROUTES, backup)
    configure_volume_shortcuts(backup)
    configure_key_group(launch_shortcuts('--media-routes')['routes'], backup)
    bridge = (ARTWORK/'topbar.js').read_text()
    token=str(time.time_ns())
    run(PLASMA+[bridge+'\ninstallLumenNotificationHost('+json.dumps(token)+');'])
    for attempt in range(50):
        if run(PLASMA+[bridge+'\nprint(lumenNotificationHostReady('+json.dumps(token)+'));']).strip()=='true':break
        time.sleep(.1)
    else:raise ValueError(tr('Der Lumen-Mitteilungsdienst ist nicht bereit; vorhandene Panels bleiben erhalten.'))
    result = json.loads(run(PLASMA + [script]))
    run(PLASMA+[bridge+"\nactivateLumenNotificationHost();"])
    subprocess.run(['systemctl','--user','enable','lumen-topbar.service'],check=True)
    retire_topbar_code(backup)
    (backup / 'created-panels.json').write_text(json.dumps(result, indent=2))
    print(tr('Lumen-Desktop eingerichtet. Rückweg nach Abmeldung in einer Textkonsole:'), way_back, sep='\n')
    return result


def retire_topbar_code(backup):
    data=Path(os.environ.get('XDG_DATA_HOME',Path.home()/'.local/share'))
    old=[data/'plasma/plasmoids'/('org.lumen.'+name) for name in ('agent','islands','system','search','control','appmenu','topbarcontext')]
    old.append(ARTWORK/'appmenu.js')
    for path in old:
        if path.exists() or path.is_symlink():
            target=backup/'retired-code'/path.name;target.parent.mkdir(exist_ok=True)
            shutil.move(str(path),str(target))


def restore_shortcuts(folder):
    routes = [*DESKTOP_ROUTES, *SCREENSHOT_ROUTES, *RECORDING_ROUTES]
    if any(path for path in Path(folder).glob('volume-*.json') if not path.name.endswith('.restored.json')):
        routes.extend(volume_routes())
    if any(path for path in Path(folder).glob('media-*.json') if not path.name.endswith('.restored.json')):
        routes.extend(launch_shortcuts('--media-routes')['routes'])
    for route in routes:
        restore_key_route(route, Path(folder) / (route + '.json'))
    shortcuts = Path(folder)/'launch-shortcuts.json'
    if shortcuts.exists():
        from desktop_settings import restore_launch_shortcuts
        snapshot = json.loads(shortcuts.read_text())
        # A later login may have migrated the old launcher after this backup was made.
        # Return its key first, unless the direct launcher was already in the snapshot.
        if not any(row['action'][:2] == ['org.lumen.Desktop.desktop', '_launch']
                   and 0x10000020 in row['keys'] for row in snapshot['actions']):
            restore_search_shortcut()
        restore_launch_shortcuts(snapshot)


def restore(folder):
    # The shortcut service lives in the window manager. In the text console it is gone, so nothing can be
    # handed back through it; its file then goes back with the others.
    live = subprocess.run(['qdbus6', 'org.kde.kglobalaccel', '/kglobalaccel'],
                          capture_output=True, timeout=5).returncode == 0
    retired=Path(folder)/'retired-code'
    data=Path(os.environ.get('XDG_DATA_HOME',Path.home()/'.local/share'))
    targets={path:(ARTWORK/'appmenu.js' if path.name=='appmenu.js' else data/'plasma/plasmoids'/path.name) for path in retired.iterdir()} if retired.exists() else {}
    if any(path.exists() or path.is_symlink() for path in targets.values()):
        raise ValueError(tr('Ein früheres Topbar-Paket wurde zwischenzeitlich erneut installiert. Rückweg zuerst prüfen.'))
    # Plasma must be logged out so it cannot overwrite the recovered configuration.
    check = subprocess.run(['qdbus6', 'org.kde.plasmashell', '/PlasmaShell'],
                           capture_output=True, timeout=5)
    if check.returncode == 0:
        raise ValueError(tr('Zum Wiederherstellen von Plasma abmelden und den Befehl in einer Textkonsole ausführen.'))
    folder = Path(folder)
    missing = json.loads((folder / 'missing.json').read_text())
    if live:  # only now: a refused restore has changed nothing
        restore_shortcuts(folder)
    config = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    names = list(SAVED)
    if not live:
        if SHORTCUT_FILE in missing or (folder / SHORTCUT_FILE).is_file():
            names.append(SHORTCUT_FILE)
            # As after a handed back search key: the next sign-in does not take it again.
            backups_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
            (backups_dir() / 'search-activation-disabled').touch(mode=0o600)
        else:
            print(tr('Diese ältere Sicherung enthält keine Tastenkürzel. Prüfe sie nach der Anmeldung in den Systemeinstellungen.'))
    for name in names:
        target = config / name
        if name in missing:
            target.unlink(missing_ok=True)
        elif name != 'plasmashellrc' or (folder / name).is_file():  # older backups do not know it: it stays
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(folder / name, target)
    enabled = folder/'topbar-enabled.json'
    if enabled.exists():
        subprocess.run(['systemctl','--user','--no-reload','enable' if json.loads(enabled.read_text()) else 'disable','lumen-topbar.service'],check=True)
    for source,target in targets.items():
        target.parent.mkdir(parents=True,exist_ok=True);shutil.move(str(source),str(target))
    print(tr('Konfiguration wiederhergestellt. Jetzt bei Plasma anmelden.'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help=tr('Lumen-Theme und Hintergrund aktivieren; vorhandene Panels werden nach einer Sicherung ersetzt'))
    mode.add_argument('--display-shortcuts', dest='apply_route', action='store_const', const='display-switch', help=tr('Bildschirm-Tastenkürzel für Lumen übernehmen'))
    mode.add_argument('--restore-display-shortcuts', dest='restore_route', action='store_const', const='display-switch', help=tr('Bildschirm-Tastenkürzel zurückgeben'))
    mode.add_argument('--settings-shortcuts', dest='apply_route', action='store_const', const='settings', help=tr('Einstellungen-Tastenkürzel für Lumen übernehmen'))
    mode.add_argument('--restore-settings-shortcuts', dest='restore_route', action='store_const', const='settings', help=tr('Einstellungen-Tastenkürzel zurückgeben'))
    mode.add_argument('--system-shortcuts', dest='apply_route', action='store_const', const='system', help=tr('Systemaktivität mit Super+Esc öffnen'))
    mode.add_argument('--calculator-shortcuts', dest='apply_route', action='store_const', const='calculator', help=tr('Rechnertaste mit Lumen verwenden'))
    mode.add_argument('--restore-calculator-shortcuts', dest='restore_route', action='store_const', const='calculator', help=tr('Rechnertaste zurückgeben'))
    mode.add_argument('--clipboard-shortcuts', dest='apply_route', action='store_const', const='clipboard', help=tr('Zwischenablage mit Super+V öffnen'))
    mode.add_argument('--search-shortcut', dest='apply_route', action='store_const', const='search-activation',
                      help=tr('Lumen Suche mit Super+Leertaste direkt öffnen'))
    mode.add_argument('--restore-search-shortcut', dest='restore_route', action='store_const', const='search-activation',
                      help=tr('Super+Leertaste an den bisherigen Suchstarter zurückgeben'))
    mode.add_argument('--refresh-search-shortcut', action='store_true', help=argparse.SUPPRESS)
    mode.add_argument('--restore-clipboard-shortcuts', dest='restore_route', action='store_const', const='clipboard', help=tr('Tastenkürzel für die Zwischenablage zurückgeben'))
    mode.add_argument('--restore-system-shortcuts', dest='restore_route', action='store_const', const='system', help=tr('Tastenkürzel für den Systemmonitor zurückgeben'))
    mode.add_argument('--volume-shortcuts', action='store_true', help=tr('Standard-Lautstärketasten mit Lumen Sound verwenden'))
    mode.add_argument('--restore-volume-shortcuts', action='store_true', help=tr('Übernommene Lautstärketasten zurückgeben'))
    mode.add_argument('--recording-shortcuts', action='store_true', help=tr('Bildschirmvideos mit Lumen aufnehmen'))
    mode.add_argument('--restore-recording-shortcuts', action='store_true', help=tr('Übernommene Videokürzel zurückgeben'))
    mode.add_argument('--screenshot-shortcuts', action='store_true', help=tr('Bildschirmfotos mit Lumen aufnehmen'))
    mode.add_argument('--restore-screenshot-shortcuts', action='store_true', help=tr('Übernommene Bildschirmfoto-Kürzel zurückgeben'))
    mode.add_argument('--media-shortcuts', action='store_true', help=tr('Standard-Medientasten mit Lumen verwenden'))
    mode.add_argument('--restore-media-shortcuts', action='store_true', help=tr('Übernommene Medientasten zurückgeben'))
    parser.add_argument('--refresh-decoration', action='store_true', help=tr('Aktive ältere Lumen-Fensterdekoration auf Fein aktualisieren'))
    parser.add_argument('--theme', choices=[name for _, name in DESIGNS], default='glass')
    mode.add_argument('--restore', metavar='BACKUP', help=tr('Gesicherte Konfiguration nach Abmeldung wiederherstellen'))
    args = parser.parse_args()
    if args.restore and args.refresh_decoration:
        parser.error(tr('--restore kann nicht mit --apply kombiniert werden'))
    try:
        if args.restore:
            restore(args.restore)
        elif args.refresh_search_shortcut:
            # A previous transfer or explicit restore records the user's choice. A manual
            # invocation can still opt in again. Other shortcuts are never part of this step.
            if not (backups_dir() / 'search-activation-disabled').exists() and not any(
                    backups_dir().glob('*/search-activation*.json')):
                configure_key_route('search-activation', quiet=True)
        elif args.apply_route:
            receipt = configure_key_route(args.apply_route)
            if receipt:
                print(receipt)
        elif args.restore_route:
            route = args.restore_route
            if route == 'search-activation':
                restore_search_shortcut()
            else:
                for receipt in sorted(backups_dir().glob('*/' + route + '.json'), reverse=True):
                    restore_key_route(route, receipt)
        elif args.screenshot_shortcuts or args.recording_shortcuts:
            for receipt in configure_key_group(RECORDING_ROUTES if args.recording_shortcuts else SCREENSHOT_ROUTES):
                print(receipt)
        elif args.restore_screenshot_shortcuts or args.restore_recording_shortcuts:
            for route in (RECORDING_ROUTES if args.restore_recording_shortcuts else SCREENSHOT_ROUTES):
                for receipt in sorted(backups_dir().glob('*/' + route + '.json'), reverse=True):
                    restore_key_route(route, receipt)
        elif args.volume_shortcuts:
            for receipt in configure_volume_shortcuts():
                print(receipt)
        elif args.media_shortcuts:
            for receipt in configure_key_group(launch_shortcuts('--media-routes')['routes']):
                print(receipt)
        elif args.restore_volume_shortcuts or args.restore_media_shortcuts:
            routes = volume_routes() if args.restore_volume_shortcuts else launch_shortcuts('--media-routes')['routes']
            for route in routes:
                for receipt in sorted(backups_dir().glob('*/' + route + '.json'), reverse=True):
                    restore_key_route(route, receipt)
        elif args.apply:
            configure_desktop(args.theme)
        else:
            install_resources()
            refreshed = (args.refresh_decoration and os.environ.get('DBUS_SESSION_BUS_ADDRESS')
                         and all(shutil.which(command) for command in ('kreadconfig6', 'kwriteconfig6', 'qdbus6'))
                         and refresh_decoration())
            print(tr('Lumen Fein aktiviert; Fensteraktionen rechts.') if refreshed else
                  tr('Vier Themes und elf Hintergrundbilder installiert; Desktop unverändert.'))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
