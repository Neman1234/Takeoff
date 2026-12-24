import QtQuick
import "."

// The companion. `mood` is one of Idle, Listening, Thinking, Acting, Paused.
Item {
    id: orb
    property string mood: "Idle"
    property real level: 0
    readonly property bool busy: mood !== "Idle"

    readonly property var skies: ({
        "Idle":      ["#4b9fe6", "#cfe9fb", "#ffe3cd"],
        "Listening": ["#12a0a6", "#c6f3e9", "#fff0c9"],
        "Thinking":  ["#5a78e6", "#d9e0ff", "#f7dcf0"],
        "Acting":    ["#1874dc", "#b9ddfb", "#ffe0c2"],
        "Paused":    ["#e58a2b", "#ffe3b0", "#fff3dc"]
    })
    readonly property var sky: skies[mood] || skies["Idle"]
    readonly property real speed: ({ "Idle": 0.35, "Listening": 0.9, "Thinking": 1.7, "Acting": 1.2, "Paused": 0.3 })[mood] || 0.35

    property real pace: speed
    Behavior on pace { NumberAnimation { duration: 500 } }

    FrameAnimation {
        running: orb.visible && orb.busy && !Look.calm && orb.Window.visibility !== Window.Hidden
        onTriggered: fx.phase += Math.min(frameTime, 0.05) * orb.pace
    }
    // At rest it only drifts, so a slow tick is enough and costs next to nothing.
    Timer {
        interval: 66; repeat: true
        running: orb.visible && !orb.busy && !Look.calm && orb.Window.visibility !== Window.Hidden
        onTriggered: fx.phase += 0.066 * orb.pace
    }

    ShaderEffect {
        id: fx
        anchors.fill: parent
        blending: true
        property real phase: 2.0
        property real level: orb.mood === "Listening" ? orb.level : 0
        property real swirl: orb.mood === "Thinking" ? 1 : orb.mood === "Acting" ? 0.35 : 0
        property real pixel: 2.0 / Math.max(1, width * Screen.devicePixelRatio)
        property color deep: orb.sky[0]
        property color pale: orb.sky[1]
        property color glow: orb.sky[2]
        fragmentShader: "orb.frag.qsb"

        Behavior on level { NumberAnimation { duration: 90 } }
        Behavior on swirl { NumberAnimation { duration: 700; easing.type: Easing.OutCubic } }
        Behavior on deep { ColorAnimation { duration: 420 } }
        Behavior on pale { ColorAnimation { duration: 420 } }
        Behavior on glow { ColorAnimation { duration: 420 } }
    }
}
