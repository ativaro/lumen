#!/usr/bin/env bash
# uninstall.sh — remove the Lumen OS-integration for the current user.

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${PREFIX:-${XDG_DATA_HOME:-$HOME/.local/share}/lumen}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }

if compgen -G "${XDG_STATE_HOME:-$HOME/.local/state}/lumen/settings-backups/*/display-switch.json" >/dev/null; then
    "$PREFIX/bin/lumen-desktop-setup" --restore-display-shortcuts || exit 1
fi
if compgen -G "${XDG_STATE_HOME:-$HOME/.local/state}/lumen/settings-backups/*/settings.json" >/dev/null; then
    "$PREFIX/bin/lumen-desktop-setup" --restore-settings-shortcuts || exit 1
fi
if compgen -G "${XDG_STATE_HOME:-$HOME/.local/state}/lumen/settings-backups/*/search-activation.json" >/dev/null; then
    "$PREFIX/bin/lumen-desktop-setup" --restore-search-shortcut || exit 1
fi

for group in volume media screenshot recording system calculator clipboard; do
    prefix=$group
    [[ "$group" == recording ]] && prefix=record
    for receipt in "${XDG_STATE_HOME:-$HOME/.local/state}"/lumen/settings-backups/*/"$prefix"{,-*}.json; do
        [[ -f "$receipt" && "$receipt" != *.restored.json ]] || continue
        "$PREFIX/bin/lumen-desktop-setup" "--restore-$group-shortcuts" || exit 1
        break
    done
done
say "Entferne systemd-User-Timer"
systemctl --user disable --now lumen-topbar.service >/dev/null 2>&1 || true
rm -f "$CONFIG_HOME/systemd/user/lumen-topbar.service"
systemctl --user stop lumen-search-ready.service >/dev/null 2>&1 || true
rm -f "$CONFIG_HOME/systemd/user/lumen-search-ready.service"
systemctl --user disable --now lumen-watch.timer lumen-jobs.timer >/dev/null 2>&1 || true
systemctl --user disable --now lumen-server-connector.service >/dev/null 2>&1 || true
rm -f "$CONFIG_HOME/systemd/user/lumen-server-connector.service"
rm -f "$CONFIG_HOME/systemd/user/lumen-watch.service" \
      "$CONFIG_HOME/systemd/user/lumen-watch.timer" \
      "$CONFIG_HOME/systemd/user/lumen-jobs.service" \
      "$CONFIG_HOME/systemd/user/lumen-jobs.timer"
systemctl --user daemon-reload >/dev/null 2>&1 || true

systemctl --user disable --now lumen-sound.service >/dev/null 2>&1 || true
rm -f "$CONFIG_HOME/systemd/user/lumen-sound.service"

if [[ -x "$PREFIX/bin/lumen-files-integration" ]]; then
    "$PREFIX/bin/lumen-files-integration" remove || exit 1
fi
say "Entferne Desktop-Integration"
if [ -x "$PREFIX/bin/lumen-notification" ]; then
    "$PREFIX/bin/lumen-notification" --uninstall || { echo 'KDE-Benachrichtigungen zuerst wiederherstellen.' >&2; exit 1; }
fi
for component in clipboard jobs; do
    if [ -d "$DATA_HOME/plasma/plasmoids/org.lumen.$component" ]; then
        kpackagetool6 --type Plasma/Applet --remove "org.lumen.$component" || exit 1
    fi
done
if [ -d "$DATA_HOME/plasma/plasmoids/org.lumen.notificationhost" ]; then
    kpackagetool6 --type Plasma/Applet --remove org.lumen.notificationhost || exit 1
fi
if [ -d "$DATA_HOME/kwin/scripts/lumen-window-placement" ]; then
    kpackagetool6 --type KWin/Script --remove lumen-window-placement || exit 1
    # Drop the loaded user copy; reconfiguration also discovers any system copy.
    qdbus6 org.kde.KWin /Scripting org.kde.kwin.Scripting.unloadScript lumen-window-placement >/dev/null 2>&1 || true
    qdbus6 org.kde.KWin /KWin org.kde.KWin.reconfigure >/dev/null 2>&1 || true
fi
systemctl --user disable --now lumen-vault.timer >/dev/null 2>&1 || true
systemctl --user stop lumen-vault.service >/dev/null 2>&1 || true
rm -f "$CONFIG_HOME/systemd/user/lumen-vault.service" "$CONFIG_HOME/systemd/user/lumen-vault.timer"
systemctl --user daemon-reload >/dev/null 2>&1 || true
rm -f "$DATA_HOME/kio/servicemenus/lumen.desktop" "$DATA_HOME/kio/servicemenus/lumen-storage.desktop"
rm -f "$DATA_HOME/applications/lumen.desktop" "$DATA_HOME/applications/lumen-files.desktop"
rm -f "$DATA_HOME/kglobalaccel/lumen-display-switch.desktop"
rm -f "$DATA_HOME/kglobalaccel/lumen-clipboard.desktop"
rm -f "$DATA_HOME/kglobalaccel/lumen-calculator.desktop" "$DATA_HOME/applications/lumen-calculator.desktop"
rm -f "$DATA_HOME/kglobalaccel/lumen-settings.desktop" "$DATA_HOME/kglobalaccel/lumen-system.desktop"
rm -f "$DATA_HOME/kglobalaccel/lumen-screenshot.desktop" "$DATA_HOME/applications/lumen-screenshot.desktop"
rm -f "$DATA_HOME/kglobalaccel/org.lumen.ScreenRecording.desktop" "$DATA_HOME/applications/org.lumen.ScreenRecording.desktop"
rm -f "$DATA_HOME/applications/lumen-open.desktop" "$DATA_HOME/applications/lumen-apps.desktop" "$DATA_HOME/applications/lumen-updater.desktop"
rm -f "$DATA_HOME/applications/lumen-server-connect.desktop"
rm -f "$DATA_HOME/applications/lumen-notification.desktop"
rm -f "$DATA_HOME/applications/lumen-search.desktop" "$DATA_HOME/applications/lumen-search-preview.desktop"
rm -f "$DATA_HOME/applications/org.lumen.Desktop.desktop"
for tool in meetings household workbench radio vault inbox photos chat reader sound wissen translate; do
    rm -f "$DATA_HOME/applications/lumen-$tool.desktop" "$DATA_HOME/icons/hicolor/scalable/apps/lumen-$tool.svg"
done
rm -f "$DATA_HOME/applications/lumen-ask.desktop"
rm -f "$DATA_HOME/applications/lumen-ask-sel.desktop"
rm -f "$DATA_HOME/applications/lumen-vision.desktop" "$DATA_HOME/applications/lumen-companion.desktop" "$DATA_HOME/applications/lumen-window-capture.desktop" "$DATA_HOME/applications/lumen-region.desktop"
rm -f "$DATA_HOME/applications/lumen-sel.desktop"
rm -f "$DATA_HOME/krunner/dbusplugins/lumen-runner.desktop"
rm -f "$DATA_HOME/dbus-1/services/org.lumen.runner.service"
rm -f "$DATA_HOME/dbus-1/services/org.lumen.Desktop.service"
rm -f "$DATA_HOME/icons/hicolor/scalable/apps/lumen.svg"
krunner_autostart="$CONFIG_HOME/autostart/lumen-krunner-runner.desktop"
if [[ ! -L "$krunner_autostart" ]] && cmp -s "$PREFIX/desktop/lumen-krunner-runner.desktop" "$krunner_autostart"; then
    rm -f "$krunner_autostart"
fi
rm -f "$CONFIG_HOME/autostart/lumen-versions.desktop"

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || true

say "Laufenden KRunner-Runner beenden"
# An Arch installation can own the same session name. Stop only this copy.
/usr/bin/python3 - "$PREFIX/bin/lumen_krunner.py" <<'PY' || true
import os, signal, sys
from pathlib import Path
try:
    import dbus
except ImportError:
    sys.exit(0)
if not os.environ.get('DBUS_SESSION_BUS_ADDRESS'):
    sys.exit(0)
try:
    bus = dbus.SessionBus()
    if not bus.name_has_owner('org.lumen.runner'):
        sys.exit(0)
    daemon = bus.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus')
    owner = bus.get_name_owner('org.lumen.runner')
    pid = int(daemon.GetConnectionUnixProcessID(owner, dbus_interface='org.freedesktop.DBus'))
    fd = os.pidfd_open(pid)
    try:
        argv = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
        if len(argv) == 3 and argv[1] == os.fsencode(sys.argv[1]):
            signal.pidfd_send_signal(fd, signal.SIGTERM)
    finally:
        os.close(fd)
except (dbus.DBusException, OSError):
    pass
PY

# stop any running app
pkill -f "$PREFIX/agent-app/main.py" >/dev/null 2>&1 || true
pkill -u "$(id -u)" -x lumen-service >/dev/null 2>&1 || true

# opencode integration (MCP/commands/skill)
if [ -x "$PREFIX/bin/lumen-setup" ]; then
    say "Entferne opencode-Integration"
    "$PREFIX/bin/lumen-setup" --uninstall >/dev/null 2>&1 || true
fi

say "Entferne Programmdateien ($PREFIX)"
rm -rf "$PREFIX"

cat <<EOF

Entfernt. Hinweise:
  - Cache/Reports: rm -rf ~/.cache/lumen
  - Systempaket (falls installiert): sudo pacman -R lumen
EOF
