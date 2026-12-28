# Sourced by both user-install entry points. A working user-managed Rust
# toolchain can build the vendored crates without installing Arch's rust package.
native_packages=(gcc pkgconf make cmake qt6-base qt6-declarative layer-shell-qt libdbusmenu-glib
    dbus qt6-webengine kwindowsystem kglobalaccel kconfig krunner kservice kio ki18n kdnssd kxmlgui kcmutils
    kcolorscheme kdecoration kiconthemes ksvg fontconfig libxkbcommon libcanberra gtk3
    gsettings-desktop-schemas libarchive qt6-svg libxcursor libx11 libxrandr plasma-workspace konsole
    udisks2 'libnm>=1.40' gst-plugins-good gst-plugin-pipewire ffmpeg xdg-desktop-portal-kde ttf-liberation)
if ! cargo --version >/dev/null 2>&1 || ! rustc --version >/dev/null 2>&1; then
    native_packages+=(rust)
fi
