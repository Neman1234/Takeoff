import QtQuick
import "."

Flickable {
    id: page
    property var dialog
    contentHeight: col.implicitHeight + 72
    clip: true
    boundsBehavior: Flickable.StopAtBounds

    function add(c) {
        dialog.ask("Connect " + c.name + "?", c.consent, "Connect", false, () => app.connectTo(c.id, ""))
    }
    // No account was found on this PC, so ask for a token.
    function askToken(id) {
        dialog.askText("Connect GitHub with a token", "Make a token on GitHub, choose what Takeoff may see, then paste it here. It is kept encrypted on this PC.",
                       "Connect", "Paste the token", "Get a token", "https://github.com/settings/personal-access-tokens/new",
                       (text) => app.connectTo(id, text))
    }
    Connections { target: app; function onTokenNeeded(id) { page.askToken(id) } }

    Column {
        id: col
        width: Math.min(page.width - 80, 600)
        x: (page.width - width) / 2; y: 20
        spacing: 10

        Text { text: "Connectors"; font.family: Look.display; font.pixelSize: 28; font.weight: Font.DemiBold; color: Look.ink }
        Text {
            width: parent.width; bottomPadding: 10
            text: app.connectorError || "Add a service and Takeoff can look things up there directly."
            textFormat: Text.PlainText; wrapMode: Text.Wrap; font.family: Look.text; font.pixelSize: 14; lineHeight: 1.2
            color: app.connectorError ? Look.danger : Look.soft
        }

        Repeater {
            model: app.connectors
            Rectangle {
                id: card
                required property var modelData
                objectName: "card-" + modelData.id
                width: col.width; height: Math.max(76, words.implicitHeight + 30); radius: 14
                color: Look.paper
                border.width: 1; border.color: Look.line
                Rectangle {
                    id: badge
                    x: 16; anchors.verticalCenter: parent.verticalCenter
                    width: 42; height: 42; radius: 12
                    color: card.modelData.on ? Look.accent : Look.hover
                    Behavior on color { ColorAnimation { duration: Look.quick } }
                    Text { anchors.centerIn: parent; text: card.modelData.icon; font.family: Look.icons; font.pixelSize: 19; color: card.modelData.on ? "#ffffff" : Look.soft }
                }
                Column {
                    id: words
                    anchors { left: badge.right; leftMargin: 14; right: action.left; rightMargin: 16; verticalCenter: parent.verticalCenter }
                    spacing: 2
                    Text { width: parent.width; text: card.modelData.name; elide: Text.ElideRight; font.family: Look.text; font.pixelSize: 15; font.weight: Font.DemiBold; color: Look.ink }
                    Text { width: parent.width; text: card.modelData.note; wrapMode: Text.Wrap; font.family: Look.text; font.pixelSize: 13; color: Look.soft }
                    Text {
                        visible: card.modelData.on
                        width: parent.width; text: card.modelData.account ? "Connected as " + card.modelData.account : "Connected"
                        textFormat: Text.PlainText; elide: Text.ElideRight; font.family: Look.text; font.pixelSize: 13; font.weight: Font.DemiBold; color: Look.good
                    }
                }
                Btn {
                    id: action
                    objectName: "connect-" + card.modelData.id
                    anchors { right: parent.right; rightMargin: 16; verticalCenter: parent.verticalCenter }
                    text: card.modelData.busy ? "Connecting" : card.modelData.on ? "Disconnect" : "Connect"
                    kind: card.modelData.on || card.modelData.busy ? "quiet" : "primary"
                    enabled: !card.modelData.busy
                    Accessible.name: text + " " + card.modelData.name
                    onFired: card.modelData.on ? app.disconnectFrom(card.modelData.id) : page.add(card.modelData)
                }
            }
        }
    }
}
