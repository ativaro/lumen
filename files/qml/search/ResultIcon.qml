import QtQuick

Image {
    id: image
    required property string icon
    required property string themeName
    required property bool inView
    readonly property bool localFile: icon.startsWith("file:")
    readonly property string wanted: localFile ? icon : "image://icons/" + icon + "?" + themeName
    property string readyUrl: ""
    property string failedFile: ""

    width: 25; height: 25; sourceSize: Qt.size(25, 25)
    Accessible.ignored: true
    // Qt reads declared local files on its image thread. The themed QPixmap provider stays on the GUI thread.
    asynchronous: localFile && failedFile !== wanted
    source: readyUrl !== wanted ? "" : localFile && failedFile === wanted
            ? "image://icons/application-x-executable?" + themeName : wanted
    onStatusChanged: if (status === Image.Error && localFile && readyUrl === wanted) failedFile = wanted
    onWantedChanged: if (delay.running) delay.restart()
    // A changing query can replace a whole row before its icon is needed.
    Timer {
        id: delay
        interval: 80
        running: image.inView && image.readyUrl !== image.wanted
        onTriggered: image.readyUrl = image.wanted
    }
}
