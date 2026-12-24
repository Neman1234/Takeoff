pragma Singleton
import QtQuick

// Every colour, size and curve in one place.
QtObject {
    readonly property color air: "#eef6fc"
    readonly property color airLow: "#fdf6f0"
    readonly property color paper: "#ffffff"
    readonly property color ink: "#14304a"
    readonly property color soft: "#54708a"
    readonly property color line: "#d9e6f0"
    readonly property color hover: "#e3eff8"
    readonly property color accent: "#1b6fce"
    readonly property color accentHover: "#155fb4"
    readonly property color danger: "#c8372f"
    readonly property color dangerHover: "#b02d26"
    readonly property color amber: "#9a5b0b"
    readonly property color good: "#1f7a55"

    readonly property string display: "Segoe UI Variable Display"
    readonly property string text: "Segoe UI Variable Text"
    readonly property string icons: "Segoe Fluent Icons"

    readonly property int quick: calm ? 0 : 130
    readonly property int normal: calm ? 0 : 200
    readonly property var easeOut: [0.23, 1, 0.32, 1, 1, 1]
    readonly property bool calm: calmMotion  // Windows "Animation effects" is off
}
