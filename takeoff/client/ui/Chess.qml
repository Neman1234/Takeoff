import QtQuick
import "."

Item {
    id: page
    property var dialog
    readonly property var v: chess.view
    readonly property bool listening: app.state === "Listening"

    // --- the board -----------------------------------------------------------
    Rectangle {
        id: frame
        objectName: "chessBoard"
        readonly property real cell: Math.floor(Math.min(page.width - panel.width - 76, page.height - 44) / 8)
        x: 28; y: Math.max(8, (page.height - height) / 2 - 10)
        width: cell * 8 + 8; height: width
        radius: 8
        color: Look.ink
        activeFocusOnTab: true
        Accessible.role: Accessible.Table
        Accessible.name: "Chess board. " + page.v.status
        border.width: activeFocus && cursor >= 0 ? 3 : 0; border.color: Look.accent
        property int cursor: -1          // the square the arrow keys are on
        property int grabbed: -1         // the square a piece is being dragged from

        function at(i) { return page.v.flipped ? [7 - i % 8, i >> 3] : [i % 8, 7 - (i >> 3)] }
        function square(px, py) {
            const c = Math.floor((px - 4) / cell), r = Math.floor((py - 4) / cell)
            if (c < 0 || r < 0 || c > 7 || r > 7) return -1
            return page.v.flipped ? r * 8 + 7 - c : (7 - r) * 8 + c
        }
        function step(dx, dy) {
            if (cursor < 0) { cursor = page.v.white ? 12 : 52; return }
            if (page.v.flipped) { dx = -dx; dy = -dy }
            const c = cursor % 8 + dx, r = (cursor >> 3) + dy
            if (c >= 0 && c < 8 && r >= 0 && r < 8) cursor = r * 8 + c
        }
        Keys.onLeftPressed: step(-1, 0)
        Keys.onRightPressed: step(1, 0)
        Keys.onUpPressed: step(0, 1)
        Keys.onDownPressed: step(0, -1)
        Keys.onReturnPressed: if (cursor >= 0) chess.tap(cursor, false)

        Repeater {
            model: 64
            Rectangle {
                id: sq
                required property int index
                readonly property string piece: page.v.board[index]
                readonly property bool dark: (index + (index >> 3)) % 2 === 0
                readonly property bool target: page.v.targets.indexOf(index) >= 0
                readonly property bool dragged: frame.grabbed === index && mouse.moving
                x: 4 + frame.at(index)[0] * frame.cell; y: 4 + frame.at(index)[1] * frame.cell
                z: dragged || slide.running ? 2 : 0
                width: frame.cell; height: frame.cell
                color: index === page.v.check ? "#ef8f86" : index === page.v.sel ? "#f5cf62" : page.v.hint.indexOf(index) >= 0 ? "#8fd3a8"
                     : page.v.last.indexOf(index) >= 0 ? (dark ? "#d9b94f" : "#f3dd8d") : dark ? "#6f9cc4" : "#e6f0f8"

                Text {
                    visible: frame.at(sq.index)[0] === 0
                    x: 3; y: 1; text: (sq.index >> 3) + 1
                    font.family: Look.text; font.pixelSize: 11; font.weight: Font.DemiBold; color: sq.dark ? "#ffffff" : "#2f5f8c"
                }
                Text {
                    visible: frame.at(sq.index)[1] === 7
                    anchors { right: parent.right; bottom: parent.bottom; rightMargin: 3; bottomMargin: 1 }
                    text: "abcdefgh"[sq.index % 8]
                    font.family: Look.text; font.pixelSize: 11; font.weight: Font.DemiBold; color: sq.dark ? "#ffffff" : "#2f5f8c"
                }
                Rectangle {
                    anchors.fill: parent; color: "transparent"
                    visible: frame.activeFocus && frame.cursor === sq.index
                    border.width: 3; border.color: Look.accent
                }
                Image {
                    id: img
                    width: frame.cell; height: frame.cell
                    visible: sq.piece !== "."
                    source: visible ? "pieces/" + (sq.piece === sq.piece.toUpperCase() ? "w" : "b") + sq.piece.toLowerCase() + ".svg" : ""
                    sourceSize: Qt.size(frame.cell * 2, frame.cell * 2)
                    smooth: true
                    transform: Translate {
                        id: shift
                        x: sq.dragged ? mouse.mouseX - sq.x - frame.cell / 2 : slide.dx * (1 - slide.at)
                        y: sq.dragged ? mouse.mouseY - sq.y - frame.cell / 2 : slide.dy * (1 - slide.at)
                    }
                }
                NumberAnimation {
                    id: slide
                    property real dx: 0
                    property real dy: 0
                    property real at: 1
                    target: slide; property: "at"; from: 0; to: 1; duration: Look.normal; easing.bezierCurve: Look.easeOut
                }
                Connections {
                    target: chess
                    function onMoved(a, b) {
                        if (b !== sq.index || Look.calm) return
                        const p = frame.at(a), q = frame.at(b)
                        slide.dx = (p[0] - q[0]) * frame.cell; slide.dy = (p[1] - q[1]) * frame.cell
                        slide.restart()
                    }
                }
                Rectangle {
                    visible: sq.target
                    anchors.centerIn: parent
                    readonly property bool taking: sq.piece !== "."
                    width: taking ? parent.width * 0.92 : parent.width * 0.28; height: width; radius: width / 2
                    color: taking ? "transparent" : "#8014304a"
                    border.width: taking ? 4 : 0; border.color: "#8014304a"
                }
            }
        }
        MouseArea {
            id: mouse
            property bool moving: false
            property point from
            anchors.fill: parent
            cursorShape: page.v.mine ? Qt.PointingHandCursor : Qt.ArrowCursor
            onPressed: e => {
                frame.forceActiveFocus(); frame.cursor = -1
                from = Qt.point(e.x, e.y); moving = false
                const s = frame.square(e.x, e.y)
                chess.tap(s, false)
                frame.grabbed = page.v.sel === s ? s : -1
            }
            onPositionChanged: e => { if (frame.grabbed >= 0 && Math.abs(e.x - from.x) + Math.abs(e.y - from.y) > 6) moving = true }
            onReleased: e => {
                const s = frame.square(e.x, e.y), was = frame.grabbed, m = moving
                moving = false; frame.grabbed = -1
                if (m && was >= 0 && s >= 0 && s !== was) chess.tap(s, true)
            }
            onCanceled: { moving = false; frame.grabbed = -1 }
        }

        Rectangle {
            visible: page.v.promoting
            anchors.fill: parent; radius: 8; color: "#a014304a"
            MouseArea { anchors.fill: parent; onClicked: chess.promote("") }
            Rectangle {
                anchors.centerIn: parent
                width: choices.width + 24; height: choices.height + 24; radius: 14; color: Look.paper
                Row {
                    id: choices
                    anchors.centerIn: parent; spacing: 6
                    Repeater {
                        model: [["q", "Queen"], ["r", "Rook"], ["b", "Bishop"], ["n", "Knight"]]
                        Btn {
                            id: choice
                            required property var modelData
                            width: 64; height: 64; kind: "quiet"
                            Accessible.name: modelData[1]
                            contentItem: Image { source: "pieces/" + (page.v.white ? "w" : "b") + choice.modelData[0] + ".svg"; sourceSize: Qt.size(112, 112); fillMode: Image.PreserveAspectFit }
                            onFired: chess.promote(modelData[0])
                        }
                    }
                }
            }
        }
    }

    // --- beside it --------------------------------------------------------------
    Column {
        id: panel
        width: 200
        anchors { left: frame.right; leftMargin: 24 }
        y: Math.max(2, Math.min(frame.y, page.height - 440))
        spacing: 0

        Text {
            width: parent.width; text: "Chess"
            font.family: Look.display; font.pixelSize: 26; font.weight: Font.DemiBold; color: Look.ink
        }
        Text {
            objectName: "chessStatus"
            width: parent.width; height: 44; topPadding: 2
            text: page.listening ? "Listening" : page.v.status
            wrapMode: Text.Wrap; elide: Text.ElideRight; maximumLineCount: 2
            font.family: Look.text; font.pixelSize: 15; font.weight: Font.DemiBold
            color: page.v.over ? Look.good : page.v.check >= 0 && page.v.mine ? Look.danger : Look.accent
        }
        Text { text: "Level"; topPadding: 4; bottomPadding: 6; font.family: Look.text; font.pixelSize: 13; color: Look.soft }
        Grid {
            columns: 2; spacing: 6
            Repeater {
                model: chess.levels
                Btn {
                    required property string modelData
                    required property int index
                    objectName: "level" + index
                    width: 97; height: 34; text: modelData
                    kind: page.v.level === index ? "primary" : "quiet"
                    onFired: chess.setLevel(index)
                }
            }
        }
        Item { width: 1; height: 14 }
        Rectangle {
            width: parent.width
            height: Math.max(60, frame.y + frame.height - panel.y - y - buttons.height - 14)
            radius: 11; color: Look.paper; border.width: 1; border.color: Look.line
            Text {
                visible: moves.count === 0
                anchors { fill: parent; margins: 12 }
                text: "Drag a piece, or hold Ctrl+Space and say “knight to f3”."
                wrapMode: Text.Wrap; elide: Text.ElideRight; font.family: Look.text; font.pixelSize: 13; color: Look.soft
            }
            ListView {
                id: moves
                anchors { fill: parent; margins: 8 }
                clip: true; boundsBehavior: Flickable.StopAtBounds
                model: page.v.rows
                onCountChanged: positionViewAtEnd()
                delegate: Row {
                    id: turn
                    required property var modelData
                    height: 24
                    Repeater {
                        model: 3
                        Text {
                            required property int index
                            width: index ? 72 : 34; text: turn.modelData[index] || ""
                            font.family: Look.text; font.pixelSize: 14; font.weight: index ? Font.DemiBold : Font.Normal; color: index ? Look.ink : Look.soft
                        }
                    }
                }
            }
        }
        Item { width: 1; height: 14 }
        Column {
            id: buttons
            spacing: 6
            Row {
                spacing: 6
                Btn { objectName: "chessUndo"; width: 97; text: "Take back"; enabled: page.v.ply > 0 && (page.v.over || page.v.ply > (page.v.mine ? 1 : 0)); onFired: chess.undo() }
                Btn { objectName: "chessHint"; width: 97; text: "Hint"; enabled: page.v.mine && !page.v.busy; onFired: chess.hintMe() }
            }
            Row {
                spacing: 6
                Btn { width: 97; text: "Flip"; onFired: chess.flip() }
                Btn { width: 97; text: "Resign"; enabled: page.v.ply > 0 && !page.v.over; onFired: chess.resign() }
            }
            Row {
                spacing: 6
                Btn { objectName: "playWhite"; width: 97; text: "New: White"; kind: page.v.over ? "primary" : "quiet"; onFired: page.fresh(true) }
                Btn { objectName: "playBlack"; width: 97; text: "New: Black"; onFired: page.fresh(false) }
            }
        }
    }

    function fresh(white) {
        if (page.v.over || page.v.ply < 4) chess.newGame(page.v.level, white)
        else page.dialog.ask("Start a new game?", "The game on the board will be lost.", "New game", false, () => chess.newGame(page.v.level, white))
    }
}
