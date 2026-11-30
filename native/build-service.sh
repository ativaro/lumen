#!/usr/bin/env bash
# Build Lumen's desktop service (with native/engine, native/persona and native/sentence-encoder) from
# the frozen sources in native/service/vendor.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)/service"
target="$1"
mkdir -p "$(dirname "$target")"
# CARGO_TARGET_DIR, when set, keeps the build cache; otherwise the build uses a folder of its own.
build="${CARGO_TARGET_DIR:-}"
if [ -z "$build" ]; then
    build="$(mktemp -d "$(dirname "$target")/.lumen-service-build-XXXXXX")"
    trap 'rm -rf "$build"' EXIT
fi
(cd "$root" && cargo build --release --locked --offline --target-dir "$build" --bin lumen-service --bin lumen-volumes --bin lumen-network-profiles --bin lumen-displays --bin lumen-path-search --bin lumen-calculate --bin lumen-audio-devices --bin lumen-bluetooth --bin lumen-wallpaper --bin lumen-proxy --bin lumen-shortcuts --bin lumen-pointer --bin lumen-cursors --bin lumen-colors --bin lumen-icons --bin lumen-plasma-style --bin lumen-app-style --bin lumen-session-scripts --bin lumen-recording --bin lumen-process)
install -m 0755 "$build/release/lumen-service" "$target"
install -m 0755 "$build/release/lumen-volumes" "$(dirname "$target")/lumen-volumes"
install -m 0755 "$build/release/lumen-network-profiles" "$(dirname "$target")/lumen-network-profiles"
install -m 0755 "$build/release/lumen-displays" "$(dirname "$target")/lumen-displays"
install -m 0755 "$build/release/lumen-calculate" "$(dirname "$target")/lumen-calculate"
install -m 0755 "$build/release/lumen-path-search" "$(dirname "$target")/lumen-path-search"
install -m 0755 "$build/release/lumen-audio-devices" "$(dirname "$target")/lumen-audio-devices"
install -m 0755 "$build/release/lumen-bluetooth" "$(dirname "$target")/lumen-bluetooth"
install -m 0755 "$build/release/lumen-wallpaper" "$(dirname "$target")/lumen-wallpaper"
install -m 0755 "$build/release/lumen-proxy" "$(dirname "$target")/lumen-proxy"
install -m 0755 "$build/release/lumen-shortcuts" "$(dirname "$target")/lumen-shortcuts"
install -m 0755 "$build/release/lumen-pointer" "$(dirname "$target")/lumen-pointer"
install -m 0755 "$build/release/lumen-cursors" "$(dirname "$target")/lumen-cursors"
install -m 0755 "$build/release/lumen-colors" "$(dirname "$target")/lumen-colors"
install -m 0755 "$build/release/lumen-icons" "$(dirname "$target")/lumen-icons"
install -m 0755 "$build/release/lumen-plasma-style" "$(dirname "$target")/lumen-plasma-style"
install -m 0755 "$build/release/lumen-app-style" "$(dirname "$target")/lumen-app-style"
install -m 0755 "$build/release/lumen-session-scripts" "$(dirname "$target")/lumen-session-scripts"
install -m 0755 "$build/release/lumen-recording" "$(dirname "$target")/lumen-recording"
install -m 0755 "$build/release/lumen-process" "$(dirname "$target")/lumen-process"
