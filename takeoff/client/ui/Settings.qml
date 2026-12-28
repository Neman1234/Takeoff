import QtQuick
import "."

Flickable {
    id: page
    property var dialog
    contentHeight: col.implicitHeight + 72
    clip: true
    boundsBehavior: Flickable.StopAtBounds

    component Heading: Text { font.family: Look.text; font.pixelSize: 14; font.weight: Font.DemiBold; color: Look.ink }
    component Note: Text { font.family: Look.text; font.pixelSize: 13; color: Look.soft; wrapMode: Text.Wrap; lineHeight: 1.15 }
    component Line: Rectangle { width: parent.width; height: 1; color: Look.line }
    component Option: Item {
        property alias title: t.text
        property alias note: n.text
        default property alias control: slot.data
        width: parent.width; height: Math.max(words.implicitHeight, 38)
        Column {
            id: words
            anchors { left: parent.left; right: slot.left; rightMargin: 24; verticalCenter: parent.verticalCenter }
            spacing: 2
            Heading { id: t }
            Note { id: n; width: parent.width }
        }
        Item { id: slot; width: childrenRect.width; height: childrenRect.height; anchors { right: parent.right; verticalCenter: parent.verticalCenter } }
    }

    Column {
        id: col
        width: Math.min(page.width - 80, 600)
        x: (page.width - width) / 2; y: 20
        spacing: 20

        Text { text: "Settings"; font.family: Look.display; font.pixelSize: 28; font.weight: Font.DemiBold; color: Look.ink }

        Column {
            width: parent.width; spacing: 8
            Heading { text: "How Takeoff works" }
            Repeater {
                model: app.modes
                Rectangle {
                    id: choice
                    required property var modelData
                    readonly property bool on: app.mode === modelData.id
                    width: parent.width; height: 64; radius: 14
                    color: on ? "#e6f1fc" : area.containsMouse ? "#f6fafd" : Look.paper
                    border.width: on || activeFocus ? 2 : 1
                    border.color: on ? Look.accent : activeFocus ? Look.ink : Look.line
                    activeFocusOnTab: true
                    Accessible.role: Accessible.RadioButton
                    Accessible.name: modelData.name
                    Accessible.checked: on
                    function pick() {
                        if (modelData.id === "drive" && !app.driveOk)
                            page.dialog.ask("Turn on Drive?", "Takeoff will move your real mouse and type on your keyboard. Move the mouse or press Esc twice to stop it at any time. It still asks before it sends, deletes, pays or signs in.", "Turn on Drive", false, () => app.setMode("drive"))
                        else app.setMode(modelData.id)
                    }
                    Keys.onSpacePressed: pick()
                    Keys.onReturnPressed: pick()
                    Behavior on color { ColorAnimation { duration: Look.quick } }
                    Rectangle {
                        id: ring
                        x: 18; anchors.verticalCenter: parent.verticalCenter
                        width: 20; height: 20; radius: 10
                        color: "transparent"; border.width: choice.on ? 6 : 2
                        border.color: choice.on ? Look.accent : "#9bb2c4"
                        Behavior on border.width { NumberAnimation { duration: Look.quick } }
                    }
                    Column {
                        anchors { left: ring.right; leftMargin: 16; right: parent.right; rightMargin: 16; verticalCenter: parent.verticalCenter }
                        Heading { text: choice.modelData.name }
                        Note { width: parent.width; text: choice.modelData.note; elide: Text.ElideRight; wrapMode: Text.NoWrap }
                    }
                    MouseArea { id: area; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: choice.pick() }
                }
            }
        }
        Line {}
        Option {
            title: "Speak replies"; note: "Takeoff reads its answers aloud."
            Toggle { checked: app.speak; onToggled: app.setSpeak(checked); Accessible.name: "Speak replies" }
        }
        Column {
            visible: app.speak && app.voices.length > 0
            width: parent.width; spacing: 8
            Heading { text: "Voice" }
            Note { width: parent.width; text: "Choose one to hear it. What Takeoff says is sent to Google to be spoken." }
            Row {
                spacing: 8
                Repeater {
                    model: app.voices
                    Rectangle {
                        id: v
                        required property var modelData
                        readonly property bool on: app.voice === modelData.id
                        objectName: "voice-" + modelData.id
                        function pick() { app.setVoice(modelData.id) }
                        width: (col.width - 24) / 4; height: 60; radius: 14
                        color: on ? "#e6f1fc" : spot.containsMouse ? "#f6fafd" : Look.paper
                        border.width: on || activeFocus ? 2 : 1
                        border.color: on ? Look.accent : activeFocus ? Look.ink : Look.line
                        activeFocusOnTab: true
                        Accessible.role: Accessible.RadioButton
                        Accessible.name: modelData.name + ", " + modelData.note
                        Accessible.checked: on
                        Keys.onSpacePressed: pick()
                        Keys.onReturnPressed: pick()
                        Column {
                            anchors.centerIn: parent
                            Heading { anchors.horizontalCenter: parent.horizontalCenter; text: v.modelData.name }
                            Note { anchors.horizontalCenter: parent.horizontalCenter; text: v.modelData.note }
                        }
                        MouseArea { id: spot; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: v.pick() }
                    }
                }
            }
        }
        Option {
            title: "Save chats"; note: "Keeps your requests, and what Takeoff did, on this PC."
            Toggle { checked: app.saveChats; onToggled: app.setSaveChats(checked); Accessible.name: "Save chats" }
        }
        Option {
            title: "Delete all chats"; note: app.count === 0 ? "There are no saved chats." : app.count === 1 ? "1 saved chat." : app.count + " saved chats."
            Btn {
                text: "Delete all"; enabled: app.count > 0
                onFired: page.dialog.ask("Delete all chats?", "This removes every saved chat from this PC. You can't get them back.", "Delete all", true, () => app.deleteAll())
            }
        }
        Line {}
        Option {
            title: "Takeoff's browser"; note: "Works on websites without taking your keyboard or mouse. Sign in to Google there once, so Takeoff can write emails."
            Row {
                spacing: 8
                Btn { objectName: "signInBrowser"; text: "Sign in"; onFired: app.signInBrowser() }
                Btn { objectName: "showBrowser"; text: "Show"; onFired: app.showBrowser() }
            }
        }
        Line {}
        Option {
            title: "Shortcuts"; note: "Hold Ctrl+Space to talk. Press it during a task to pause. Press Esc twice to stop everything."
        }
        Option {
            title: "Quit Takeoff"; note: "Turns Takeoff off, even in a call. Closing the window does the same, except in a call: then it waits for the call to end. Minimize it to keep Ctrl+Space working."
            Btn { text: "Quit"; onFired: app.quit() }
        }
    }
}
