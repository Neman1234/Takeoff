import QtQuick
import "."

// One question in front of everything else in the window.
FocusScope {
    id: d
    property string heading: ""
    property string body: ""
    property string yes: ""
    property bool risky: true
    property var action: null
    property bool open: false
    anchors.fill: parent
    visible: opacity > 0
    enabled: open
    opacity: open ? 1 : 0
    Behavior on opacity { NumberAnimation { duration: Look.normal; easing.bezierCurve: Look.easeOut } }

    function ask(h, b, y, dangerous, then) {
        heading = h; body = b; yes = y; risky = dangerous; action = then
        open = true
        no.forceActiveFocus()
    }
    function close() { open = false }
    Keys.onEscapePressed: close()

    Rectangle { anchors.fill: parent; color: "#14304a"; opacity: 0.28 }
    MouseArea { anchors.fill: parent; hoverEnabled: true; onClicked: d.close(); onWheel: {} }

    Rectangle {
        anchors.centerIn: parent
        width: 400; height: col.implicitHeight + 48
        radius: 20
        color: Look.paper
        scale: d.open || Look.calm ? 1 : 0.96
        Behavior on scale { NumberAnimation { duration: Look.normal; easing.bezierCurve: Look.easeOut } }
        MouseArea { anchors.fill: parent }
        Column {
            id: col
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 24 }
            spacing: 8
            Text { width: parent.width; text: d.heading; wrapMode: Text.Wrap; font.family: Look.display; font.pixelSize: 20; font.weight: Font.DemiBold; color: Look.ink }
            Text { width: parent.width; text: d.body; textFormat: Text.PlainText; wrapMode: Text.Wrap; font.family: Look.text; font.pixelSize: 14; lineHeight: 1.25; color: Look.soft }
            Item { width: 1; height: 8 }
            Row {
                anchors.right: parent.right
                spacing: 8
                Btn { id: no; text: "Cancel"; onFired: d.close(); KeyNavigation.tab: ok }
                Btn { id: ok; objectName: "dialogYes"; text: d.yes; kind: d.risky ? "danger" : "primary"; KeyNavigation.tab: no; onFired: { d.close(); if (d.action) d.action() } }
            }
        }
    }
}
