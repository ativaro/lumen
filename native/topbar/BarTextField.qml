import QtQuick
import QtQuick.Controls

// The desktop's own Quick style writes a field in the system's colours, whatever the palette says:
// dark letters on a dark theme of the bar. Every field of the bar states the theme's colours itself.
TextField {
    required property var colors
    color: colors.text
    placeholderTextColor: colors.muted
}
