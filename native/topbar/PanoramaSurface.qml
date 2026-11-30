import QtQuick

Rectangle {
    id: surface
    required property var colors
    required property bool frostedBackdrop
    readonly property var stops: colors.frostStops || []
    color: colors.window
    gradient: frostedBackdrop ? frost : null
    Gradient {
        id: frost
        GradientStop { position: 0; color: surface.stops[0] || Qt.alpha(Qt.lighter(surface.colors.window, 1.10), 0.79) }
        GradientStop { position: 0.42; color: surface.stops[1] || Qt.alpha(surface.colors.window, 0.70) }
        GradientStop { position: 1; color: surface.stops[2] || Qt.alpha(surface.colors.window, 0.75) }
    }
    border.color: frostedBackdrop ? Qt.alpha(colors.ink || colors.text, 0.45) : colors.border
}
