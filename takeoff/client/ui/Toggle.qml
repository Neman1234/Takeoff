import QtQuick
import QtQuick.Templates as T
import "."

T.Switch {
    id: s
    implicitWidth: 46; implicitHeight: 28
    indicator: Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: s.checked ? Look.accent : "#a9bccb"
        border.width: s.visualFocus ? 2 : 0
        border.color: Look.ink
        Behavior on color { ColorAnimation { duration: Look.quick } }
        Rectangle {
            width: 22; height: 22; radius: 11; y: 3
            x: s.checked ? parent.width - width - 3 : 3
            color: "white"
            Behavior on x { NumberAnimation { duration: Look.normal; easing.bezierCurve: Look.easeOut } }
        }
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
}
