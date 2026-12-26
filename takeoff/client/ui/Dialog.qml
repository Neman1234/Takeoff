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
    property bool wantsText: false
    property bool secret: true
    property string hint: ""
    property string linkText: ""
    property string link: ""
    property bool open: false
    anchors.fill: parent
    visible: opacity > 0
    enabled: open
    opacity: open ? 1 : 0
    Behavior on opacity { NumberAnimation { duration: Look.normal; easing.bezierCurve: Look.easeOut } }

    function ask(h, b, y, dangerous, then) {
        heading = h; body = b; yes = y; risky = dangerous; action = then
        wantsText = false; secret = true; field.text = ""; linkText = ""
        open = true
        no.forceActiveFocus()
    }
    // The same, with a field for something secret and a link to where it comes from.
    function askText(h, b, y, placeholder, linkName, url, then) {
        ask(h, b, y, false, then)
        hint = placeholder; linkText = linkName; link = url
        wantsText = true
        field.forceActiveFocus()
    }
    // The same for something that may be read, with what it says now.
    function askPlain(h, b, y, placeholder, now, then) {
        askText(h, b, y, placeholder, "", "", then)
        secret = false
        field.text = now
    }
    function close() { open = false }
    function accept() {
        const text = field.text.trim()
        if (wantsText && !text) return
        field.text = ""
        close()
        if (action) wantsText ? action(text) : action()
    }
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
            Rectangle {
                visible: d.wantsText
                width: parent.width; height: 42; radius: 11
                color: Look.paper; border.width: field.activeFocus ? 2 : 1; border.color: field.activeFocus ? Look.accent : Look.line
                TextInput {
                    id: field
                    objectName: "dialogField"
                    anchors { fill: parent; leftMargin: 14; rightMargin: 14 }
                    verticalAlignment: TextInput.AlignVCenter; clip: true; selectByMouse: true
                    echoMode: d.secret ? TextInput.Password : TextInput.Normal; maximumLength: d.secret ? 400 : 2000
                    font.family: Look.text; font.pixelSize: 14; color: Look.ink
                    Accessible.name: d.hint
                    KeyNavigation.tab: no
                    Keys.onReturnPressed: d.accept()
                    Text { visible: !field.text; anchors.verticalCenter: parent.verticalCenter; text: d.hint; font: field.font; color: Look.soft }
                }
            }
            Btn { visible: d.wantsText && d.linkText !== ""; kind: "bare"; text: d.linkText; icon_: "\uE8A7"; onFired: Qt.openUrlExternally(d.link) }
            Item { width: 1; height: 8 }
            Row {
                anchors.right: parent.right
                spacing: 8
                Btn { id: no; text: "Cancel"; onFired: d.close(); KeyNavigation.tab: ok }
                Btn { id: ok; objectName: "dialogYes"; text: d.yes; kind: d.risky ? "danger" : "primary"; KeyNavigation.tab: no; enabled: !d.wantsText || field.text.trim() !== ""; onFired: d.accept() }
            }
        }
    }
}
