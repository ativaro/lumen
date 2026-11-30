#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
read -r -a flags <<< "$(pkg-config --cflags --libs Qt6Widgets Qt6DBus x11 xrandr)"
g++ -std=c++17 -O2 -Wall -Wextra -fPIC "$root/screenshot.cpp" "$root/x11capture.cpp" "${flags[@]}" -lLayerShellQtInterface -o "$1"
