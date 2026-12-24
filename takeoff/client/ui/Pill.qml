import QtQuick
import "."

Window {
    id: pill
    objectName: "pill"
    readonly property bool asking: app.question !== ""
    readonly property int tall: asking ? 76 + ask.implicitHeight + 14 : 76
    width: 356
    height: tall
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus
    title: "Takeoff"
    visible: false

    // Grow upwards, so the pill stays where it was put.
    property int lastTall: 76
    onTallChanged: { y -= tall - lastTall; lastTall = tall }

    Rectangle {
        id: card
        anchors.fill: parent
        anchors.margins: 2
        radius: 24
        color: "#fbfdff"
        border.width: 1
        border.color: pill.asking ? "#e9c48e" : "#c9dcea"
        Behavior on border.color { ColorAnimation { duration: Look.normal } }

        opacity: app.expanded ? 0 : 1
        scale: app.expanded && !Look.calm ? 0.95 : 1
        Behavior on opacity { NumberAnimation { duration: Look.normal; easing.bezierCurve: Look.easeOut } }
        Behavior on scale { NumberAnimation { duration: Look.normal; easing.bezierCurve: Look.easeOut } }

        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            property point grab
            property bool moved: false
            onPressed: (e) => { grab = Qt.point(e.x, e.y); moved = false }
            onPositionChanged: (e) => {
                if (!(e.buttons & Qt.LeftButton)) return
                if (!moved && Math.abs(e.x - grab.x) + Math.abs(e.y - grab.y) < 6) return
                moved = true
                pill.x += e.x - grab.x
                pill.y += e.y - grab.y
            }
            onReleased: if (moved) app.pillMoved(pill.x, pill.y + pill.height - 76)
            onClicked: (e) => {
                if (e.button === Qt.RightButton) app.openMenu()
                else if (!moved) app.expand()
            }
        }

        Item {
            id: top
            width: parent.width; height: 72
            anchors.bottom: pill.asking ? undefined : parent.bottom

            Orb {
                id: orb
                x: 8; anchors.verticalCenter: parent.verticalCenter
                width: 58; height: 58
                mood: app.state
                level: app.level
            }
            Column {
                anchors { left: orb.right; leftMargin: 8; right: buttons.left; rightMargin: 8; verticalCenter: parent.verticalCenter }
                spacing: 1
                Text {
                    width: parent.width
                    text: app.stateLabel
                    font.family: Look.text; font.pixelSize: 14; font.weight: Font.DemiBold
                    color: Look.ink
                }
                Text {
                    width: parent.width
                    visible: !pill.asking
                    text: app.state === "Listening" ? "Let go when you've finished." : app.message
                    textFormat: Text.PlainText
                    elide: Text.ElideRight; maximumLineCount: 2; wrapMode: Text.Wrap; lineHeight: 0.95
                    font.family: Look.text; font.pixelSize: 12
                    color: app.isError ? Look.danger : Look.soft
                }
            }
            Row {
                id: buttons
                anchors { right: parent.right; rightMargin: 14; verticalCenter: parent.verticalCenter }
                spacing: 4
                Btn {
                    objectName: "pillStop"
                    icon_: "\u25A0"; text: "Stop"
                    kind: "danger"; now: true
                    enabled: app.state !== "Idle"
                    focusPolicy: Qt.NoFocus
                    onFired: app.stop()
                }
            }
        }

        Column {
            id: ask
            visible: pill.asking
            anchors { left: parent.left; right: parent.right; top: top.bottom; leftMargin: 16; rightMargin: 16 }
            spacing: 12
            Text {
                width: parent.width
                text: app.question
                textFormat: Text.PlainText; wrapMode: Text.Wrap
                font.family: Look.text; font.pixelSize: 14
                color: Look.ink
            }
            Row {
                width: parent.width; spacing: 8
                Btn { width: (parent.width - 8) / 2; text: "Don't allow"; focusPolicy: Qt.NoFocus; onFired: app.answer(false) }
                Btn { width: (parent.width - 8) / 2; text: "Allow"; kind: "primary"; focusPolicy: Qt.NoFocus; onFired: app.answer(true) }
            }
        }
    }
}
