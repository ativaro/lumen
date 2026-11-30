import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

Window {
    id: indicator
    property bool microphone: false
    property bool muted: false
    property int level: 0
    property int maximum: 100
    readonly property var colors: panelData.snapshot.palette
    readonly property int surfaceRadius: colors.radius || 10
    readonly property bool wantsFrost: colors.frosted === true
    property bool frostedBackdrop: false
    function t(source) { return panelData.snapshot.labels?.[source] || source }
    function restart() { dismiss.restart(); speech.restart() }
    readonly property string label: microphone ? t("Mikrofon") : t("Lautstärke")
    readonly property string valueText: muted ? t("Stumm") : level + " %"
    title: "Lumen Sound"
    visible: false
    flags: Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput
    color: "transparent"
    width: Math.min(screen.width, Math.max(256, content.implicitWidth + 32))
    height: content.implicitHeight + 24
    Timer { id: dismiss; interval: 1600; onTriggered: indicator.hide() }
    Timer {
        id: speech; interval: 240
        onTriggered: if (indicator.visible) surface.Accessible.announce(surface.Accessible.name, Accessible.Polite)
    }
    PanoramaSurface {
        id: surface
        anchors.fill: parent
        colors: indicator.colors
        frostedBackdrop: indicator.frostedBackdrop
        radius: indicator.surfaceRadius
        border.width: 1
        Accessible.role: Accessible.StaticText
        Accessible.name: indicator.label + ", " + indicator.valueText
        ColumnLayout {
            id: content
            anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: 16; anchors.rightMargin: 16
            spacing: 8
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Kirigami.Icon {
                    Layout.preferredWidth: 20; Layout.preferredHeight: 20
                    source: indicator.microphone
                        ? (indicator.muted ? "microphone-sensitivity-muted" : "microphone-sensitivity-high")
                        : (indicator.muted ? "audio-volume-muted" : "audio-volume-high")
                    isMask: true; color: indicator.colors.text
                }
                Text { Layout.fillWidth: true; text: indicator.label; color: indicator.colors.text; font.weight: Font.DemiBold }
                Text { text: indicator.valueText; color: indicator.colors.text }
            }
            Rectangle {
                Layout.fillWidth: true; implicitHeight: 5; radius: height / 2
                color: indicator.colors.border
                Rectangle {
                    width: indicator.muted ? 0 : parent.width * Math.min(indicator.level / indicator.maximum, 1)
                    height: parent.height; radius: parent.radius; color: indicator.colors.accent
                }
            }
        }
    }
}
