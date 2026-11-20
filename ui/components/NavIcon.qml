import QtQuick

Canvas {
    id: icon
    property int kind: 0
    property color stroke: "#73817E"
    implicitWidth: 20
    implicitHeight: 20
    onStrokeChanged: requestPaint()
    onKindChanged: requestPaint()
    onPaint: {
        var c = getContext("2d");
        c.clearRect(0, 0, width, height);
        c.strokeStyle = stroke; c.lineWidth = 1.4;
        c.lineCap = "round"; c.lineJoin = "round";
        c.beginPath();
        if (kind === 0) {
            c.moveTo(3,9); c.lineTo(10,3); c.lineTo(17,9);
            c.moveTo(5,8); c.lineTo(5,17); c.lineTo(15,17); c.lineTo(15,8);
            c.moveTo(8,17); c.lineTo(8,12); c.lineTo(12,12); c.lineTo(12,17);
        } else if (kind === 1) {
            c.moveTo(5,7); c.lineTo(5,13); c.moveTo(10,3); c.lineTo(10,17); c.moveTo(15,6); c.lineTo(15,14);
        } else if (kind === 2) {
            c.arc(10,10,6,-Math.PI,0); c.moveTo(4,10); c.lineTo(4,15); c.lineTo(7,15); c.lineTo(7,10); c.closePath();
            c.moveTo(13,10); c.lineTo(13,15); c.lineTo(16,15); c.lineTo(16,10); c.closePath();
        } else if (kind === 3) {
            c.moveTo(12,3); c.lineTo(5,3); c.lineTo(5,17); c.lineTo(15,17); c.lineTo(15,13);
            c.moveTo(10,10); c.lineTo(17,3); c.moveTo(12,3); c.lineTo(17,3); c.lineTo(17,8);
        } else if (kind === 4) {
            c.rect(3,3,5,5); c.rect(12,3,5,5); c.rect(3,12,5,5); c.rect(12,12,5,5);
        } else {
            c.arc(10,10,3,0,2*Math.PI);
            for (var i=0;i<8;i++) {
                var a=i*Math.PI/4;
                c.moveTo(10+5*Math.cos(a),10+5*Math.sin(a));
                c.lineTo(10+8*Math.cos(a),10+8*Math.sin(a));
            }
        }
        c.stroke();
    }
}
