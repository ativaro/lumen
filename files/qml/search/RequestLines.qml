pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// The lines of a request with a heading of its own (a plan of the Server), in the search window and the top bar: what the
// person agrees to in the surface's text size and colour, the lines numbered in `meta` as smaller, quieter labels.
// The line numbered `field` (the words themselves) stands in a field of its own as on the web: framed in the theme's line
// colour and in a fixed-width font. A line wraps anywhere, so nothing of it is cut.
ColumnLayout {
    id: lines
    required property var request
    required property color textColor
    required property color quietColor
    required property color lineColor
    required property int radius
    required property int textSize
    visible: !!lines.request.heading
    spacing: 2
    Repeater {
        model: lines.request.heading ? lines.request.patterns : []
        Label {
            id: line
            required property string modelData
            required property int index
            readonly property bool quiet: lines.request.meta.indexOf(index) >= 0
            readonly property bool field: lines.request.field === index
            objectName: "requestLine"
            Layout.fillWidth: true
            Layout.topMargin: quiet ? 8 : 0
            text: modelData
            textFormat: Text.PlainText
            wrapMode: Text.WrapAtWordBoundaryOrAnywhere
            color: quiet ? lines.quietColor : lines.textColor
            font.pixelSize: quiet ? 12 : lines.textSize
            leftPadding: field ? 12 : 0
            rightPadding: leftPadding
            topPadding: field ? 8 : 0
            bottomPadding: topPadding
            background: Rectangle { visible: line.field; color: "transparent"; border.color: lines.lineColor; radius: lines.radius }
            Component.onCompleted: if (field) font.family = "monospace"
        }
    }
}
