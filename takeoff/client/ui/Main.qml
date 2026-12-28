import QtQuick
import "."

Window {
    id: win
    objectName: "main"
    width: 980; height: 680
    minimumWidth: 780; minimumHeight: 560
    title: "Takeoff"
    visible: false
    color: Look.air
    flags: Qt.Window | Qt.ExpandedClientAreaHint | Qt.NoTitleBarBackgroundHint

    property string page: "home"      // home, chat, chess, connectors, settings
    property string chat: ""          // the id of the open one
    readonly property var open: { app.revision; return chat ? app.chat(chat) : null }
    onOpenChanged: if (page === "chat" && (!open || !open.id)) page = "home"

    onClosing: close => {
        if (app.inCall()) { close.accepted = false; win.hide(); app.stayInCall() }
        else app.quit()
    }

    Item {
        id: everything
        anchors.fill: parent

        Rectangle {
            anchors.fill: parent
            gradient: Gradient {
                GradientStop { position: 0; color: Look.air }
                GradientStop { position: 0.62; color: "#f8fbfe" }
                GradientStop { position: 1; color: Look.airLow }
            }
        }
        // Drag the window by its top edge.
        Item {
            width: parent.width; height: 44
            DragHandler { target: null; onActiveChanged: if (active) win.startSystemMove() }
            TapHandler { onDoubleTapped: win.visibility === Window.Maximized ? win.showNormal() : win.showMaximized() }
        }

        // --- chats ---------------------------------------------------------
        Rectangle {
            id: side
            width: 272; height: parent.height
            color: "#ffffff"; opacity: 1
            Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: Look.line }

            Btn {
                id: homeButton
                x: 12; y: 16; width: parent.width - 24; height: 42
                kind: "bare"
                contentItem: Row {
                    spacing: 10; leftPadding: 2
                    Orb { width: 34; height: 34; anchors.verticalCenter: parent.verticalCenter; mood: app.state; level: app.level; visible: win.page !== "home" }
                    Text { text: "Takeoff"; leftPadding: win.page === "home" ? 8 : 0; anchors.verticalCenter: parent.verticalCenter; font.family: Look.display; font.pixelSize: 18; font.weight: Font.DemiBold; color: Look.ink }
                }
                Accessible.name: "Home"
                onFired: win.page = "home"
            }

            Text {
                visible: list.count === 0
                anchors { left: parent.left; right: parent.right; margins: 22; top: homeButton.bottom; topMargin: 20 }
                text: app.saveChats ? "What you ask Takeoff shows up here." : "Saving chats is turned off in Settings."
                wrapMode: Text.Wrap; font.family: Look.text; font.pixelSize: 13; color: Look.soft
            }

            ListView {
                id: list
                objectName: "chats"
                anchors { left: parent.left; right: parent.right; top: homeButton.bottom; bottom: board.top; topMargin: 8; bottomMargin: 8; rightMargin: 1 }
                clip: true
                model: app.chats
                boundsBehavior: Flickable.StopAtBounds
                section.property: "day"
                section.delegate: Text {
                    required property string section
                    leftPadding: 22; topPadding: 14; bottomPadding: 6
                    text: section; font.family: Look.text; font.pixelSize: 12; font.weight: Font.DemiBold; color: Look.soft
                }
                remove: Transition { NumberAnimation { property: "opacity"; to: 0; duration: Look.normal } }
                displaced: Transition { NumberAnimation { property: "y"; duration: Look.normal; easing.bezierCurve: Look.easeOut } }

                delegate: Item {
                    id: row
                    required property string chatId
                    required property string request
                    required property string when
                    required property string status
                    readonly property bool on: win.page === "chat" && win.chat === chatId
                    width: ListView.view.width; height: 54
                    activeFocusOnTab: true
                    Accessible.role: Accessible.ListItem
                    Accessible.name: request
                    Keys.onReturnPressed: { win.chat = chatId; win.page = "chat" }
                    Keys.onDeletePressed: win.askDelete(chatId, request)

                    Rectangle {
                        anchors { fill: parent; leftMargin: 10; rightMargin: 10; topMargin: 1; bottomMargin: 1 }
                        radius: 11
                        color: row.on ? "#e6f1fc" : over.hovered ? "#f1f7fc" : "transparent"
                        border.width: row.activeFocus ? 2 : 0; border.color: Look.accent
                    }
                    MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: { win.chat = row.chatId; win.page = "chat" } }
                    Column {
                        anchors { left: parent.left; leftMargin: 22; right: bin.left; rightMargin: 6; verticalCenter: parent.verticalCenter }
                        spacing: 1
                        Text { width: parent.width; text: row.request; textFormat: Text.PlainText; elide: Text.ElideRight; font.family: Look.text; font.pixelSize: 14; color: Look.ink }
                        Text {
                            text: row.when + (row.status === "done" ? "" : row.status === "running" ? "  ·  Working" : row.status === "failed" ? "  ·  Didn't work" : "  ·  Stopped")
                            font.family: Look.text; font.pixelSize: 12
                            color: row.status === "failed" ? Look.danger : row.status === "running" ? Look.accent : Look.soft
                        }
                    }
                    Btn {
                        id: bin
                        objectName: "bin"
                        anchors { right: parent.right; rightMargin: 14; verticalCenter: parent.verticalCenter }
                        width: 32; height: 32
                        kind: "bare"; icon_: "\uE74D"
                        opacity: over.hovered || row.activeFocus || activeFocus ? 1 : 0
                        Accessible.name: "Delete chat"
                        onFired: win.askDelete(row.chatId, row.request)
                    }
                    HoverHandler { id: over }
                }
            }

            Btn {
                id: board
                objectName: "chessButton"
                anchors { left: parent.left; right: parent.right; bottom: plug.top; leftMargin: 12; rightMargin: 12; bottomMargin: 4 }
                height: 42
                kind: win.page === "chess" ? "quiet" : "bare"
                icon_: "\uE7FC"; text: "Chess"
                onFired: win.page = "chess"
            }
            Btn {
                id: plug
                objectName: "connectorsButton"
                anchors { left: parent.left; right: parent.right; bottom: gear.top; leftMargin: 12; rightMargin: 12; bottomMargin: 4 }
                height: 42
                kind: win.page === "connectors" ? "quiet" : "bare"
                icon_: "\uE71B"; text: "Connectors"
                onFired: win.page = "connectors"
            }
            Btn {
                id: gear
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom; margins: 12 }
                height: 42
                kind: win.page === "settings" ? "quiet" : "bare"
                icon_: "\uE713"; text: "Settings"
                onFired: win.page = "settings"
            }
        }

        // --- the open page ---------------------------------------------------
        Item {
            id: stage
            anchors { left: side.right; right: parent.right; top: parent.top; bottom: parent.bottom; topMargin: 40 }

            component Page: Item {
                property string name
                anchors.fill: parent
                readonly property bool on: win.page === name
                opacity: on ? 1 : 0
                visible: opacity > 0
                enabled: on
                Behavior on opacity { NumberAnimation { duration: Look.quick } }
            }

            Page {
                name: "home"
                Column {
                    anchors.centerIn: parent
                    anchors.verticalCenterOffset: -20
                    width: Math.min(parent.width - 64, 520)
                    spacing: 0
                    Orb {
                        id: big
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: Math.min(300, stage.height * 0.46); height: width
                        mood: app.state
                        level: app.level
                    }
                    Text {
                        width: parent.width; horizontalAlignment: Text.AlignHCenter
                        text: app.state === "Idle" && !app.isError && app.resting ? "Hold Ctrl+Space and talk" : app.stateLabel
                        font.family: Look.display; font.pixelSize: 28; font.weight: Font.DemiBold; color: Look.ink
                    }
                    Item { width: 1; height: 6 }
                    Text {
                        width: parent.width; horizontalAlignment: Text.AlignHCenter
                        height: app.question ? 100 : 48
                        text: app.question || (app.state === "Listening" ? "Let go when you've finished." : app.resting ? "Then let go. Try “open YouTube”." : app.message)
                        textFormat: Text.PlainText; wrapMode: Text.Wrap; elide: Text.ElideRight; maximumLineCount: app.question ? 5 : 2; lineHeight: 1.2
                        font.family: Look.text; font.pixelSize: 15; color: app.isError ? Look.danger : Look.soft
                    }
                    Item { width: 1; height: 18 }
                    Item {
                        width: parent.width; height: 84
                        // The question takes the place of the Stop button's row.
                        Row {
                            anchors.horizontalCenter: parent.horizontalCenter
                            spacing: 10
                            Btn { visible: app.question !== ""; text: "Don't allow"; height: 44; onFired: app.answer(false) }
                            Btn { visible: app.question !== ""; text: "Allow"; kind: "primary"; height: 44; onFired: app.answer(true) }
                            Btn { objectName: "mainStop"; text: "Stop"; icon_: "\u25A0"; kind: "danger"; now: true; height: 44; width: 120; enabled: app.state !== "Idle"; onFired: app.stop() }
                        }
                    }
                }
                Btn {
                    anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: 20 }
                    kind: "bare"; text: "Mode: " + app.modeName
                    onFired: win.page = "settings"
                }
            }

            Page {
                name: "chat"
                Flickable {
                    anchors.fill: parent
                    contentHeight: words.implicitHeight + 80
                    clip: true; boundsBehavior: Flickable.StopAtBounds
                    Column {
                        id: words
                        width: Math.min(parent.width - 80, 600)
                        x: (parent.width - width) / 2; y: 20
                        spacing: 0
                        readonly property var c: win.open || ({})
                        Text {
                            text: (words.c.stamp || "") + (words.c.status === "failed" ? "  ·  Didn't work" : words.c.status === "stopped" ? "  ·  Stopped" : words.c.status === "running" ? "  ·  Working" : "")
                            font.family: Look.text; font.pixelSize: 13; color: words.c.status === "failed" ? Look.danger : Look.soft
                        }
                        Item { width: 1; height: 6 }
                        Text { width: parent.width; text: words.c.text || ""; textFormat: Text.PlainText; wrapMode: Text.Wrap; font.family: Look.display; font.pixelSize: 26; font.weight: Font.DemiBold; color: Look.ink }
                        Item { width: 1; height: 14; visible: result.visible }
                        Text { id: result; visible: text !== ""; width: parent.width; text: words.c.result || ""; textFormat: Text.PlainText; wrapMode: Text.Wrap; font.family: Look.text; font.pixelSize: 15; lineHeight: 1.3; color: Look.ink }
                        Item { width: 1; height: 22 }
                        Row {
                            spacing: 8
                            Btn { objectName: "again"; text: "Run again"; icon_: "\uE72C"; kind: "primary"; enabled: app.state === "Idle"; onFired: { win.page = "home"; app.runAgain(win.chat) } }
                            Btn { text: "Delete"; icon_: "\uE74D"; onFired: win.askDelete(win.chat, words.c.text) }
                        }
                        Item { width: 1; height: 30; visible: steps.count > 0 }
                        Text { visible: steps.count > 0; text: "What Takeoff did"; bottomPadding: 6; font.family: Look.text; font.pixelSize: 14; font.weight: Font.DemiBold; color: Look.ink }
                        Repeater {
                            id: steps
                            model: words.c.steps || []
                            Item {
                                id: s
                                required property var modelData
                                width: words.width; height: line.implicitHeight + 16
                                Text { y: 9; text: s.modelData.ok ? "\uE73E" : "\uE711"; font.family: Look.icons; font.pixelSize: 13; color: s.modelData.ok ? Look.good : Look.danger }
                                Text { id: line; x: 28; y: 7; width: parent.width - 28; text: s.modelData.text + (s.modelData.ok ? "" : " (didn't work)"); textFormat: Text.PlainText; wrapMode: Text.Wrap; font.family: Look.text; font.pixelSize: 14; color: Look.ink }
                            }
                        }
                    }
                }
            }

            Page {
                name: "chess"
                Chess { anchors.fill: parent; dialog: dialog }
            }

            Page {
                name: "connectors"
                Connectors { anchors.fill: parent; dialog: dialog }
            }

            Page {
                name: "settings"
                Settings { anchors.fill: parent; dialog: dialog }
            }
        }
    }

    function askDelete(id, text) {
        dialog.ask("Delete this chat?", "“" + (text.length > 90 ? text.slice(0, 90) + "…" : text) + "” will be removed from this PC. You can't get it back.",
                   "Delete", true, () => app.deleteChat(id))
    }
    Dialog { id: dialog; objectName: "dialog" }
}
