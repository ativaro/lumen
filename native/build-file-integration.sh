#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
target="$1"
capture="${2:-$(dirname "$target")/liblumenshortcutcapture.so}"
mkdir -p "$(dirname "$target")" "$(dirname "$capture")"
build="$(mktemp -d "$(dirname "$target")/.lumen-file-integration-XXXXXX")"
trap 'rm -rf "$build"' EXIT
cmake -S "$root/file-dialog" -B "$build" -DCMAKE_BUILD_TYPE=Release -DPython3_EXECUTABLE=/usr/bin/python3
cmake --build "$build" --parallel 2
install -m 0755 "$build/lumen-file-integration" "$target"
install -m 0755 "$build/lumen-trash" "$(dirname "$target")/lumen-trash"
install -m 0755 "$build/lumen-default-apps" "$(dirname "$target")/lumen-default-apps"
install -m 0755 "$build/lumen-runner-modules" "$(dirname "$target")/lumen-runner-modules"
install -m 0755 "$build/lumen-autostart" "$(dirname "$target")/lumen-autostart"
install -m 0755 "$build/lumen-notice-settings" "$(dirname "$target")/lumen-notice-settings"
install -m 0755 "$build/lumen-proxy-config" "$(dirname "$target")/lumen-proxy-config"
install -m 0644 "$build/liblumenshortcutcapture.so" "$capture"
install -m 0644 "$build/liblumenfilepicker.so" "$(dirname "$capture")/liblumenfilepicker.so"
install -m 0755 "$build/lumen-cursor-platform" "$(dirname "$target")/lumen-cursor-platform"
install -m 0755 "$build/lumen-color-platform" "$(dirname "$target")/lumen-color-platform"
install -m 0755 "$build/lumen-icon-platform" "$(dirname "$target")/lumen-icon-platform"
install -m 0755 "$build/lumen-plasma-style-platform" "$(dirname "$target")/lumen-plasma-style-platform"
install -m 0755 "$build/lumen-app-style-platform" "$(dirname "$target")/lumen-app-style-platform"
