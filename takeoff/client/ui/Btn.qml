import QtQuick
import QtQuick.Templates as T
import "."

T.Button {
    id: b
    property string icon_: ""
    property string kind: "quiet"   // primary, quiet, danger, bare
    property bool now: false        // act on the way down, for Stop
    signal fired()

    onPressed: if (now) fired()
    onClicked: if (!now) fired()
    Keys.onReturnPressed: fired()

    implicitHeight: 38
    implicitWidth: Math.max(38, row.implicitWidth + (text ? 30 : 0))
    hoverEnabled: true
    scale: pressed && !Look.calm ? 0.97 : 1
    Behavior on scale { NumberAnimation { duration: Look.quick; easing.bezierCurve: Look.easeOut } }
    Accessible.name: text || T.ToolTip.text

    readonly property color ink: !enabled ? "#8ba0b2"
        : kind === "primary" || kind === "danger" ? "#ffffff" : hovered ? Look.ink : kind === "bare" ? Look.soft : Look.ink

    background: Rectangle {
        radius: 11
        color: !b.enabled ? (b.kind === "bare" ? "transparent" : "#e9f0f6")
            : b.kind === "primary" ? (b.hovered ? Look.accentHover : Look.accent)
            : b.kind === "danger" ? (b.hovered ? Look.dangerHover : Look.danger)
            : b.hovered ? Look.hover : b.kind === "bare" ? "transparent" : Look.paper
        border.width: b.visualFocus ? 2 : b.kind === "quiet" ? 1 : 0
        border.color: b.visualFocus ? Look.accent : Look.line
        Behavior on color { ColorAnimation { duration: Look.quick } }
    }
    contentItem: Item {
        Row {
            id: row
            anchors.centerIn: parent
            spacing: 8
            Text {
                visible: b.icon_ !== ""
                text: b.icon_
                font.family: Look.icons; font.pixelSize: 15
                color: b.ink
                anchors.verticalCenter: parent.verticalCenter
            }
            Text {
                visible: b.text !== ""
                text: b.text
                font.family: Look.text; font.pixelSize: 14; font.weight: Font.DemiBold
                color: b.ink
                anchors.verticalCenter: parent.verticalCenter
            }
        }
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
}
