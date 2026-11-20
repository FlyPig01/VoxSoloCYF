import QtQuick
import "../theme" as T

Canvas {
    id: ring
    property real progress: 0
    property color activeColor: T.Theme.accent
    property real thickness: 4
    implicitWidth: 54
    implicitHeight: 54
    antialiasing: true
    Behavior on progress { NumberAnimation { duration: 80; easing.type: Easing.OutCubic } }
    onProgressChanged: requestPaint()
    onActiveColorChanged: requestPaint()
    onThicknessChanged: requestPaint()

    onPaint: {
        var context = getContext("2d");
        context.clearRect(0, 0, width, height);
        var centerX = width / 2;
        var centerY = height / 2;
        var radius = Math.min(width, height) / 2 - thickness;
        context.beginPath();
        context.arc(centerX, centerY, radius, 0, Math.PI * 2);
        context.strokeStyle = "#E5ECE9";
        context.lineWidth = thickness;
        context.stroke();
        if (progress > 0) {
            context.beginPath();
            context.arc(centerX, centerY, radius, -Math.PI / 2,
                        -Math.PI / 2 + Math.PI * 2 * Math.min(1, progress));
            context.strokeStyle = activeColor;
            context.lineWidth = thickness;
            context.lineCap = "round";
            context.stroke();
        }
    }
}
