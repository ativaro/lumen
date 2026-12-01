#!/usr/bin/env bash
# install-sudo-cache.sh: OPTIONAL global sudo cache. Requires root.
#
# NOT part of the Lumen installation. Neither install.sh nor the package runs
# this script. Read README.md in this folder before you use it.
#
# Installs:
#   /etc/sudoers.d/20-opencode-sudo-cache
#     - timestamp_type=global + timestamp_timeout=15, so opencode's non-TTY
#       tool calls don't re-prompt for a password every time and GUI askpass
#       (ksshaskpass) works reliably.
#   A graphical askpass line in /etc/sudo.conf, if none is configured.
#
# Warning: for 15 minutes after you enter your password, every process of
# your user can run sudo without asking, in any terminal or in the background.
#
# Usage:
#   sudo ./install-sudo-cache.sh            asks for confirmation
#   sudo ./install-sudo-cache.sh --yes      no confirmation
#   sudo ./install-sudo-cache.sh --uninstall
#
# Safety: the sudoers file is validated with `visudo -cf` before it is put in
# place. On failure nothing is changed.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$HERE/20-opencode-sudo-cache"
DST="/etc/sudoers.d/20-opencode-sudo-cache"
MARK="# Added by lumen"

if [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit root ausführen:  sudo $0 $*" >&2
    exit 1
fi

if [ "${1:-}" = "--uninstall" ]; then
    echo "==> Entferne $DST"
    rm -f "$DST"
    # Remove only the askpass line this script added (marked by $MARK).
    if grep -qxF "$MARK" /etc/sudo.conf 2>/dev/null; then
        echo "==> Entferne askpass-Eintrag von Lumen aus /etc/sudo.conf"
        tmp="$(mktemp /etc/sudo.conf.lumen.XXXXXX)"
        # Also drops the blank line the installer put before the marker.
        awk -v mark="$MARK" '
            $0 == mark { held = 0; skip = 1; next }
            skip && /^[[:space:]]*Path[[:space:]]+askpass[[:space:]]/ { skip = 0; next }
            { skip = 0 }
            held { print ""; held = 0 }
            /^$/ { held = 1; next }
            { print }
            END { if (held) print "" }
        ' /etc/sudo.conf > "$tmp"
        chmod --reference=/etc/sudo.conf "$tmp"
        chown --reference=/etc/sudo.conf "$tmp"
        mv -f "$tmp" /etc/sudo.conf
    fi
    echo "Fertig."
    exit 0
fi

if [ "${1:-}" != "--yes" ]; then
    cat <<'TXT'
Achtung: Danach kann jeder Prozess deines Benutzers 15 Minuten lang sudo ohne
Passwort nutzen, in jedem Terminal und im Hintergrund, auch KI-Agenten.
Lumen braucht das nicht. Rückgängig: sudo ./install-sudo-cache.sh --uninstall
TXT
    read -r -p "Trotzdem installieren? [j/N] " answer
    case "$answer" in j|J|y|Y) ;; *) echo "Abgebrochen, nichts geändert."; exit 1 ;; esac
fi

echo "==> Prüfe sudoers-Datei"
if ! visudo -cf "$SRC"; then
    echo "Validierung fehlgeschlagen – nichts geändert." >&2
    exit 1
fi

echo "==> Installiere $DST"
install -m 0440 -o root -g root "$SRC" "$DST"

# ensure a graphical askpass is configured (KDE first, then GNOME/OpenSSH)
if ! grep -qE '^\s*Path\s+askpass' /etc/sudo.conf 2>/dev/null; then
    askpass=""
    for c in /usr/bin/ksshaskpass /usr/libexec/openssh/gnome-ssh-askpass /usr/bin/ssh-askpass; do
        [ -x "$c" ] && { askpass="$c"; break; }
    done
    if [ -n "$askpass" ]; then
        echo "==> Konfiguriere askpass: $askpass"
        printf '\n%s\nPath askpass %s\n' "$MARK" "$askpass" >> /etc/sudo.conf
    else
        echo "Hinweis: kein grafisches askpass gefunden – übersprungen." >&2
    fi
fi

echo
echo "Fertig. Wirkung: sudo-Credentials werden user-weit 15 Minuten gecacht."
echo "Rückgängig:  sudo $0 --uninstall"
