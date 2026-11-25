import QtQuick
import "../theme" as T

Canvas {
    id: wave
    property string waveState: "idle"
    property real level: 0
    property bool hovered: false
    property bool pressed: false
    property bool motionEnabled: visible
    property real phase: 0.7
    readonly property bool active: waveState === "running"
    readonly property bool starting: waveState === "preparing"
    readonly property bool stopping: waveState === "cancelling" || waveState === "stopping"
    property real envelope: active ? Math.min(1, Math.sqrt(Math.max(0, level) * 2.6)) : 0
    property real open: pressed ? 0.35 : hovered ? 1 : 0
    property real energy: starting ? 1 : active ? 0.45 : 0
    property real compression: stopping ? 0.68 : 1
    implicitWidth: 200
    implicitHeight: 200
    antialiasing: true
    renderStrategy: Canvas.Immediate
    Behavior on envelope { enabled: wave.motionEnabled; NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
    Behavior on open { enabled: wave.motionEnabled; NumberAnimation { duration: 240; easing.type: Easing.OutCubic } }
    Behavior on energy { enabled: wave.motionEnabled; NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
    Behavior on compression { enabled: wave.motionEnabled; NumberAnimation { duration: 230; easing.type: Easing.InOutCubic } }
    onEnvelopeChanged: if (visible) requestPaint()
    onOpenChanged: if (visible) requestPaint()
    onEnergyChanged: if (visible) requestPaint()
    onCompressionChanged: if (visible) requestPaint()
    onWaveStateChanged: if (visible) requestPaint()
    onVisibleChanged: if (visible) requestPaint()

    Timer {
        interval: 33
        repeat: true
        running: wave.motionEnabled && (wave.active || wave.starting || wave.stopping
            || wave.open > 0.01 || wave.envelope > 0.01)
        onTriggered: {
            wave.phase = (wave.phase + (wave.starting ? 0.14 : 0.11)) % (4 * Math.PI);
            wave.requestPaint();
        }
    }

    onPaint: {
        var context = getContext("2d");
        context.clearRect(0, 0, width, height);
        var turn = Math.PI * 2;
        var size = Math.min(width, height);
        var t = phase;
        var amplitude = 0.75 + 8 * open + 3 * energy + 14 * envelope;
        var breathing = (Math.sin(t * 0.5) + 1) / 2;
        context.save();
        context.translate(width / 2, height / 2);
        context.scale(size / 200, size / 200);
        context.lineCap = "round";

        // Opposing phases make each contour stretch and turn around the center.
        for (var ring = 0; ring < 2; ring++) {
            var baseRadius = 63 + ring * 8 + open * (2 + 3 * breathing) + energy * 2 * breathing;
            var ink = context.createLinearGradient(-72, -65, 72, 65);
            ink.addColorStop(0, ring === 0 ? "#B7F9DF" : "#8AE9D1");
            ink.addColorStop(0.55, ring === 0 ? "#5FD8BE" : "#62CBB8");
            ink.addColorStop(1, ring === 0 ? "#4FC2AA" : "#48A995");
            context.beginPath();
            for (var point = 0; point <= 96; point++) {
                var angle = turn * point / 96;
                var swell = 0.57 * Math.sin(3 * angle - t + ring * 1.1)
                          + 0.29 * Math.sin(5 * angle + 2 * t - ring * 1.4)
                          + 0.14 * Math.sin(8 * angle - t * 0.5);
                var radius = (baseRadius + swell * amplitude) * compression;
                var x = Math.cos(angle) * radius;
                var y = Math.sin(angle) * radius;
                if (point === 0) context.moveTo(x, y); else context.lineTo(x, y);
            }
            context.closePath();
            context.lineWidth = ring === 0 ? 2.4 : 1.25;
            context.strokeStyle = ink;
            context.globalAlpha = ring === 0 ? 0.96 : 0.86;
            context.stroke();
        }

        if (energy > 0.01 || open > 0.01) {
            var orbit = (79 + open * 7 + 2 * breathing) * compression;
            context.beginPath();
            context.arc(0, 0, orbit, t - 0.8, t + 0.35 + 0.45 * breathing);
            context.strokeStyle = T.Theme.accentBright;
            context.lineWidth = 1.8;
            context.globalAlpha = Math.min(0.85, energy + open * 0.4);
            context.stroke();
            context.beginPath();
            context.arc(0, 0, orbit - 4, -t + 1.8, -t + 2.55);
            context.strokeStyle = T.Theme.audioCyan;
            context.lineWidth = 1.4;
            context.stroke();
        }
        context.restore();
    }
}
