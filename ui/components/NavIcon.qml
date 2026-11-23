import QtQuick

Canvas {
    id: icon
    property string kind: "home"
    property color stroke: "#73817E"
    implicitWidth: 20
    implicitHeight: 20
    onStrokeChanged: requestPaint()
    onKindChanged: requestPaint()
    Glyph {
        anchors.fill: parent
        visible: icon.kind === "settings"
        name: "settings"
        stroke: icon.stroke
        lineWidth: 1.4
    }
    onPaint: {
        var c = getContext("2d");
        c.clearRect(0, 0, width, height);
        c.strokeStyle = stroke; c.lineWidth = 1.4;
        c.lineCap = "round"; c.lineJoin = "round";
        c.beginPath();
        if (kind === "home") {
            c.moveTo(3,9); c.lineTo(10,3); c.lineTo(17,9);
            c.moveTo(5,8); c.lineTo(5,17); c.lineTo(15,17); c.lineTo(15,8);
            c.moveTo(8,17); c.lineTo(8,12); c.lineTo(12,12); c.lineTo(12,17);
        } else if (kind === "voices") {
            c.moveTo(5,7); c.lineTo(5,13); c.moveTo(10,3); c.lineTo(10,17); c.moveTo(15,6); c.lineTo(15,14);
        } else if (kind === "conversion") {
            c.moveTo(12,3); c.lineTo(5,3); c.lineTo(5,17); c.lineTo(15,17); c.lineTo(15,13);
            c.moveTo(10,10); c.lineTo(17,3); c.moveTo(12,3); c.lineTo(17,3); c.lineTo(17,8);
        }
        c.stroke();
    }
}
