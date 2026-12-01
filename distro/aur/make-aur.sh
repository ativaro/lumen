#!/usr/bin/env bash
# make-aur.sh — prepare the lumen-desktop AUR tree in distro/aur/.
#
# Fills _commit from the local release tag, refreshes the checksum of the
# GitHub tag archive and writes .SRCINFO. Run it on Arch with pacman-contrib.
#
# Usage:
#   ./distro/aur/make-aur.sh            # copy lumen.install, write .SRCINFO
#   ./distro/aur/make-aur.sh --sums     # also set _commit and sha256sums (tag must be pushed)
#
# Before the upload, build the package with makepkg and check it with namcap.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
AURDIR="$REPO/distro/aur"

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }

cp "$REPO/packaging/arch/lumen.install" "$AURDIR/lumen.install"
cd "$AURDIR"
TAG="$(bash -c 'source ./PKGBUILD >/dev/null 2>&1; printf %s "$_tag"')"

if [ "${1:-}" = "--sums" ]; then
    COMMIT="$(git -C "$REPO" rev-parse --verify "$TAG^{commit}")"
    say "Tag $TAG -> $COMMIT"
    sed -i "s/^_commit=.*/_commit=$COMMIT/" PKGBUILD
    say "updpkgsums (lädt das Tag-Archiv von GitHub)"
    updpkgsums
fi

say "Erzeuge .SRCINFO"
makepkg --printsrcinfo > .SRCINFO

cat <<INFO

$(say "AUR-Tree bereit: $AURDIR")
Prüfe vor dem Upload:
  - Tag $TAG ist auf GitHub gepusht und _commit stimmt
  - makepkg -f baut das Paket, namcap PKGBUILD und namcap *.pkg.tar.zst sind sauber
  - Maintainer-Zeile im PKGBUILD ausgefüllt

Upload (als AUR-Maintainer):
  git clone ssh://aur@aur.archlinux.org/lumen-desktop.git
  cp $AURDIR/{PKGBUILD,.SRCINFO,lumen.install} lumen-desktop/
  cd lumen-desktop && git add PKGBUILD .SRCINFO lumen.install && git commit -m 'Lumen Desktop ${TAG#v}' && git push
INFO
